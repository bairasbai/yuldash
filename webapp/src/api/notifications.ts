// ================================================================
//  Центр уведомлений (зеркало backend/app/routers/notifications.py).
//  GET /notifications → лента + счётчик непрочитанного (бейдж).
//  POST /notifications/read {id} | {all:true} → пометить прочитанным.
// ================================================================
import { apiCommand, apiGet, apiPost } from "./client";

/** Одно уведомление ленты. Заголовок/текст приходят парой ru/ba. */
export interface AppNotification {
  id: number;
  type: string; // booking / ride / system / message
  title_ru: string;
  title_ba: string;
  body_ru: string;
  body_ba: string;
  ref_kind: string; // booking / request / support / "" — как трактовать ref_id (deep-link)
  ref_id: number | null;
  read: boolean;
  created_at: string;
}

export interface NotificationsOut {
  unread: number;
  items: AppNotification[];
}

type NotificationsScope = {
  owner: Parameters<typeof apiCommand>[1];
  allowAttempt: () => Promise<boolean>;
};

export function fetchNotifications(
  signal?: AbortSignal,
  scope?: NotificationsScope & { oneShot?: boolean },
): Promise<NotificationsOut> {
  const path = "/notifications?limit=100";
  return scope
    ? apiCommand<NotificationsOut>(path, scope.owner, {
        method: "GET", signal, allowAttempt: scope.allowAttempt, oneShot: scope.oneShot,
      })
    : apiGet<NotificationsOut>(path, { signal });
}

/** Только счётчик — для бейджа в профиле (мягко: ошибку глотает вызывающий). */
export async function fetchNotifUnread(signal?: AbortSignal): Promise<number> {
  const r = await apiGet<NotificationsOut>("/notifications?limit=1", { signal });
  return r.unread;
}

export interface ReadResult {
  ok: boolean;
  unread: number;
}

function markNotifications(body: { id: number } | { all: true }, scope?: NotificationsScope): Promise<ReadResult> {
  const path = "/notifications/read";
  return scope
    ? apiCommand<ReadResult>(path, scope.owner, {
        method: "POST", body: JSON.stringify(body), allowAttempt: scope.allowAttempt, oneShot: true,
      })
    : apiPost<ReadResult>(path, body);
}

/** Пометить одно уведомление прочитанным. Возвращает актуальный unread. */
export function markRead(id: number, scope?: NotificationsScope): Promise<ReadResult> {
  return markNotifications({ id }, scope);
}

/** Пометить все прочитанными. */
export function markAllRead(scope?: NotificationsScope): Promise<ReadResult> {
  return markNotifications({ all: true }, scope);
}
