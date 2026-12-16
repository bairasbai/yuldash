import { useCallback, useRef, useState } from "react";
import { ApiError } from "../api/client";
import { inviteCodriver, readCodriverOwner, revokeCodriver, sameInvitation, type CodriverOwnerState } from "../api/codriver";
import { fetchRide, type CodriverSummary, type Ride } from "../api/rides";
import { useLang } from "../i18n/lang";
import { formatWhen } from "../utils/format";
import type { TripPassOwner } from "../utils/tripPass";
import { useCodriverAction, useRefreshCodriverWhenVisible } from "../utils/useCodriverAction";
import AlertDialog from "./AlertDialog";
import CodriverName from "./CodriverName";

export default function RideCodriverAction({ ride, owner, open, onRoster }: {
  ride: Ride; owner: TripPassOwner; open: boolean; onRoster: (rideId: number, summary: CodriverSummary | null) => void;
}) {
  if (ride.driver_id !== owner.userId) return null;
  return <>
    <CodriverName codriver={ride.codriver} />
    {(open || ride.codriver) && ride.status === "active" && !ride.has_departed && <OwnerControl
      key={`${owner.userId}:${owner.generation}:${ride.id}`} rideId={ride.id} owner={owner} open={open} onRoster={onRoster} />}
  </>;
}

