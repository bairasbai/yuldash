import { useLayoutEffect, useRef, useState } from "react";
import {
  answerFallbackOffer, matchesFallbackReceipt, mayRepeatFallbackOffer, proposeFallbackOffer,
  readFallbackOfferReceipt, readFallbackOffers, sendFallbackOffer,
  type FallbackOfferCommand, type FallbackOfferState,
} from "../api/bookingFallbackOffer";
import { isDetourOutcomeUncertain, type DetourKind } from "../api/bookingDetour";
import { ApiError, getAccountSession, isAccountSession } from "../api/client";
import { useLang } from "../i18n/lang";
import { useVisibleInterval } from "../utils/useVisibleInterval";

interface Props {
  bookingId: number;
  role: "driver" | "passenger";
  meetingVersion?: number;
  onChanged: (acceptedKind?: DetourKind) => void;
}

type Recovery = { command: FallbackOfferCommand; repeatAllowed: boolean };
type Busy = "read" | "write" | "verify";
const online = () => typeof navigator === "undefined" || navigator.onLine !== false;

/** Scope a private offer and any in-memory retry to this exact card and meeting version. */
export function DetourFallbackOffer({ bookingId, role, meetingVersion, onChanged }: Props) {
  const session = getAccountSession();
  if (!session) return null;
  return <OfferCard key={JSON.stringify([session.generation, session.userId, bookingId, role, meetingVersion])}
    bookingId={bookingId} role={role} onChanged={onChanged} />;
}

