// Как при загрузке предзаказов, ограничиваем и fetch, и ожидание ответа.
// Приём предложения может занять дольше чтения, в том числе пережить таймер карточки.
export async function taxiRequest<T>(
  request: (signal: AbortSignal) => Promise<T>, parent?: AbortSignal, timeoutMs = 12_000,
): Promise<T> {
  if (parent?.aborted) throw new Error("Taxi request cancelled");
  const controller = new AbortController();
  const abort = () => controller.abort();
  parent?.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, timeoutMs);
  try {
    const deadline = new Promise<never>((_, reject) => {
      controller.signal.addEventListener("abort", () => reject(new Error("Taxi request unavailable")), { once: true });
    });
    return await Promise.race([request(controller.signal), deadline]);
  } finally {
    clearTimeout(timer);
    parent?.removeEventListener("abort", abort);
  }
}