function OwnerControl({ rideId, owner, open, onRoster }: {
  rideId: number; owner: TripPassOwner; open: boolean; onRoster: (rideId: number, summary: CodriverSummary | null) => void;
}) {
  const { appText, lang } = useLang();
  const { busy, run } = useCodriverAction(owner);
  const [shown, setShown] = useState(false);
  const [record, setRecord] = useState<CodriverOwnerState | null>(null);
  const [phone, setPhone] = useState("");
  const [error, setError] = useState<unknown>(null);
  const pendingId = useRef<string | null>(null);
  const { userId, generation } = owner;
  const enteredPhone = phone.trim();
  const digits = enteredPhone.replace(/\D/g, "").length;
  const validPhone = /^\+?[0-9() .\u00a0\u202f-]+$/.test(enteredPhone) && digits >= 10 && digits <= 15;
  const canInvite = open && record?.can_invite === true;
  const label = appText("Второй водитель", "Икенсе йөрөтөүсе");
  const retry = appText("Проверить ещё раз", "Тағы бер тикшерергә");
  const checkError = error instanceof ApiError && error.message ? error.message
    : appText("Не получилось проверить приглашение. Повтори.", "Саҡырыуҙы тикшереп булманы. Ҡабатла.");

  const showOwnerState = useCallback(async (value: CodriverOwnerState, signal: AbortSignal, current: () => boolean) => {
    if (!current()) return;
    setRecord(value);
    if (value.status !== "accepted") {
      onRoster(rideId, null);
      return;
    }
    const fresh = await fetchRide(rideId, signal).catch(() => null);
    if (current() && fresh) onRoster(rideId, fresh.codriver ?? null);
  }, [onRoster, rideId]);

  const refresh = useCallback(() => {
    void run(async (signal, current) => {
      setError(null);
      try {
        const value = await readCodriverOwner(rideId, { userId, generation }, signal);
        await showOwnerState(value, signal, current);
      } catch (failure) {
        if (current()) setError(failure);
      }
    });
  }, [generation, rideId, run, showOwnerState, userId]);

  useRefreshCodriverWhenVisible(refresh);

  function clearPhone() {
    pendingId.current = null;
    setPhone("");
  }

  function dismiss() {
    if (busy) return;
    clearPhone();
    setError(null);
    setShown(false);
  }

  function submit() {
    if (!canInvite || !validPhone) return;
    void run(async (signal, current) => {
      setError(null);
      const id = pendingId.current ?? crypto.randomUUID();
      pendingId.current = id;
      try {
        await inviteCodriver(rideId, id, enteredPhone, owner, signal);
        if (!current()) return;
        clearPhone();
        setRecord({ can_invite: false, invitation_id: id, status: "requested" });
        const value = await readCodriverOwner(rideId, owner, signal);
        await showOwnerState(value, signal, current);
      } catch (failure) {
        if (!current()) return;
        const value = await readCodriverOwner(rideId, owner, signal).catch(() => null);
        if (!current()) return;
        if (value) await showOwnerState(value, signal, current);
        if (!current()) return;
        if (sameInvitation(value?.invitation_id, id)) clearPhone();
        else setError(failure);
      }
    });
  }

  function revoke(id: string) {
    void run(async (signal, current) => {
      setError(null);
      try {
        await revokeCodriver(rideId, id, owner, signal);
        if (!current()) return;
        setRecord({ can_invite: false });
        onRoster(rideId, null);
        const value = await readCodriverOwner(rideId, owner, signal);
        await showOwnerState(value, signal, current);
      } catch (failure) {
        if (!current()) return;
        const value = await readCodriverOwner(rideId, owner, signal).catch(() => null);
        if (!current()) return;
        if (value) await showOwnerState(value, signal, current);
        if (!current()) return;
        if (!value || sameInvitation(value.invitation_id, id)) setError(failure);
      }
    });
  }

  return <>
    {(canInvite || record?.status) && <button className="driver-ride__outlined" type="button" data-testid="codriver-open" data-ride-id={rideId}
      onClick={() => setShown(true)}>{label}</button>}
    {!shown && error !== null && <button type="button" className="btn-ghost" onClick={refresh} disabled={busy}>
      {label} · {retry}
    </button>}
    {shown && <AlertDialog modal title={label} onClose={dismiss}
      dismiss={{ label: appText("Закрыть", "Ябыу"), disabled: busy, onClick: dismiss }}>
      {canInvite && <form onSubmit={event => { event.preventDefault(); submit(); }}>
        <label className="field">
          <span className="field__label">{appText("Телефон второго водителя", "Икенсе йөрөтөүсенең телефоны")}</span>
          <input className="field__input" value={phone} data-testid="codriver-phone" type="tel" inputMode="tel" autoComplete="off" maxLength={32}
            disabled={busy} onChange={event => { pendingId.current = null; setPhone(event.target.value); }} required />
        </label>
        <p className="list-row__sub">{appText("Второй водитель появится в карточке после его согласия.",
          "Икенсе йөрөтөүсе ризалашҡас, сәфәр карточкаһында күренәсәк.")}</p>
        <button type="submit" className="btn-primary" data-testid="codriver-invite" disabled={busy || !validPhone}>
          {appText("Пригласить", "Саҡырыу")}
        </button>
      </form>}
      {record?.status && <p role="status" className="list-row__sub">
        {record.status === "accepted"
          ? appText("Второй водитель подтвердил участие.", "Икенсе йөрөтөүсе ҡатнашыуын раҫланы.")
          : appText("Запрос принят. Проверь статус позже.", "Һорау ҡабул ителде. Торошон һуңыраҡ тикшер.")}
      </p>}
      {record?.status === "requested" && record.expires_at && <p className="list-row__sub">
        {appText("Действует до", "Ошо ваҡытҡа тиклем ғәмәлдә")} · {formatWhen(record.expires_at, lang !== "ba")}
      </p>}
      {record && !canInvite && !record.status &&
        <p className="list-row__sub">{appText("Для этого рейса второй водитель недоступен.", "Был рейсҡа икенсе йөрөтөүсе өҫтәп булмай.")}</p>}
      {record?.invitation_id && <button type="button" className="btn-ghost" disabled={busy} onClick={() => revoke(record.invitation_id!)}>
        {record.status === "accepted" ? appText("Убрать второго водителя", "Икенсе йөрөтөүсене алыу")
          : appText("Отозвать приглашение", "Саҡырыуҙы кире алыу")}
      </button>}
      {busy && <p role="status" className="list-row__sub">{appText("Проверяем приглашение…", "Саҡырыуҙы тикшерәбеҙ…")}</p>}
      {error !== null && <p role="alert" className="auth__error">{checkError}</p>}
      <button type="button" className="btn-ghost" onClick={refresh} disabled={busy}>
        {appText("Обновить статус", "Торошон яңыртыу")}
      </button>
    </AlertDialog>}
  </>;
}
