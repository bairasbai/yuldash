import { getAccountSession } from "../api/client";
import type { TaxiCategory } from "../api/instant";
import { TAXI_OPTIONS, type OrderStop } from "../components/TaxiOrderExtras";
import { clearDraft, readDraft, writeDraft } from "./formDraft";

export interface TaxiDraft {
  breakdownOrderId?: number;
  from: OrderStop | null;
  to: OrderStop | null;
  stops: OrderStop[];
  category: TaxiCategory;
  options: string[];
  womenOnly: boolean;
  roundTrip: boolean;
  returnWaitMin: number;
  when: "now" | "later";
  schedAt: string;
}

const key = "taxi-route-v1";
type Saved = TaxiDraft & { owner: number; saved: number; revision: string };

function point(p: OrderStop) {
  return p && Number.isFinite(p.lat) && Math.abs(p.lat) <= 90 &&
    Number.isFinite(p.lng) && Math.abs(p.lng) <= 180 &&
    typeof p.text === "string" && p.text.length <= 512;
}

function valid(d: TaxiDraft) {
  return (d.breakdownOrderId === undefined || (Number.isSafeInteger(d.breakdownOrderId) && d.breakdownOrderId > 0)) &&
    (d.from === null || point(d.from)) && (d.to === null || point(d.to)) &&
    Array.isArray(d.stops) && d.stops.length <= 3 && d.stops.every(point) &&
    (d.category === "standard" || d.category === "comfort") &&
    Array.isArray(d.options) && d.options.length <= TAXI_OPTIONS.length &&
    d.options.every(code => TAXI_OPTIONS.some(o => o.code === code)) &&
    typeof d.womenOnly === "boolean" && typeof d.roundTrip === "boolean" &&
    [60,120,180,240].includes(d.returnWaitMin) &&
    (d.when === "now" || d.when === "later") && typeof d.schedAt === "string" &&
    (!d.schedAt || /^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(d.schedAt));
}

export function loadTaxiRoute(session: string): Saved | null {
  const owner = getAccountSession();
  if (!owner || owner.generation !== session) return null;
  const d = readDraft<Saved>(key);
  if (!d) return null;
  const age = Date.now() - d.saved;
  if (owner.userId === d.owner && typeof d.saved === "number" && age >= 0 && age < 86_400_000 &&
      typeof d.revision === "string" && d.revision && valid(d)) return d;
  clearDraft(key);
  return null;
}

export function discardTaxiRoute(session: string, expected?: string | null) {
  if (getAccountSession()?.generation !== session) return;
  if (expected !== undefined && readDraft<Saved>(key)?.revision !== expected) return;
  clearDraft(key);
}

// Никогда не сериализуем всю форму или объект геокодера.
function pick(p: OrderStop): OrderStop {
  return { lat: p.lat, lng: p.lng, text: p.text };
}

export function saveTaxiRoute(session: string, d: TaxiDraft, expected: string | null) {
  const owner = getAccountSession();
  if (!owner || owner.generation !== session || !valid(d)) return null;
  if ((loadTaxiRoute(session)?.revision ?? null) !== expected) return null;
  const revision = crypto.randomUUID();
  writeDraft<Saved>(key, {
    owner: owner.userId, saved: Date.now(), revision,
    breakdownOrderId: d.breakdownOrderId,
    from: d.from && pick(d.from), to: d.to && pick(d.to), stops: d.stops.map(pick),
    category: d.category, options: d.options, womenOnly: d.womenOnly,
    roundTrip: d.roundTrip, returnWaitMin: d.returnWaitMin,
    when: d.when, schedAt: d.when === "later" ? d.schedAt : "",
  });
  return readDraft<Saved>(key)?.revision === revision ? revision : null;
}
