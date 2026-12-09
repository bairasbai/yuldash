import assert from "node:assert/strict";
import { PWA, log, shot } from "./pwa.mjs";

const profiles = [["ru", "light"], ["ru", "dark"], ["ba", "dark"], ["ba", "light"]];
const settingsTitle = { ru: "Настройки", ba: "Көйләүҙәр" };
const themes = {
  ru: { light: "Светлая", dark: "Тёмная", system: "Как в системе" },
  ba: { light: "Яҡты", dark: "Ҡараңғы", system: "Системалағыса" },
};
const fontLabels = {
  ru: { normal: "Обычный", large: "Крупный", xlarge: "Очень крупный" },
  ba: { normal: "Ғәҙәти", large: "Ҙур", xlarge: "Бик ҙур" },
};

async function applyAppearance(page, { lang, theme, font }) {
  await page.goto(`${PWA}/settings`);
  await page.getByRole("heading", { name: /^(Настройки|Көйләүҙәр)$/ }).waitFor();
  const html = page.locator("html");
  if (await html.getAttribute("lang") !== lang) {
    await page.getByRole("button", { name: /^(Язык|Тел)(\s|$)/ }).click();
  }
  await page.getByRole("heading", { name: settingsTitle[lang], exact: true }).waitFor();
  if ((await html.getAttribute("data-theme") ?? "system") !== theme) {
    await page.getByRole("button", { name: /^Тема(\s|$)/ }).click();
    await page.getByRole("button", { name: themes[lang][theme], exact: true }).click();
    await page.waitForFunction(value => (document.documentElement.dataset.theme ?? "system") === value, theme);
  }
  if (await html.getAttribute("data-font-scale") !== font) {
    await page.getByRole("button", { name: /^(Размер текста|Текст ҙурлығы)(\s|$)/ }).click();
    await page.getByRole("button", { name: fontLabels[lang][font], exact: true }).click();
    await page.waitForFunction(value => document.documentElement.dataset.fontScale === value, font);
  }
}

function text(page, label) {
  return page.getByText(label, { exact: true }).first();
}

function button(page, label) {
  return page.getByRole("button", { name: label, exact: true }).first();
}

function confirmedScreens({ driver, bookingId, price, stopNames }) {
  const segment = stopNames.join(" → ");
  const home = {
    name: "search", path: "/map", action: true,
    open: (page, ru) => page.getByRole("button", { name: ru ? /^Откуда/ : /^Ҡайҙан/ }).first(),
  };
  const active = {
    name: "active-trip", path: `/trip/${bookingId}`, action: driver,
    details: page => [["segment", page.getByText(segment, { exact: false }).first()]],
    open(page, ru) {
      return driver
        ? button(page, ru ? "Выехал" : "Сыҡтым")
        : text(page, ru ? "Код посадки" : "Ултырыу коды");
    },
  };
  if (driver) {
    return [
      home,
      { name: "driver cabinet", path: "/driver", open: (page, ru) => text(page, ru ? "Кабинет водителя" : "Йөрөтөүсе кабинеты") },
      { name: "publish-trip", path: "/create-ride", touchTarget: true, open: (page, ru) => button(page, ru ? "Опубликовать" : "Баҫтырырға") },
      active,
    ];
  }
  return [
    home,
    {
      name: "booking", path: `/booking/${bookingId}`, action: true,
      details: page => [
        ["price", page.getByText(price, { exact: false }).first()],
        ["segment", page.getByText(segment, { exact: false }).first()],
      ],
      open(page, ru) {
        return button(page, ru ? "Открыть поездку" : "Сәфәрҙе асырға");
      },
    },
    active,
  ];
}

function offeredScreens({ driver, requestId, price, passengerName }) {
  if (driver) {
    return [{
      name: "offer-sent", path: "/requests-feed",
      open(page, ru) {
        const card = page.locator("article.request-card").filter({
          has: page.getByText(passengerName, { exact: true }),
        });
        return card.getByText(ru ? "Отклик отправлен" : "Яуап ебәрелде", { exact: true });
      },
    }];
  }
  return [{
    name: "offer-accept", path: `/requests/${requestId}/responses`, action: true,
    details: page => [["price", page.getByText(price, { exact: true }).first()]],
    open: (page, ru) => button(page, ru ? "Поехать с ним" : "Уның менән барырға"),
  }];
}