function OfferCard({ bookingId, role, onChanged }: Props) {
  const { appText } = useLang();
  const [owner] = useState(getAccountSession);
  const lifetime = useRef<AbortController | null>(null);
  const operation = useRef<AbortController | null>(null);
  const snapshot = useRef<FallbackOfferState | null>();
  const [view, setView] = useState<FallbackOfferState | null>();
  const [busy, setBusy] = useState<Busy>();
  const [error, setError] = useState<string>();
  const [outdated, setOutdated] = useState(false);
  const [recovery, setRecovery] = useState<Recovery>();
  const onChangedRef = useRef(onChanged);
  onChangedRef.current = onChanged;

  const sendError = () => appText("Не получилось отправить. Повтори попытку.", "Ебәреп булманы. Ҡабатлап ҡара.");
  const readError = () => appText("Не получилось загрузить заезд", "Өҫтәмә инеүҙе тейәп булманы");

  function applyView(fresh: FallbackOfferState | null) {
    snapshot.current = fresh;
    setView(fresh);
  }

  async function run(
    kind: Busy, task: (signal: AbortSignal, current: () => boolean) => Promise<void>,
  ) {
    const mounted = lifetime.current;
    if (!mounted || mounted.signal.aborted || operation.current || !owner || !isAccountSession(owner)) return;
    const controller = new AbortController();
    operation.current = controller;
    const current = () => !mounted.signal.aborted && !controller.signal.aborted && isAccountSession(owner);
    setBusy(kind);
    try {
      await task(controller.signal, current);
    } finally {
      if (operation.current === controller) operation.current = null;
      if (current()) setBusy(undefined);
    }
  }

  async function refresh() {
    if (!owner || recovery) return;
    await run("read", async (signal, current) => {
      try {
        const fresh = await readFallbackOffers(bookingId, owner, signal);
        if (!current()) return;
        const previous = snapshot.current?.pending;
        if (previous && fresh?.pending?.offer_id !== previous.offer_id) {
          const receipt = await readFallbackOfferReceipt(bookingId, owner, signal, previous.offer_id);
          if (!current()) return;
          onChangedRef.current(receipt?.decision === "accept" && receipt.revision === previous.revision
            ? previous.kind : undefined);
        }
        applyView(fresh);
        setError(undefined);
      } catch {
        if (current()) setError(readError());
      }
    });
  }

  useLayoutEffect(() => {
    const mounted = new AbortController();
    lifetime.current = mounted;
    void refresh();
    return () => {
      mounted.abort();
      operation.current?.abort();
      operation.current = null;
    };
    // The card key owns its entire lifetime, including the authenticated account and meeting version.
  }, []);

  useVisibleInterval(10000, refresh, !recovery);

  async function check(
    command: FallbackOfferCommand, signal: AbortSignal, current: () => boolean,
    mayRepeat = true, failureMessage = sendError(),
  ) {
    if (!owner) return false;
    setBusy("verify");
    try {
      const readExact = () => readFallbackOfferReceipt(bookingId, owner, signal, command.body.offer_id);
      let receipt = await readExact();
      if (!current()) return false;
      let exact = matchesFallbackReceipt(command, receipt) ? receipt : null;
      let acceptedKind = exact?.decision === "accept" ? command.body.kind : undefined;
      if (acceptedKind) onChangedRef.current(acceptedKind);
      const fresh = await readFallbackOffers(bookingId, owner, signal);
      if (!current()) return false;
      if ((receipt === null || exact && command.path === "/answer" && !exact.decision) &&
          !mayRepeatFallbackOffer(role, command, receipt, fresh)) {
        // The first POST can commit after the receipt read, before the fresh state arrives.
        receipt = await readExact();
        if (!current()) return false;
        exact = matchesFallbackReceipt(command, receipt) ? receipt : null;
        if (exact?.decision === "accept") {
          acceptedKind = command.body.kind;
          onChangedRef.current(acceptedKind);
        }
      }
      if (receipt !== null && !exact) throw new Error("Unexpected fallback offer receipt");
      applyView(fresh);
      const saved = Boolean(exact && (command.path === "" || exact.decision === command.body.decision));
      const stillAvailable = mayRepeatFallbackOffer(role, command, receipt, fresh);
      const superseded = !saved && !stillAvailable;
      const repeatAllowed = mayRepeat && stillAvailable;
      setRecovery(repeatAllowed ? { command, repeatAllowed: true } : undefined);
      setOutdated(superseded);
      setError(saved || superseded ? undefined : failureMessage);
      if (!acceptedKind) onChangedRef.current();
      return repeatAllowed;
    } catch {
      if (current()) {
        setRecovery(mayRepeat ? { command, repeatAllowed: false } : undefined);
        setError(appText("Не получилось проверить, сохранилось ли действие", "Ғәмәлдең һаҡланыуын тикшереп булманы"));
      }
      return false;
    }
  }

  async function send(command: FallbackOfferCommand, signal: AbortSignal, current: () => boolean, wasUncertain = false) {
    if (!owner || !current()) return;
    setOutdated(false);
    if (!online()) {
      setRecovery({ command, repeatAllowed: false });
      setError(sendError());
      return;
    }
    setBusy("write");
    setRecovery(undefined);
    setError(undefined);
    let saved;
    try {
      saved = await sendFallbackOffer(bookingId, owner, signal, command, () => current() && online());
      if (!current()) return;
      if (!matchesFallbackReceipt(command, saved) || (command.path === "/answer" && saved.decision !== command.body.decision)) {
        await check(command, signal, current);
        return;
      }
    } catch (failure) {
      if (!current()) return;
      await check(command, signal, current, wasUncertain || isDetourOutcomeUncertain(failure),
        failure instanceof ApiError ? failure.message : sendError());
      return;
    }
    applyView(null);
    onChangedRef.current(saved.decision === "accept" ? command.body.kind : undefined);
    try {
      const fresh = await readFallbackOffers(bookingId, owner, signal);
      if (!current()) return;
      if (command.path === "" && fresh?.pending?.offer_id !== saved.offer_id) {
        // The other participant could already answer while this card reads the new offer.
        const receipt = await readFallbackOfferReceipt(bookingId, owner, signal, saved.offer_id);
        if (!current()) return;
        if (matchesFallbackReceipt(command, receipt) && receipt.decision === "accept") onChangedRef.current(command.body.kind);
      }
      applyView(fresh);
    } catch {
      if (current()) setError(readError());
    }
  }

  function start(command: FallbackOfferCommand) {
    if (busy || recovery || error || !view || snapshot.current !== view) return;
    void run("write", (signal, current) => send(command, signal, current));
  }

  function recover() {
    if (!recovery || busy) return;
    const { command, repeatAllowed } = recovery;
    void run("verify", async (signal, current) => {
      const maySend = await check(command, signal, current);
      if (repeatAllowed && maySend && current()) await send(command, signal, current, true);
    });
  }

  if (!owner || !isAccountSession(owner)) return null;
  const pending = view?.pending;
  const targets = role === "driver" && view?.can_propose && !pending ? view.targets : [];
  if (!pending && !targets.length && !error && !recovery && !outdated && busy !== "write" && busy !== "verify") return null;

  const disabled = Boolean(busy || recovery || error);
  const stopKind = (kind: DetourKind) => kind === "pickup" ? appText("Посадка", "Ултырыу") : appText("Высадка", "Төшөү");

  return (
    <div className="act-card" data-detour-fallback={bookingId}>
      {pending && <>
        <b>{role === "driver" ? appText("Ждём ответа пассажира", "Юлсының яуабын көтәбеҙ")
          : appText("Водитель предложил запасную остановку", "Йөрөтөүсе запас туҡталышты тәҡдим итте")}</b>
        <p className="act-card__text">{stopKind(pending.kind)} · {pending.fallback}</p>
        {role === "driver" ? (
          <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={disabled}
            onClick={() => start(answerFallbackOffer(pending, "withdraw"))}>
            {appText("Отозвать предложение", "Тәҡдимде кире алырға")}
          </button>
        ) : <>
          {view?.can_accept && <button type="button" className="btn-primary" style={{ minHeight: 48 }} disabled={disabled}
            onClick={() => start(answerFallbackOffer(pending, "accept"))}>
            {appText("Перейти на запасную остановку", "Запас туҡталышҡа күсергә")}
          </button>}
          <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={disabled}
            onClick={() => start(answerFallbackOffer(pending, "decline"))}>
            {appText("Оставить прежнюю точку", "Элекке урынды ҡалдырырға")}
          </button>
        </>}
      </>}
      {targets.map(target => (
        <button key={target.kind} type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={disabled}
          onClick={() => view && start(proposeFallbackOffer(target, view.revision))}>
          {appText("Предложить запасную остановку", "Запас туҡталышты тәҡдим итергә")} · {stopKind(target.kind)} · {target.fallback}
        </button>
      ))}
      {busy === "write" && <p role="status">{appText("Отправляем…", "Ебәрәбеҙ…")}</p>}
      {busy === "verify" && <p role="status">
        {appText("Проверяем, сохранилось ли действие", "Ғәмәл һаҡланғанмы, тикшерәбеҙ")}
      </p>}
      {outdated && <p role="status">{appText("Действие больше недоступно", "Ғәмәл хәҙер мөмкин түгел")}</p>}
      {error && <div role="alert">
        <p>{error}</p>
        <button type="button" className="btn-ghost" style={{ minHeight: 48 }} disabled={Boolean(busy)}
          onClick={recovery ? recover : refresh}>
          {recovery && !recovery.repeatAllowed ? appText("Проверить ещё раз", "Тағы бер тикшерергә")
            : appText("Повторить", "Ҡабатлау")}
        </button>
      </div>}
    </div>
  );
}
