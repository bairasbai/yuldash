import { apiGet, apiUpload, ApiError } from "./client";

export function newChatMediaKey(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
}

export async function chatMediaRetrySupported(signal: AbortSignal, owner: string): Promise<boolean> {
  try {
    const flags = await apiGet<{ retry_v1?: boolean }>("/upload/chat-media/capabilities", {
      signal, _generation: owner, cache: "no-store",
    });
    return flags.retry_v1 === true;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return false;
    throw error;
  }
}

export async function uploadBookingChatMedia(
  blob: Blob, filename: string, voice: boolean, signal: AbortSignal, owner: string, key?: string,
): Promise<string> {
  const path = voice ? "/voice" : "/upload/chat-photo";
  const form = new FormData();
  form.append("file", blob, filename);
  const result = await apiUpload<{ url: string }>(key ? `${path}/commands/v1` : path, form, {
    signal, _generation: owner, idempotencyKey: key,
  });
  if (typeof result.url !== "string" || !result.url.trim()) throw new Error("Missing attachment URL");
  return result.url;
}
