// ================================================================
//  «Поделиться поездкой с близким» — общая карточка для попутки
//  и такси (зеркало Android: family.py + экраны поездки).
//
//  Близкий следит за поездкой в браузере по ссылке — приложение ему не
//  нужно. Ссылку можно отозвать: строка удаляется, токен «сгорает»
//  (важно, когда ошиблись номером).
//
//  Честность: SMS на проде выключены, поэтому «отправлено» и «получили»
//  здесь не пишем. После «Поделиться» ссылка показывается на экране, а
//  отправляет её сам человек: «Скопировать» или «Отправить» (системное
//  окно, если браузер его умеет). Как Android: TripLiveLink.kt и
//  BookingActiveTripScreen.kt.
//
//  Плюс отметки для близких: «Доехала» / «Поездка завершена» — они
//  сохраняются на сервере. «Села в машину» близкие получают, когда посадку
//  отметит водитель («Сел», решение 17.10.2026): своего «Я сел» у пассажира нет.
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { serverMs } from "../utils/serverTime";
import {
  fetchBookingShares,
  fetchOrderShares,
  fetchTrustedContacts,
  revokeBookingShare,
  revokeOrderShare,
  shareBooking,
  shareOrder,
  tripLiveLink,
  type TripShare,
  type TrustedContact,
} from "../api/family";
import { IconCheck, IconCopy, IconShare, IconTrash, IconUsers } from "./Icons";
import { track } from "../analytics";

type ShareTripTarget = {
  /** Ровно одно из двух: бронь попутки или такси-заказ. */
  bookingId?: number;
  orderId?: number;
};

type TaxiShareChange = { contactId: number } | { shareId: number };

function orderShareDeadline(share: TripShare, orderId: number): number {
  return share?.order_id === orderId && Number.isSafeInteger(share.id) && share.id > 0 &&
    typeof share.token === "string" && tripLiveLink(share) ? serverMs(share.expires_at) : NaN;
}

function checkedOrderShares(rows: TripShare[], orderId: number): TripShare[] {
  if (!Array.isArray(rows) || !rows.every(row => Number.isFinite(orderShareDeadline(row, orderId)) &&
    Number.isSafeInteger(row.contact_id) && (row.contact_id ?? 0) > 0)) {
    throw new Error("Invalid taxi shares");
  }
  return rows.filter(row => orderShareDeadline(row, orderId) > Date.now());
}

export default function ShareTripCard(target: ShareTripTarget) {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const ownerKey = JSON.stringify([generation, target.bookingId, target.orderId]);
  return <OwnedShareTripCard key={ownerKey} {...target} generation={generation} />;
}

