import { useCallback, useState } from "react";
import { ApiError } from "../api/client";
import { answerCodriver, readCodriverInvitations, type CodriverInvitation } from "../api/codriver";
import { useLang } from "../i18n/lang";
import { formatWhen } from "../utils/format";
import type { TripPassOwner } from "../utils/tripPass";
import { useCodriverAction, useRefreshCodriverWhenVisible } from "../utils/useCodriverAction";

type PendingAnswer = Pick<CodriverInvitation, "invitation_id" | "terms_version"> & { accept: boolean };

export default function CodriverInvitations({ owner, open }: { owner: TripPassOwner; open: boolean }) {
  const { appText, lang } = useLang();
  const { run, busy } = useCodriverAction(owner);
  const [invitations, setInvitations] = useState<CodriverInvitation[] | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [unresolved, setUnresolved] = useState<PendingAnswer | null>(null);
  const [needsReload, setNeedsReload] = useState(false);
  const { userId, generation } = owner;

  const read = useCallback(async (signal: AbortSignal, current: () => boolean) => {
    const items = await readCodriverInvitations({ userId, generation }, signal);
    if (current()) {
      setInvitations(items);
      setNeedsReload(false);
    }
    return items;
  }, [generation, userId]);

  const reload = useCallback(() => {
    void run(async (signal, current) => {
      setError(null);
      try {
        const items = await read(signal, current);
        if (current()) setUnresolved(value => items.some(item => item.invitation_id === value?.invitation_id &&
          item.status === "pending" && item.terms_version === value.terms_version) ? value : null);
      } catch (failure) {
        if (current()) setError(failure);
      }
    });
  }, [read, run]);

  useRefreshCodriverWhenVisible(reload);

  function answer(item: CodriverInvitation, accept: boolean) {
    const attempt = unresolved ?? { invitation_id: item.invitation_id, terms_version: item.terms_version, accept };
    if (needsReload || item.status !== "pending" || attempt.invitation_id !== item.invitation_id || attempt.accept !== accept ||
        !Number.isSafeInteger(attempt.terms_version) || attempt.terms_version < 0) return;
    void run(async (signal, current) => {
      setError(null);
      try {
        await answerCodriver(attempt.invitation_id, attempt.accept, attempt.terms_version, owner, signal);
        if (!current()) return;
        setInvitations(items => items?.flatMap<CodriverInvitation>(value => value.invitation_id === attempt.invitation_id
          ? accept ? [{ ...value, status: "accepted" }] : [] : [value]) ?? null);
        setUnresolved(null);
      } catch (failure) {
        if (!current()) return;
        const stale = failure instanceof ApiError && failure.code === "ride_terms_changed";
        const items = await read(signal, current).catch(() => null);
        if (!current()) return;
        const actual = items?.find(value => value.invitation_id === attempt.invitation_id);
        const answered = actual?.status === "accepted";
        const refused = failure instanceof ApiError && failure.status >= 400 && failure.status < 500;
        if (answered || (items && !actual)) {
          setUnresolved(null);
          if (!answered && accept) setError(failure);
          return;
        }
        if (stale && !items) setNeedsReload(true);
        setUnresolved(stale || refused || (actual && actual.terms_version !== attempt.terms_version) ? null : attempt);
        setError(failure);
      }
    });
  }

  const visible = open ? invitations : invitations?.filter(item => item.status === "accepted");
  if (!open && !visible?.length) return null;

  return <section className="info-list" data-testid="codriver-invitations" aria-label={appText("Приглашения в рейсы", "Рейсҡа саҡырыуҙар")}>
    <h3>{appText("Приглашения в рейсы", "Рейсҡа саҡырыуҙар")}</h3>
    {visible?.map(item => <article className="driver-ride" key={item.invitation_id} data-ride-id={item.ride_id}>
      <strong>{item.from_city} → {item.to_city}</strong>
      <p className="list-row__sub">{item.driver_name} · {formatWhen(item.depart_at, lang !== "ba")}</p>
      {item.status === "accepted"
        ? <p role="status" className="list-row__sub">{appText("Участие подтверждено", "Ҡатнашыу раҫланды")}</p>
        : <div className="driver-ride__row">
          <button type="button" className="driver-ride__outlined" data-testid="codriver-accept" disabled={busy || needsReload || (unresolved !== null &&
            (item.invitation_id !== unresolved.invitation_id || !unresolved.accept))}
            onClick={() => answer(item, true)}>{appText("Принять", "Ҡабул итеү")}</button>
          <button type="button" className="driver-ride__outlined" disabled={busy || needsReload || (unresolved !== null &&
            (item.invitation_id !== unresolved.invitation_id || unresolved.accept))}
            onClick={() => answer(item, false)}>{appText("Отклонить", "Кире ҡағыу")}</button>
        </div>}
    </article>)}
    {visible?.length === 0 && <p className="list-row__sub">{appText("Приглашений пока нет.", "Саҡырыуҙар әлегә юҡ.")}</p>}
    {busy && <p role="status" className="list-row__sub">{appText("Проверяем приглашения…", "Саҡырыуҙарҙы тикшерәбеҙ…")}</p>}
    {error !== null && <p role="alert" className="auth__error">{error instanceof ApiError && error.message
      ? error.message
      : appText("Не получилось проверить приглашения. Повтори.", "Саҡырыуҙарҙы тикшереп булманы. Ҡабатла.")}</p>}
    <button type="button" className="btn-ghost" onClick={reload} disabled={busy}>
      {appText("Обновить приглашения", "Саҡырыуҙарҙы яңыртыу")}
    </button>
  </section>;
}
