import { isAccountSession } from "../api/client";
import { subscribeSessionChanges } from "./sessionCredentials";
import { subscribeStorageFailure } from "./storageHealth";
import { subscribeTripPassChanges } from "./tripPassStore";

export type SupportOwner = { userId: number; generation: string };

type Attempt = { revision: number; composeEpoch: number };
type Draft = {
  composing: boolean;
  composeEpoch: number;
  subject: string;
  body: string;
  revision: number;
  attempt: Attempt | null;
  declined: boolean;
  blockedRevision: number | null;
  unknown: ReadonlySet<string>;
  unknownWithoutFingerprint: boolean;
  listRevision: number;
};

const emptyDraft: Draft = {
  composing: false, composeEpoch: 0, subject: "", body: "", revision: 0, attempt: null, declined: false,
  blockedRevision: null, unknown: new Set(), unknownWithoutFingerprint: false, listRevision: 0,
};
let stored: { owner: SupportOwner; draft: Draft } | undefined;
const listeners = new Set<() => void>();

function notify() {
  listeners.forEach(listener => listener());
}

// Account changes can happen while the support screen has no subscribers.
function dropOldOwner() {
  if (stored && !isAccountSession(stored.owner)) {
    stored = undefined;
    notify();
  }
}
subscribeSessionChanges(dropOldOwner);
subscribeTripPassChanges(dropOldOwner);
subscribeStorageFailure(dropOldOwner);

export function readSupportDraft(owner: SupportOwner | null): Draft {
  if (owner && stored?.owner.userId === owner.userId && stored.owner.generation === owner.generation && isAccountSession(owner)) {
    return stored.draft;
  }
  return emptyDraft;
}

export function updateSupportDraft(owner: SupportOwner, edit: (draft: Draft) => Draft) {
  if (!isAccountSession(owner)) return;
  const previous = readSupportDraft(owner);
  const draft = edit(previous);
  if (draft === previous) return;
  stored = { owner, draft };
  notify();
}

export function subscribeSupportDraft(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export async function supportFingerprint(subject: string, body: string): Promise<string | undefined> {
  try {
    const bytes = new TextEncoder().encode(JSON.stringify([subject, body]));
    const digest = await globalThis.crypto?.subtle?.digest("SHA-256", bytes);
    if (digest) return Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, "0")).join("");
  } catch { /* A first submission is still possible without a fingerprint. */ }
}
