"use client";

import { useEffect, useSyncExternalStore } from "react";
import { METRIKA_ID } from "./config";

type Choice = "allow" | "deny";
type Ym = ((...args: unknown[]) => void) & { a?: unknown[][]; l?: number };

const CHOICE_KEY = "yuldash_analytics_choice";
const CHOICE_EVENT = "yuldash-analytics-change";
const counterId = Number(METRIKA_ID);
const disableCounterKey = `disableYaCounter${counterId}`;
export const analyticsEnabled = Number.isSafeInteger(counterId) && counterId > 0;

type MetrikaWindow = Window & { ym?: Ym };

let deniedInPage = false;
let allowedInDocument = false;
let denialChannel: BroadcastChannel | null = null;
let settingsTrigger: HTMLElement | null = null;
let settingsOpen = false;
let counterActive = false;
let tagLoaded = false;
let metrikaTag: HTMLScriptElement | null = null;
let ownQueue: Ym | undefined;

function parseChoice(value: string | null): Choice | null {
  return value === "allow" || value === "deny" ? value : null;
}

function getChoice(): Choice | null {
  if (typeof window === "undefined") return null;
  if (deniedInPage) return "deny";
  try {
    if (window.sessionStorage.getItem(CHOICE_KEY) === "deny") {
      allowedInDocument = false;
      return "deny";
    }
  } catch {
    // Local storage can remain available when tab storage is blocked.
  }
  try {
    const saved = parseChoice(window.localStorage.getItem(CHOICE_KEY));
    if (saved === "allow") return allowedInDocument ? "allow" : null;
    allowedInDocument = false;
    return saved;
  } catch {
    allowedInDocument = false;
    return null;
  }
}

function subscribe(listener: () => void) {
  function onStorage(event: StorageEvent) {
    if (event.key !== CHOICE_KEY && event.key !== null) return;
    try {
      if (event.storageArea && event.storageArea !== window.localStorage) return;
    } catch {
      // Read the current preference again even if local storage is now inaccessible.
    }
    if (event.newValue !== "allow") allowedInDocument = false;
    listener();
  }
  window.addEventListener(CHOICE_EVENT, listener);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(CHOICE_EVENT, listener);
    window.removeEventListener("storage", onStorage);
  };
}

export function useAnalyticsChoice() {
  return useSyncExternalStore(subscribe, getChoice, (): Choice | null | undefined => undefined);
}

export function useAnalyticsSettingsOpen() {
  return useSyncExternalStore(subscribe, () => settingsOpen, () => false);
}

export function openAnalyticsSettings(trigger: HTMLElement) {
  settingsTrigger = trigger;
  settingsOpen = true;
  window.dispatchEvent(new Event(CHOICE_EVENT));
}

export function closeAnalyticsSettings() {
  const trigger = settingsTrigger;
  settingsTrigger = null;
  settingsOpen = false;
  window.dispatchEvent(new Event(CHOICE_EVENT));
  if (trigger?.isConnected) trigger.focus();
}

function persistChoice(choice: Choice): boolean {
  try {
    window.localStorage.setItem(CHOICE_KEY, choice);
    return true;
  } catch {
    if (choice === "deny") {
      try {
        window.localStorage.removeItem(CHOICE_KEY);
      } catch {
        // The current tab can still deny tracking when storage cannot be changed.
      }
    }
    return false;
  }
}

function rememberTabDenial() {
  allowedInDocument = false;
  deniedInPage = true;
  try {
    window.sessionStorage.setItem(CHOICE_KEY, "deny");
  } catch {
    // Keep the in-memory denial when tab storage is also unavailable.
  }
}

function openDenialChannel(): BroadcastChannel | null {
  try {
    const channel = new window.BroadcastChannel(CHOICE_EVENT);
    channel.onmessage = (event) => {
      if (event.data !== "deny") return;
      allowedInDocument = false;
      if (!persistChoice("deny")) rememberTabDenial();
      window.dispatchEvent(new Event(CHOICE_EVENT));
    };
    return channel;
  } catch {
    return null;
  }
}

export function setAnalyticsChoice(choice: Choice): boolean {
  const saved = persistChoice(choice);
  allowedInDocument = saved && choice === "allow";
  if (saved) {
    deniedInPage = false;
    if (choice === "allow") {
      try {
        window.sessionStorage.removeItem(CHOICE_KEY);
      } catch {
        // Keep tracking disabled if an earlier tab denial cannot be cleared.
      }
    }
  } else if (choice === "deny") {
    rememberTabDenial();
    denialChannel?.postMessage("deny");
  }

  const applied = saved && getChoice() === choice;
  if (applied) closeAnalyticsSettings();
  else {
    settingsOpen = true;
    window.dispatchEvent(new Event(CHOICE_EVENT));
  }
  return applied;
}

function callCounter(command: "init" | "destruct" | "reachGoal", ...args: unknown[]) {
  const ym = (window as MetrikaWindow).ym;
  if (typeof ym !== "function" || ym === ownQueue) return false;
  try {
    ym(counterId, command, ...args);
    return true;
  } catch {
    // Аналитику можно заблокировать в браузере; основное действие продолжает работать.
    return false;
  }
}

function discardTag() {
  const tag = metrikaTag;
  metrikaTag = null;
  if (tag) {
    tag.onload = null;
    tag.onerror = null;
    tag.remove();
  }

  const metrikaWindow = window as MetrikaWindow;
  if (ownQueue && metrikaWindow.ym === ownQueue) delete metrikaWindow.ym;
  ownQueue = undefined;
}

function syncCounter() {
  if (!analyticsEnabled) return;
  const metrikaWindow = window as MetrikaWindow;
  const allowed = getChoice() === "allow";
  if (!allowed) {
    if (counterActive) {
      counterActive = false;
      callCounter("destruct");
    }
    Reflect.set(metrikaWindow, disableCounterKey, true);
    discardTag();
    return;
  }

  Reflect.set(metrikaWindow, disableCounterKey, false);
  if (tagLoaded) {
    if (!counterActive) {
      counterActive = callCounter("init", {
        clickmap: true,
        trackLinks: true,
        accurateTrackBounce: true,
        webvisor: false,
        defer: true,
      });
    }
    return;
  }

  if (metrikaTag) return;
  if (typeof metrikaWindow.ym !== "function") {
    const queue: Ym = (...args) => { queue.a?.push(args); };
    queue.a = [];
    queue.l = Date.now();
    metrikaWindow.ym = ownQueue = queue;
  }
  const script = document.createElement("script");
  script.async = true;
  script.src = "https://mc.yandex.ru/metrika/tag.js";
  script.onload = () => {
    if (metrikaTag !== script) return;
    if (typeof metrikaWindow.ym !== "function" || metrikaWindow.ym === ownQueue) {
      discardTag();
      return;
    }
    tagLoaded = true;
    syncCounter();
  };
  script.onerror = () => {
    if (metrikaTag === script) discardTag();
  };
  metrikaTag = script;
  document.head.append(script);
}

export function LandingAnalytics() {
  useEffect(() => {
    const channel = openDenialChannel();
    denialChannel = channel;
    syncCounter();
    const unsubscribe = subscribe(syncCounter);
    window.addEventListener("pageshow", syncCounter);
    return () => {
      unsubscribe();
      window.removeEventListener("pageshow", syncCounter);
      channel?.close();
      if (denialChannel === channel) denialChannel = null;
    };
  }, []);
  return null;
}

export function track(goal: string) {
  if (!counterActive) return;
  if (getChoice() !== "allow") {
    syncCounter();
    return;
  }
  callCounter("reachGoal", goal);
}