function completedScreens({ driver, bookingId, stopNames, price, route }) {
  return [
    {
      name: "receipt", path: `/receipt/${bookingId}`, action: true,
      details(page) {
        const receipt = page.locator(".receipt");
        return [
          ["price", receipt.getByText(price, { exact: false }).first()],
          ...stopNames.map((stop, index) => [`stop-${index + 1}`, receipt.getByText(stop, { exact: true }).first()]),
        ];
      },
      open(page, ru) {
        return button(page, ru ? "Поделиться квитанцией" : "Квитанция менән бүлешеү");
      },
    },
    ...(driver ? [{
      name: "driver-archive", path: "/driver",
      async open(page) {
        await page.getByText(route, { exact: true }).last().waitFor({ state: "visible" });
        return text(page, "Архив");
      },
    }] : [{
      name: "trip-history", path: "/rides", action: true,
      async open(page, ru) {
        const history = page.getByRole("tab", { name: ru ? "История" : "Тарих", exact: true });
        await history.click();
        const card = page.locator("article, .list-row, .card, li").filter({ hasText: route }).last();
        await card.getByText(price, { exact: false }).first().waitFor({ state: "visible" });
        return card.getByRole("button", { name: "Квитанция", exact: true });
      },
    }]),
  ];
}

function readAppearance(page) {
  return page.locator("html").evaluate(html => ({
    lang: html.lang, theme: html.dataset.theme ?? "system", font: html.dataset.fontScale ?? "normal",
  }));
}

function measure(locator) {
  return locator.evaluate(element => {
    const html = document.documentElement;
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return {
      lang: html.lang, theme: html.dataset.theme, font: html.dataset.fontScale,
      zoom: Number(getComputedStyle(html).zoom),
      viewportWidth: window.innerWidth, viewportHeight: window.innerHeight,
      documentWidth: html.scrollWidth,
      left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom,
      width: rect.width, height: rect.height,
      contentFits: element.scrollWidth <= element.clientWidth + 1 &&
        (!["hidden", "clip"].includes(style.overflowY) || element.scrollHeight <= element.clientHeight + 1),
    };
  });
}

function fitsViewport(state) {
  return state.documentWidth <= state.viewportWidth + 1 && state.contentFits &&
    state.width > 0 && state.height > 0 && state.left >= -1 && state.right <= state.viewportWidth + 1 &&
    state.top >= -1 && state.bottom <= state.viewportHeight + 1;
}

async function inspectControl(sc, control, profile, screen, { allowRemount = false } = {}) {
  await control.waitFor({ state: "visible" });
  try {
    await control.scrollIntoViewIfNeeded();
  } catch (error) {
    // Initial booking refresh may replace the visible control while it is being scrolled.
    if (!allowRemount ||
        !error.message.startsWith("locator.scrollIntoViewIfNeeded: Element is not attached to the DOM")) throw error;
    log("pwa.layout.control-remounted", { screen: screen.name, ...profile });
    await control.waitFor({ state: "visible" });
    await control.scrollIntoViewIfNeeded();
  }
  const state = await measure(control);
  const touchTarget = !(screen.action || screen.touchTarget) || state.width >= 48 && state.height >= 48;
  const usable = !screen.action || await control.isEnabled();
  sc.check(state.lang === profile.lang && state.theme === profile.theme && state.font === "xlarge" &&
    state.viewportWidth === 320 && state.zoom === 1.3 && fitsViewport(state) && touchTarget && usable,
    "PWA reports usable localized control bounds in the narrow viewport with large text",
    { screen: screen.name, ...state });
}

export async function runPwaLayouts(page, selectedProfiles, visit) {
  assert.equal(new URL(page.url()).origin, PWA, "A loopback PWA is required");
  const previous = await readAppearance(page);
  const previousUrl = page.url();
  const viewport = page.viewportSize();
  assert.ok(viewport, "An explicit viewport is required");

  const errors = [];
  try {
    await page.setViewportSize({ width: 320, height: 844 });
    for (const profile of selectedProfiles) {
      await applyAppearance(page, { ...profile, font: "xlarge" });
      await visit(profile);
    }
  } catch (error) {
    errors.push(error);
  }

  const restore = [
    async () => {
      await page.setViewportSize(viewport);
      assert.deepEqual(page.viewportSize(), viewport);
    },
    async () => {
      await applyAppearance(page, previous);
      assert.deepEqual(await readAppearance(page), previous);
    },
    async () => {
      await page.goto(previousUrl);
      assert.equal(page.url(), previousUrl);
    },
  ];
  for (const step of restore) {
    try { await step(); } catch (error) { errors.push(error); }
  }
  if (errors.length === 1) throw errors[0];
  if (errors.length) throw new AggregateError(errors, "PWA layout checks and restoration");
}

