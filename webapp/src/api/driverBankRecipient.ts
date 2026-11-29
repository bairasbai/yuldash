import { API_BASE, apiCommand } from "./client";

export type RecipientRequestOwner = { userId: number; generation: string };

export interface DriverBankRecipient {
  state: "disabled" | "unconfigured" | "configured" | "requires_reconnect";
  version: string | null;
  updated_at: string | null;
  can_revoke: boolean;
}

export type DriverBankRecipientMode = "synthetic" | "yookassa_test";

export function isDriverBankRecipientMode(value: unknown): value is DriverBankRecipientMode {
  return value === "synthetic" || value === "yookassa_test";
}

export interface DriverBankRecipientSetup {
  setup_id: string;
  expires_at: string;
  version: string | null;
  mode: DriverBankRecipientMode;
  flow?: "widget";
}

export interface DriverBankRecipientConfirmation {
  version: string;
  confirmed_at: string;
}

interface DriverBankRecipientProgress {
  confirmation: DriverBankRecipientConfirmation | null;
  capture_ready: boolean;
}

export interface DriverBankWidgetLaunch {
  setup: DriverBankRecipientSetup;
  ticket: string;
}

const BASE_PATH = "/driver/bank-recipient";
const SETUP_ID = /^[a-f0-9]{32}$/;
const WIDGET_TICKET = /^[A-Za-z0-9_-]{32,2048}={0,2}$/;

export function driverBankWidgetUrl(launch: DriverBankWidgetLaunch, lang: "ru" | "ba", theme?: string) {
  const root = new URL(API_BASE);
  if (!(root.protocol === "https:" || (root.protocol === "http:" &&
    ["localhost", "127.0.0.1", "[::1]"].includes(root.hostname))) ||
    root.username || root.password || root.search || root.hash ||
    launch.setup.flow !== "widget" || !isDriverBankRecipientMode(launch.setup.mode) ||
    !SETUP_ID.test(launch.setup.setup_id) || !WIDGET_TICKET.test(launch.ticket)) {
    throw new Error("Invalid recipient widget URL");
  }
  const target = new URL(API_BASE + BASE_PATH + "/widget-page");
  const params = new URLSearchParams({ id: launch.setup.setup_id, ticket: launch.ticket, lang });
  if (theme === "light" || theme === "dark") params.set("theme", theme);
  if (launch.setup.mode === "yookassa_test") params.set("mode", launch.setup.mode);
  target.hash = params.toString();
  return target.href;
}

export function readDriverBankRecipient(owner: RecipientRequestOwner, signal: AbortSignal) {
  return apiCommand<DriverBankRecipient>(BASE_PATH, owner, { method: "GET", signal });
}

export async function startDriverBankRecipient(owner: RecipientRequestOwner, version: string | null, signal: AbortSignal) {
  const { ticket, ...setup } = await apiCommand<DriverBankRecipientSetup & { ticket: string }>(`${BASE_PATH}/setup/widget`, owner, {
    method: "POST", signal, oneShot: true, body: JSON.stringify({ version }),
  });
  if (typeof ticket !== "string" || !WIDGET_TICKET.test(ticket) || !isDriverBankRecipientMode(setup.mode)) {
    throw new Error("Invalid widget attempt");
  }
  return { ticket, setup: { ...setup, flow: "widget" } } satisfies DriverBankWidgetLaunch;
}

export function confirmDriverBankRecipient(owner: RecipientRequestOwner, setup: DriverBankRecipientSetup,
  signal: AbortSignal) {
  const widget = setup.flow === "widget";
  if (!widget && setup.mode !== "synthetic") throw new Error("Invalid recipient attempt");
  return apiCommand<DriverBankRecipientConfirmation>(
    `${BASE_PATH}/setup/${setup.setup_id}/${widget ? "widget-confirm" : "confirm"}`, owner, {
      method: "POST", signal, oneShot: true,
      body: JSON.stringify(widget ? { consent: true } : { consent: true, token: `synthetic-${setup.setup_id}` }),
    },
  );
}

export async function readDriverBankRecipientProgress(owner: RecipientRequestOwner, setup: DriverBankRecipientSetup,
  signal: AbortSignal): Promise<DriverBankRecipientProgress> {
  if (setup.flow === "widget") {
    return apiCommand<DriverBankRecipientProgress>(`${BASE_PATH}/setup/${setup.setup_id}/widget`, owner,
      { method: "GET", signal });
  }
  const receipt = await apiCommand<{ confirmation: DriverBankRecipientConfirmation | null }>(
    `${BASE_PATH}/setup/${setup.setup_id}/receipt`, owner, { method: "GET", signal },
  );
  return { ...receipt, capture_ready: true };
}

export function cancelDriverBankWidget(owner: RecipientRequestOwner, setup: DriverBankRecipientSetup, signal: AbortSignal) {
  if (setup.flow !== "widget") throw new Error("Invalid widget attempt");
  return apiCommand<void>(`${BASE_PATH}/setup/${setup.setup_id}/widget`, owner, {
    method: "DELETE", signal, oneShot: true,
  });
}

export function revokeDriverBankRecipient(owner: RecipientRequestOwner, version: string, signal: AbortSignal) {
  return apiCommand<DriverBankRecipient>(`${BASE_PATH}/revoke`, owner, {
    method: "POST", signal, oneShot: true, body: JSON.stringify({ version }),
  });
}
