type Entry = { id: number };
type Read<T> = { arrivals: Map<number, T> };

/** Merge only new arrivals during this read, not the entire previous history. */
export function createRecentChatHistory<T extends Entry>() {
  let current: T[] = [];
  let active: Read<T> | null = null;
  return {
    begin(): Read<T> | null {
      if (active) return null;
      active = { arrivals: new Map() };
      return active;
    },
    receive(entry: T): T[] | null {
      if (current.some((previous) => previous.id === entry.id)) return null;
      active?.arrivals.set(entry.id, entry);
      current = [...current, entry].sort((a, b) => a.id - b.id);
      return current;
    },
    complete(read: Read<T>, snapshot: readonly T[]): T[] | null {
      if (active !== read) return null;
      active = null;
      const merged = new Map(read.arrivals);
      // The server snapshot wins for IDs present in both sources.
      for (const entry of snapshot) merged.set(entry.id, entry);
      current = [...merged.values()].sort((a, b) => a.id - b.id);
      return current;
    },
    cancel(read: Read<T>) {
      if (active === read) active = null;
    },
  };
}