function OwnedShareTripCard({
  bookingId,
  orderId,
  generation,
}: ShareTripTarget & { generation: ReturnType<typeof getSessionGeneration> }) {
  const { appText } = useLang();

  const [contacts, setContacts] = useState<TrustedContact[]>([]);
  const [shares, setShares] = useState<TripShare[] | null>(null); // null = блок скрыт
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [open, setOpen] = useState(false);
  /** Чья ссылка на экране: только что созданная, иначе первая из активных. */
  const [focusId, setFocusId] = useState<number | null>(null);
  const [expiryTick, setExpiryTick] = useState(0);
  const linkScope = useRef({ shareKey: "", epoch: 0, mounted: false });
  const listVersion = useRef(0);
  const mutation = useRef<symbol | null>(null);
  const [pending, setPending] = useState<{ operation: symbol; change: TaxiShareChange } | null>(null);
  const previousShareKey = linkScope.current.shareKey;
  linkScope.current.shareKey = "";

  useLayoutEffect(() => {
    const scope = linkScope.current;
    scope.mounted = true;
    scope.epoch += 1;
    return () => {
      scope.mounted = false;
      scope.epoch += 1;
      listVersion.current += 1;
      mutation.current = null;
    };
  }, []);

  const ownsCard = useCallback(() =>
    linkScope.current.mounted && getSessionGeneration() === generation, [generation]);

  function invalidateLinkOperation() {
    linkScope.current.epoch += 1;
    linkScope.current.shareKey = "";
  }

  const load = useCallback((signal?: AbortSignal, issued?: TripShare) => {
    const version = ++listVersion.current;
    const current = () => ownsCard() && !signal?.aborted && listVersion.current === version;
    const clearIssued = () => {
      invalidateLinkOperation();
      setFocusId(null);
      setNote("");
    };
    const request = bookingId
      ? fetchBookingShares(bookingId, signal)
      : orderId ? fetchOrderShares(orderId, signal) : null;
    request?.then((rows) => {
      if (!current()) return;
      const active = orderId ? checkedOrderShares(rows, orderId) : rows;
      if (issued && !active.some(row => row.id === issued.id && row.token === issued.token &&
        row.contact_id === issued.contact_id)) clearIssued();
      setShares(active);
    }).catch((error) => {
      if (!current() || (!issued && error?.name === "AbortError")) return;
      // Временный сбой чтения не отменяет подтверждённый POST и доступ к отзыву.
      if (issued && orderId && orderShareDeadline(issued, orderId) > Date.now() && error instanceof ApiError &&
        (error.status === 0 || error.status === 408 || error.status === 429 || error.status >= 500)) return;
      if (issued) clearIssued();
      setShares(error instanceof ApiError && (error.status === 404 || error.status === 405) ? null : []);
    });
  }, [bookingId, orderId, ownsCard]);

  useEffect(() => {
    const controller = new AbortController();
    const current = () => ownsCard() && !controller.signal.aborted;
    load(controller.signal);
    fetchTrustedContacts(controller.signal).then((rows) => {
      if (current()) setContacts(rows);
    }).catch(() => {
      if (current()) setContacts([]);
    });
    return () => controller.abort();
  }, [load, ownsCard]);

  const now = Date.now();
  const activeShares = orderId ? (shares ?? []).filter(share => orderShareDeadline(share, orderId) > now) : shares ?? [];
  const nextExpiry = orderId ? Math.min(...activeShares.map(share => orderShareDeadline(share, orderId))) : Infinity;
  useEffect(() => {
    if (!Number.isFinite(nextExpiry)) return;
    const delay = Math.min(Math.max(0, nextExpiry - Date.now()), 2_147_483_647);
    const timer = setTimeout(() => {
      if (nextExpiry <= Date.now()) setNote("");
      setExpiryTick(tick => tick + 1);
    }, delay);
    return () => clearTimeout(timer);
  }, [nextExpiry, expiryTick]);

  if (shares === null) return null;

  function beginMutation() {
    if (!ownsCard() || mutation.current) return null;
    const operation = Symbol();
    mutation.current = operation;
    listVersion.current += 1;
    setBusy(true);
    setNote("");
    return operation;
  }

  function ownsMutation(operation: symbol) {
    return ownsCard() && mutation.current === operation;
  }

  function finishMutation(operation: symbol) {
    if (!ownsMutation(operation)) return;
    mutation.current = null;
    setBusy(false);
  }

  // Запись могла состояться. До подтверждённого списка разрешено повторить только чтение.
  async function recheck(operation: symbol, change: TaxiShareChange) {
    if (!orderId || !ownsMutation(operation)) return;
    const attempt = Symbol();
    mutation.current = attempt;
    const version = ++listVersion.current;
    invalidateLinkOperation();
    setPending({ operation: attempt, change });
    setBusy(true);
    setOpen(false);
    setShares([]);
    setFocusId(null);
    try {
      const rows = await fetchOrderShares(orderId);
      if (!ownsMutation(attempt) || version !== listVersion.current) return;
      const active = checkedOrderShares(rows, orderId);
      setShares(active);
      if ("contactId" in change) {
        const stored = active.find(row => row.contact_id === change.contactId);
        if (stored) setFocusId(stored.id);
        else setNote(appText("Не получилось поделиться.", "Уртаҡлашып булманы."));
      } else if (active.some(row => row.id === change.shareId)) {
        setNote(appText("Не получилось отозвать доступ.", "Рөхсәтте кире алып булманы."));
      } else {
        setNote(appText("Ссылка отозвана", "Һылтанма кире алынды"));
      }
      setPending(null);
      finishMutation(attempt);
    } catch {
      if (ownsMutation(attempt) && version === listVersion.current) setBusy(false);
    }
  }

  async function share(contactId: number) {
    const operation = beginMutation();
    if (!operation) return;
    try {
      const created = bookingId
        ? await shareBooking(bookingId, contactId)
        : orderId ? await shareOrder(orderId, contactId) : null;
      if (!ownsMutation(operation)) return;
      setOpen(false);
      if (orderId && (created?.contact_id !== contactId || !(orderShareDeadline(created, orderId) > Date.now()))) {
        return recheck(operation, { contactId });
      }
      if (created) {
        invalidateLinkOperation();
        setShares((previous) => [...(previous ?? []).filter((row) => row.id !== created.id), created]);
        setFocusId(created.id);
      }
      load(undefined, orderId && created ? created : undefined);
      // Отправляет сам человек. SMS близкому может не уйти.
      setNote(appText("Ссылка готова — отправь её близкому сам", "Һылтанма әҙер — яҡын кешегә үҙең ебәр"));
    } catch (error) {
      if (!ownsMutation(operation)) return;
      if (orderId) return recheck(operation, { contactId });
      setNote(error instanceof ApiError && error.message
        ? error.message
        : appText("Не получилось поделиться.", "Уртаҡлашып булманы."));
    } finally {
      finishMutation(operation);
    }
  }

  async function revoke(shareId: number) {
    const operation = beginMutation();
    if (!operation) return;
    invalidateLinkOperation();
    setShares(activeShares.filter((row) => row.id !== shareId));
    if (focusId === shareId) setFocusId(null);
    try {
      if (bookingId) await revokeBookingShare(bookingId, shareId);
      else if (orderId && (await revokeOrderShare(orderId, shareId))?.ok !== true) {
        return recheck(operation, { shareId });
      }
      if (ownsMutation(operation)) track("revoke_share");
    } catch {
      if (!ownsMutation(operation)) return;
      if (orderId) return recheck(operation, { shareId });
      setShares(activeShares);
      setNote(appText("Не получилось отозвать доступ.", "Рөхсәтте кире алып булманы."));
    } finally {
      finishMutation(operation);
    }
  }

  /** Имя контакта по id — в списке ссылок показываем «кому открыто». */
  function contactName(id: number | null): string {
    const c = contacts.find((x) => x.id === id);
    return c?.name || appText("Близкий", "Яҡын кеше");
  }

  const withoutContacts = contacts.length === 0;

  // Ссылка, которую человек отправит близкому сам.
  const focusShare = activeShares.find((s) => s.id === focusId) ?? activeShares.find((s) => tripLiveLink(s));
  const liveLink = tripLiveLink(focusShare);
  const shareKey = liveLink && focusShare ? JSON.stringify([focusShare.id, focusShare.token, liveLink]) : "";
  if (previousShareKey !== shareKey) linkScope.current.epoch += 1;
  linkScope.current.shareKey = shareKey;
  const canSystemShare = typeof navigator !== "undefined" && typeof navigator.share === "function";
  const shareText = (link: string) =>
    appText("Следи за моей поездкой в Юлдаш: ", "Юлдашта минең сәфәремде күҙәт: ") + link;

  function captureLinkOperation(link: string) {
    const deadline = orderId && focusShare ? orderShareDeadline(focusShare, orderId) : Infinity;
    return { shareKey: link === liveLink ? shareKey : "", epoch: linkScope.current.epoch, deadline };
  }

  function currentLinkOperation(owner: ReturnType<typeof captureLinkOperation>): boolean {
    const scope = linkScope.current;
    return ownsCard() && Date.now() < owner.deadline && scope.epoch === owner.epoch &&
      owner.shareKey !== "" && scope.shareKey === owner.shareKey;
  }

  async function copyLink(link: string, owner = captureLinkOperation(link)) {
    if (!currentLinkOperation(owner)) return;
    try {
      await navigator.clipboard.writeText(link);
      if (!currentLinkOperation(owner)) return;
      setNote(appText("Ссылка скопирована", "Һылтанма күсерелде"));
    } catch {
      if (!currentLinkOperation(owner)) return;
      setNote(appText("Не получилось скопировать. Выдели ссылку и скопируй сам.", "Күсереп булманы. Һылтанманы һайлап, үҙең күсер."));
    }
  }

  async function sendLink(link: string) {
    const owner = captureLinkOperation(link);
    if (!currentLinkOperation(owner)) return;
    try {
      await navigator.share({ title: appText("Отправить ссылку", "Һылтанманы ебәреү"), text: shareText(link) });
      if (!currentLinkOperation(owner)) return;
    } catch (e) {
      if (!currentLinkOperation(owner)) return;
      // Закрыл окно «Отправить» сам — не ошибка. Окно не открылось — хотя бы скопируем.
      if (e instanceof DOMException && e.name === "AbortError") return;
      await copyLink(link, owner);
    }
  }

  if (pending) return (
    <div className="act-card" aria-busy={busy}>
      <p role="status">{busy
        ? appText("Проверяем ссылку…", "Һылтанманы тикшерәбеҙ…")
        : appText("Не удалось проверить ссылку", "Һылтанманы тикшереп булманы")}</p>
      {!busy && <button type="button" className="btn-soft" onClick={() => recheck(pending.operation, pending.change)}>
        {appText("Повторить", "Ҡабатлау")}
      </button>}
    </div>
  );

  return (
    <div className="act-card">
      <div className="act-card__title">
        <IconUsers size={18} /> {appText("Поделиться поездкой", "Сәфәр менән бүлешеү")}
      </div>
      <p className="act-card__text">
        {appText(
          "Близкий увидит поездку на карте в браузере — приложение ему не нужно.",
          "Яҡын кеше сәфәрҙе браузерҙа картала күрер — уға ҡушымта кәрәкмәй."
        )}
      </p>

      {/* Кому уже открыто + отзыв */}
      {activeShares.length > 0 && (
        <div className="list" style={{ marginTop: 0, marginBottom: 12 }}>
          {activeShares.map((s) => (
            <div key={s.id} className="list-row">
              <span className="list-row__icon">
                <IconCheck size={20} />
              </span>
              <div className="list-row__main">
                <div className="list-row__title">{contactName(s.contact_id)}</div>
                <div className="list-row__sub">
                  {appText("Ссылка активна", "Һылтанма әүҙем")}
                </div>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={() => revoke(s.id)}
                disabled={busy}
                aria-label={appText("Отозвать доступ", "Рөхсәтте кире алыу")}
              >
                <IconTrash size={20} />
              </button>
            </div>
          ))}
        </div>
      )}

      {/* Ссылка на живую поездку: её отправляет человек сам — SMS близкому мы не обещаем. */}
      {liveLink && !open && (
        <div className="share-link">
          <strong className="share-link__title">{appText("Ссылка для близкого", "Яҡын кеше өсөн һылтанма")}</strong>
          <div className="share-link__url">{liveLink}</div>
          <div className="act-card__actions">
            <button type="button" className="btn-soft" onClick={() => copyLink(liveLink)}>
              <IconCopy size={18} /> {appText("Скопировать", "Күсереү")}
            </button>
            {canSystemShare && (
              <button type="button" className="btn-primary" onClick={() => sendLink(liveLink)}>
                <IconShare size={18} /> {appText("Отправить", "Ебәреү")}
              </button>
            )}
          </div>
        </div>
      )}

      {withoutContacts ? (
        <Link className="btn-soft" to="/trusted" style={{ display: "block", textAlign: "center" }}>
          {appText("Добавить близкого", "Яҡын кешене өҫтәү")}
        </Link>
      ) : open ? (
        <div className="list" style={{ marginTop: 0 }}>
          {contacts.map((c) => (
            <button
              key={c.id}
              type="button"
              className="list-row list-row--link"
              onClick={() => share(c.id)}
              disabled={busy}
            >
              <span className="list-row__icon">
                <IconUsers size={20} />
              </span>
              <div className="list-row__main">
                <div className="list-row__title">{c.name}</div>
                {c.relation && <div className="list-row__sub">{c.relation}</div>}
              </div>
            </button>
          ))}
          <button type="button" className="btn-ghost" onClick={() => setOpen(false)}>
            {appText("Отмена", "Баш тартыу")}
          </button>
        </div>
      ) : (
        <button
          type="button"
          className="btn-soft"
          style={{ width: "100%" }}
          onClick={() => setOpen(true)}
          disabled={busy}
        >
          <IconShare size={18} />{" "}
          {activeShares.length > 0
            ? appText("Поделиться ещё с кем-то", "Тағы кемгәлер ебәреү")
            : appText("Поделиться поездкой с близким", "Яҡын кешегә ебәреү")}
        </button>
      )}

      {note && <p className="demand__quiet">{note}</p>}
    </div>
  );
}