export function verifyPwaLayoutPhase(sc, { page, phase, bookingId, requestId, driver, price, stopNames, route, passengerName }) {
  const screensForPhase = { offered: offeredScreens, confirmed: confirmedScreens, completed: completedScreens };
  const screens = screensForPhase[phase]({ driver, bookingId, requestId, price, stopNames, route, passengerName });
  return runPwaLayouts(page, profiles.map(([lang, theme]) => ({ lang, theme })), async profile => {
    for (const screen of screens) {
      await page.goto(PWA + screen.path);
      const control = await screen.open(page, profile.lang === "ru");
      await inspectControl(sc, control, profile, screen);
      const prefix = `pwa-layout-${screen.name.replaceAll(" ", "-")}-${profile.lang}-${profile.theme}`;
      await shot(page, `${prefix}.png`);
      for (const [name, element] of screen.details?.(page) ?? []) {
        await element.waitFor({ state: "visible" });
        await element.scrollIntoViewIfNeeded();
        const detail = await measure(element);
        sc.check(fitsViewport(detail), "PWA displays the fare or stop without clipping", { screen: screen.name, name, ...detail });
        await shot(page, `${prefix}-${name}.png`);
      }
    }
  });
}

export async function verifyShortRideDestination(sc, page, { from, to }) {
  const route = page.locator(".ride-card .ride-card__route")
    .filter({ has: page.getByText(from, { exact: true }) })
    .filter({ has: page.getByText(to, { exact: true }) });
  const destination = route.getByText(to, { exact: true });
  await destination.waitFor({ state: "visible" });
  const { lines, viewportWidth } = await destination.evaluate(element => {
    const range = document.createRange();
    range.selectNodeContents(element);
    const lines = Array.from(range.getClientRects(), rect => ({
      left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom,
    }));
    return { lines, viewportWidth: window.innerWidth };
  });
  const arrow = await route.locator(".ride-card__arrow").boundingBox();
  const line = lines[0];
  sc.check(lines.length === 1 && arrow &&
    arrow.x >= -1 && arrow.x + arrow.width <= line.left + 1 && line.right <= viewportWidth + 1 &&
    arrow.y < line.bottom && arrow.y + arrow.height > line.top,
    "PWA displays the short destination on one line next to the route arrow",
    { from, to, lines, arrow, viewportWidth });
}

export function verifyPwaRecoveryLayout(sc, page, { lang, theme, shortRoute }, run) {
  return runPwaLayouts(page, [{ lang, theme }], profile =>
    run({
      lang,
      inspectRecovery: async label => {
        const screen = { name: "offer-recovery", action: true };
        await inspectControl(sc, button(page, label), profile, screen);
        if (shortRoute) await verifyShortRideDestination(sc, page, shortRoute);
        await shot(page, `pwa-layout-${screen.name}-${lang}-${theme}.png`);
      },
    }));
}

export function verifyPwaFallbackLayout(sc, { page, profiles, bookingId, driver, controls }) {
  return runPwaLayouts(page, profiles, async profile => {
    await page.goto(PWA + (driver ? "/driver" : `/trip/${bookingId}`));
    const panel = page.locator(`[data-detour-fallback="${bookingId}"]`);
    for (const { name, label, action } of controls[profile.lang]) {
      const control = action ? button(panel, label) : panel.getByText(label, { exact: true });
      await inspectControl(sc, control, profile, { name, action });
      await shot(page, `pwa-layout-${name}-${profile.lang}-${profile.theme}.png`);
    }
  });
}

export function verifyPwaDetourLayout(sc, { page, profiles, bookingId, driver, textByLanguage }) {
  return runPwaLayouts(page, profiles, async profile => {
    const { lang, theme } = profile;
    const text = textByLanguage[lang];
    async function inspect(name, control, action = true) {
      const screen = { name, action };
      try {
        await inspectControl(sc, control, profile, screen, { allowRemount: true });
      } catch (error) {
        throw new Error(`${name} (${lang}/${theme}): ${error.message}`, { cause: error });
      }
      await shot(page, `pwa-layout-${name}-${lang}-${theme}.png`);
    }

    await page.goto(PWA + (driver ? "/driver" : `/trip/${bookingId}`));
    if (driver) {
      const closeRequests = button(page, text.closeRequests);
      await inspect("detour-close-requests", closeRequests);
      await closeRequests.click();
      const dialog = page.getByRole("alertdialog", { name: text.closeRequests, exact: true });
      await inspect("detour-close-warning", dialog.getByText(text.closeRequestsWarning, { exact: true }), false);
      await inspect("detour-close-confirm", button(dialog, text.confirmClose));
      return;
    }

    const proposePickup = button(page, text.proposePickup);
    await inspect("detour-pickup", proposePickup);
    await proposePickup.click();
    const pickerTitle = text.pickerTitle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const pickerToggle = page.getByRole("button", { name: new RegExp(`^${pickerTitle}(?:\\s|$)`) });
    await pickerToggle.click();
    const picker = pickerToggle.locator("..");
    const landmark = button(picker, text.landmark);
    await landmark.click();
    const done = button(picker, text.pickerDone);
    await inspect("detour-picker", done);
    await done.click();
    await pickerToggle.getByText(text.landmark, { exact: true }).waitFor({ state: "visible" });
    await inspect("detour-propose", button(page, text.propose));
  });
}
