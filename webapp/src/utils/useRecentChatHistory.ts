import { useCallback, useState } from "react";
import type { ChatMessage } from "../api/chat";
import { getSessionGeneration } from "../api/client";
import { createRecentChatHistory } from "./recentChatHistory";

// A mounted chat is scoped by order/parcel ID and login generation.
export function useRecentChatHistory(generation: string) {
  const [history] = useState(createRecentChatHistory<ChatMessage>);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const upsert = useCallback((message: ChatMessage) => {
    if (getSessionGeneration() !== generation) return;
    const next = history.receive(message);
    if (next) setMessages(next);
  }, [generation, history]);

  const loadHistory = useCallback(async (fetchMessages: (signal: AbortSignal) => Promise<ChatMessage[]>, signal: AbortSignal) => {
    if (signal.aborted || getSessionGeneration() !== generation) return;
    const read = history.begin();
    if (!read) return;
    const request = new AbortController();
    const abort = () => {
      history.cancel(read);
      request.abort();
    };
    signal.addEventListener("abort", abort, { once: true });
    // A hung request should not permanently block fallback refreshes.
    const timer = window.setTimeout(abort, 15_000);
    try {
      const list = await fetchMessages(request.signal);
      if (!request.signal.aborted && getSessionGeneration() === generation) {
        const next = history.complete(read, list);
        if (next) setMessages(next);
      }
    } finally {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      history.cancel(read);
    }
  }, [generation, history]);

  return { messages, upsert, loadHistory };
}
