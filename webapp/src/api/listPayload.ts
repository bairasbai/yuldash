// Действующий API возвращает сам массив. Прежний формат оборачивает его в items.
export type ListPayload<T> = T[] | { items: T[]; _partial?: boolean };

export function readListItems<T>(payload: ListPayload<T>): T[] {
  const rows = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(rows) || rows.some(row => row === null || typeof row !== "object" || Array.isArray(row))) {
    throw new TypeError("Expected a list of records");
  }
  return rows;
}
