// Фотография пассажира публична. Относительный API-путь не должен уходить на отдельный домен PWA.
export function requestPassengerAvatar(raw: string | null | undefined, apiBase: string, pageUrl: string): string | undefined {
  if (typeof raw !== "string") return undefined;
  const value = raw.trim();
  if (!value || /[\\\u0000-\u001f\u007f]/.test(raw) || value.startsWith("//") ||
      !(value.startsWith("/") || /^https?:\/\//i.test(value))) return undefined;
  try {
    const web = new URL(pageUrl);
    const api = new URL(apiBase, web);
    const target = new URL(value, api);
    if ((target.protocol === "https:" || target.protocol === "http:") && !target.username && !target.password &&
        (target.origin === api.origin || target.origin === web.origin)) return target.href;
  } catch { /* Нечитаемый адрес заменяется инициалом. */ }
  return undefined;
}
