import { useEffect, useRef, useState } from "react";
import { ApiError, getAccountSession, isAccountSession } from "../api/client";
import { closeRideDetourRequests, fetchDriverRides } from "../api/driver";
import type { Ride } from "../api/rides";
import { useLang } from "../i18n/lang";
import type { TripPassOwner } from "../utils/tripPass";
import AlertDialog from "./AlertDialog";

const ANSWER_WAIT_MS = 10_000;

function isClosedAt(value: unknown): value is string {
  return typeof value === "string" && /(?:Z|\+00:00)$/.test(value) && Number.isFinite(Date.parse(value));
}

async function withAnswerWait<T>(scope: AbortSignal, read: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const request = new AbortController();
  const abort = () => request.abort();
  if (scope.aborted) abort();
  else scope.addEventListener("abort", abort, { once: true });
  const timer = setTimeout(abort, ANSWER_WAIT_MS);
  try {
    return await read(request.signal);
  } finally {
    clearTimeout(timer);
    scope.removeEventListener("abort", abort);
  }
}

export default function RideCloseDetourRequestsAction({ ride }: { ride: Ride }) {
  const owner = getAccountSession();
  if (!owner || ride.driver_id !== owner.userId) return null;
  return <OwnedDetourClose key={`${owner.generation}:${owner.userId}:${ride.id}`} ride={ride} owner={owner} />;
}

function OwnedDetourClose({ ride, owner }: { ride: Ride; owner: TripPassOwner }) {
  const { appText } = useLang();
  const [closedHere, setClosedHere] = useState(false);
  const [unavailableFor, setUnavailableFor] = useState<Ride | null>(null);
  const [dialog, setDialog] = useState<object | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const shown = useRef<object | null>(null);
  const operation = useRef<AbortController | null>(null);
  const closed = closedHere || isClosedAt(ride.detour_requests_closed_at);
  const canClose = !closed && unavailableFor !== ride && ride.can_close_detour_requests === true &&
    ride.status === "active" && !ride.has_departed;
  const eligible = useRef(canClose);
  eligible.current = canClose;

  useEffect(() => () => {
    shown.current = null;
    operation.current?.abort();
    operation.current = null;
  }, [canClose]);

  function open() {
    if (shown.current || !eligible.current || !isAccountSession(owner)) return;
    const marker = {};
    shown.current = marker;
    setDialog(marker);
    setBusy(false);
    setFailed(false);
  }

  function dismiss(marker: object) {
    if (shown.current !== marker || operation.current || !isAccountSession(owner)) return;
    shown.current = null;
    setDialog(null);
  }

  async function close(marker: object) {
    const current = () => shown.current === marker && eligible.current && isAccountSession(owner);
    if (operation.current || !current()) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy(true);
    setFailed(false);
    try {
      const reply = await withAnswerWait(controller.signal, signal =>
        closeRideDetourRequests(ride.id, owner, signal, async () => current() && !signal.aborted));
      if (!current()) return;
      if (reply?.id !== ride.id || !isClosedAt(reply.detour_requests_closed_at)) {
        throw new TypeError("Expected detour closure receipt");
      }
      setClosedHere(true);
    } catch (error) {
      if (!current()) return;
      if (!(error instanceof ApiError) || [0, 404, 408, 409].includes(error.status) || error.status >= 500) {
        const rows = await withAnswerWait(controller.signal, signal => fetchDriverRides("all", signal, owner))
          .catch(() => undefined);
        if (!current()) return;
        const fresh = rows?.find(item => item.id === ride.id && item.driver_id === owner.userId);
        if (isClosedAt(fresh?.detour_requests_closed_at)) {
          setClosedHere(true);
          return;
        }
        if (rows && (fresh?.can_close_detour_requests !== true || fresh.status !== "active" || fresh.has_departed)) {
          setUnavailableFor(ride);
          return;
        }
      }
      setFailed(true);
    } finally {
      if (operation.current === controller) {
        operation.current = null;
        if (current()) setBusy(false);
      }
    }
  }

  if (!isAccountSession(owner)) return null;
  if (closed) return <p className="list-row__sub" role="status">
    {appText("Новые заявки на заезд закрыты", "Өҫтәмә инеүгә яңы ғаризалар ябылды")}
  </p>;
  if (!canClose) return null;
  const title = appText("Закрыть заявки на заезд", "Өҫтәмә инеүгә ғаризаларҙы ябыу");

  return <>
    <button type="button" className="driver-ride__outlined" onClick={open}>{title}</button>
    {dialog && shown.current === dialog ? <AlertDialog
      modal
      title={title}
      text={appText("Ранее поданные заявки сохранятся. Открыть приём заново для этого рейса нельзя.",
        "Алдан бирелгән ғаризалар һаҡланасаҡ. Был рейсҡа ҡабул итеүҙе яңынан асып булмай.")}
      descriptionId={`detour-requests-close-${ride.id}`}
      confirm={{
        label: busy ? appText("Закрываем…", "Ябабыҙ…") : appText("Закрыть", "Ябыу"),
        onClick: () => void close(dialog),
        disabled: busy,
      }}
      dismiss={{ label: appText("Отмена", "Кире алыу"), onClick: () => dismiss(dialog), disabled: busy }}
      onClose={() => dismiss(dialog)}
    >
      {failed ? <p className="auth__error" role="alert">
        {appText("Не получилось закрыть заявки. Повтори.", "Ғаризаларҙы ябып булманы. Ҡабатла.")}
      </p> : null}
    </AlertDialog> : null}
  </>;
}
