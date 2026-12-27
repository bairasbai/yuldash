// ================================================================
//  «Готовность к работе» на сегодня (580-ФЗ) — GET/POST /taxi/pretrip.
//  Зеркало Android TaxiDocsScreens.kt (часть PretripCheck).
//
//  Честно называем это самодекларацией, а не медосмотром: медцентра
//  у платформы нет. Но осознанное действие работает и без врача,
//  а при разборе ДТП видно, что человек заявил в этот день.
//  Все три пункта обязательны — «частично готов» это не готов.
// ================================================================
import { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { confirmPretrip, fetchPretrip, type PretripState } from "../api/instant";
import { LoadingList, ErrorState, EmptyStateCard } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconCheck, IconHeart, IconShield, IconWarn, IconWheel } from "../components/Icons";
import { formatWhen } from "../utils/format";
import { useVisibleInterval } from "../utils/useVisibleInterval";

type Status = "loading" | "error" | "soon" | "ready";
type PretripDraft = { health: boolean; car: boolean; sober: boolean; note: string };
type PretripReadMode = "initial" | "verify" | "refresh";
type PretripRead = { mode: PretripReadMode; controller: AbortController };
type PretripView = {
  owner: NonNullable<ReturnType<typeof getAccountSession>>;
  lifetime: AbortController;
  status: Status;
  reading: PretripRead | null;
  confirming: boolean;
  confirmed: boolean;
  uncertain: boolean;
  draft: PretripDraft;
};

const emptyDraft: PretripDraft = { health: false, car: false, sober: false, note: "" };

function calendarDay(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

function validPretrip(value: unknown): value is PretripState {
  if (!value || typeof value !== "object") return false;
  const state = value as Partial<PretripState>;
  const timestamp = state.confirmed_at;
  const iso = typeof timestamp === "string"
    ? /^(\d{4}-\d{2}-\d{2})T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?$/.exec(timestamp)
    : null;
  const hasTime = iso !== null && typeof timestamp === "string" && calendarDay(iso[1]) &&
    Number.isFinite(Date.parse(timestamp));
  return typeof state.required === "boolean" && typeof state.confirmed === "boolean" &&
    calendarDay(state.day) && typeof state.note === "string" &&
    (hasTime || (state.confirmed === false && timestamp === null));
}

export default function PretripCheckScreen() {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();
  const auth = useAuth();
  const userId = auth.status === "authed" ? auth.user?.id : undefined;
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const screen = useRef<PretripView | null>(null);

  const [status, setStatus] = useState<Status>("loading");
  const [state, setState] = useState<PretripState | null>(null);
  const [draft, setDraft] = useState(emptyDraft);
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const [checkFailed, setCheckFailed] = useState(false);
  const [err, setErr] = useState("");

  const ownsScreen = useCallback((view: PretripView) =>
    screen.current === view && !view.lifetime.signal.aborted && isAccountSession(view.owner), []);

  const load = useCallback(async (view: PretripView, mode: PretripReadMode = "initial") => {
    if (!ownsScreen(view) || view.reading || view.confirming) return;
    const read = { mode, controller: new AbortController() };
    view.reading = read;
    const ownsRead = () => ownsScreen(view) && view.reading === read;
    const updateStatus = (next: Status) => {
      view.status = next;
      setStatus(next);
    };
    if (mode === "verify") {
      setChecking(true);
      setCheckFailed(false);
    } else if (mode === "initial") updateStatus("loading");

    try {
      const result = await fetchPretrip(read.controller.signal, {
        owner: view.owner,
        allowAttempt: async () => ownsRead(),
      });
      if (!ownsRead()) return;
      if (!validPretrip(result)) throw new TypeError("Invalid pretrip state");
      if (mode === "initial") {
        view.draft = { ...emptyDraft, note: result.note };
        setDraft(view.draft);
      } else if (mode === "verify" && !result.confirmed) {
        view.draft = { ...view.draft };
        setDraft(view.draft);
      } else if (mode === "refresh" && view.confirmed !== result.confirmed) {
        view.draft = { ...emptyDraft };
        setDraft(view.draft);
        setErr("");
      }
      view.confirmed = result.confirmed;
      view.uncertain = false;
      setUnknown(false);
      setCheckFailed(false);
      setState(result);
      updateStatus("ready");
    } catch (failure) {
      if (!ownsRead()) return;
      if (mode === "initial") {
        updateStatus(failure instanceof ApiError && [403, 404].includes(failure.status) ? "soon" : "error");
      } else setCheckFailed(true);
    } finally {
      if (ownsRead()) {
        view.reading = null;
        if (mode === "verify") setChecking(false);
      }
    }
  }, [ownsScreen]);

  useLayoutEffect(() => {
    setStatus("loading");
    setState(null);
    setDraft(emptyDraft);
    setBusy(false);
    setChecking(false);
    setUnknown(false);
    setCheckFailed(false);
    setErr("");
    const owner = getAccountSession();
    if (!owner || owner.userId !== userId || owner.generation !== generation || !isAccountSession(owner)) return;

    const view: PretripView = {
      owner, lifetime: new AbortController(), status: "loading", reading: null,
      confirming: false, confirmed: false, uncertain: false, draft: emptyDraft,
    };
    screen.current = view;
    void load(view);
    return () => {
      screen.current = null;
      view.reading?.controller.abort();
      view.lifetime.abort();
    };
  }, [userId, generation, load]);

  function refreshStatus() {
    const view = screen.current;
    if (view?.status === "ready" && !view.uncertain) void load(view, "refresh");
  }

  useVisibleInterval(30_000, refreshStatus, status === "ready" && !unknown);

  const renderedView = screen.current;
  const visibleStatus = renderedView?.owner.userId === userId && renderedView?.owner.generation === generation
    ? status
    : "loading";
  const { health, car, sober, note } = draft;
  const allChecked = health && car && sober;

  function editable(view: PretripView | null): view is PretripView {
    return view !== null && ownsScreen(view) && view.status === "ready" && view.draft === draft &&
      !view.confirmed && !view.confirming && !view.uncertain && (!view.reading || view.reading.mode === "refresh");
  }

  function edit<K extends keyof PretripDraft>(field: K, value: PretripDraft[K]) {
    if (!editable(renderedView)) return;
    renderedView.draft = { ...draft, [field]: value };
    setDraft(renderedView.draft);
  }

  function retry(verify = false) {
    const view = renderedView;
    if (!view || !ownsScreen(view) || view.draft !== draft ||
        !(verify ? view.uncertain : view.status === "error")) return;
    void load(view, verify ? "verify" : "initial");
  }

  async function confirm() {
    const view = renderedView;
    if (!allChecked || !editable(view)) return;
    view.confirming = true;
    const read = view.reading;
    view.reading = null;
    read?.controller.abort();
    setBusy(true);
    setErr("");
    let attempted = false;
    try {
      const result = await confirmPretrip({
        health_ok: health,
        car_ok: car,
        no_alcohol: sober,
        note: note.trim().slice(0, 300),
      }, {
        owner: view.owner,
        signal: view.lifetime.signal,
        beforePost: () => {
          if (!ownsScreen(view) || !view.confirming || view.draft !== draft) {
            throw new DOMException("Pretrip form changed", "AbortError");
          }
          attempted = true;
        },
      });
      if (!ownsScreen(view)) return;
      if (!validPretrip(result) || !result.confirmed) throw new TypeError("Missing pretrip confirmation");
      view.confirmed = true;
      setCheckFailed(false);
      setState(result);
    } catch (failure) {
      if (!ownsScreen(view)) return;
      if (!attempted || (failure instanceof ApiError && [400, 422].includes(failure.status))) {
        // Прежняя кнопка уже использована. Новая отправка требует текущей редакции формы.
        view.draft = { ...view.draft };
        setDraft(view.draft);
        setErr(failure instanceof ApiError && failure.message ? failure.message :
          appText("Не получилось. Проверь ответы и повтори.", "Булманы. Яуаптарҙы тикшереп, ҡабатла."));
      } else {
        view.uncertain = true;
        setUnknown(true);
      }
    } finally {
      if (ownsScreen(view)) {
        view.confirming = false;
        setBusy(false);
      }
    }
  }

  const items: { on: boolean; set: (v: boolean) => void; title: string; sub: string; icon: JSX.Element }[] = [
    {
      on: health,
      set: (value) => edit("health", value),
      title: appText("Чувствую себя хорошо", "Үҙемде яҡшы тоям"),
      sub: appText("Выспался, могу вести машину", "Йоҡлағанмын, машина йөрөтә алам"),
      icon: <IconHeart size={20} />,
    },
    {
      on: car,
      set: (value) => edit("car", value),
      title: appText("Машина исправна", "Машина төҙөк"),
      sub: appText("Тормоза, свет, резина, стёкла — в порядке", "Тормоз, ут, резина, быяла — тәртиптә"),
      icon: <IconWheel size={20} />,
    },
    {
      on: sober,
      set: (value) => edit("sober", value),
      title: appText("Алкоголя не было", "Эсемлек эсмәнем"),
      sub: appText(
        "И лекарств, которые влияют на реакцию",
        "Реакцияға тәьҫир иткән дарыуҙар ҙа юҡ"
      ),
      icon: <IconShield size={20} />,
    },
  ];

  const done = [health, car, sober].filter(Boolean).length;

  return (
    <>
      <SubHeader title={appText("Готовность к работе", "Эшкә әҙерлек")} onBack={() => navigate(-1)} />
      <div className="cabinet">
        {visibleStatus === "loading" && <LoadingList count={3} />}
        {visibleStatus === "soon" && (
          <EmptyStateCard
            icon={<IconShield size={30} />}
            title={appText("Скоро здесь", "Тиҙҙән бында")}
            text={appText(
              "Раздел включится после ближайшего обновления.",
              "Был бүлек яҡын яңыртыуҙан һуң эшләй башлар."
            )}
          />
        )}
        {visibleStatus === "error" && <ErrorState onRetry={() => retry()} />}

        {visibleStatus === "ready" && state && (
          <>
            {state.confirmed && checkFailed ? (
              <ErrorState onRetry={refreshStatus} />
            ) : state.confirmed ? (
              /* PretripDoneCard: печать вырастает, заголовок 19 Bold, пожелание, время отметки. */
              <section className="pretrip-done">
                <span className="pretrip-done__seal" aria-hidden><IconCheck size={32} /></span>
                <strong>{appText("Готовность подтверждена", "Әҙерлек раҫланды")}</strong>
                <span>{appText("Хорошей смены и лёгкой дороги 💚", "Уңышлы смена һәм еңел юл 💚")}</span>
                {state.confirmed_at && (
                  <small>{appText("Отмечено: ", "Билдәләнде: ")}{formatWhen(state.confirmed_at, ru)}</small>
                )}
              </section>
            ) : (
              <>
                {/* PretripIntroCard: что это и почему честно. */}
                <section className="pretrip-intro">
                  <strong>{appText("Перед выходом на линию", "Линияға сығыр алдынан")}</strong>
                  <p>
                    {appText(
                      "Отметь три пункта — раз в день. Это не медосмотр: врача у нас нет, и мы не будем притворяться. Это твоё слово, и оно остаётся записью — если что-то случится, будет видно, что ты подтвердил в этот день.",
                      "Өс пунктты билдәлә — көнөнә бер тапҡыр. Был медосмотр түгел: табибыбыҙ юҡ, һәм беҙ уны уйнап күрһәтмәйбеҙ. Был — һинең һүҙең, ул яҙма булып ҡала: берәй хәл булһа, ошо көндә нимә раҫлағаның күренәсәк."
                    )}
                  </p>
                  <p className={state.required ? "is-required" : ""}>
                    {state.required
                      ? appText("Сегодня без этой отметки заказы такси брать нельзя.", "Бөгөн был билдәһеҙ такси заказдары алып булмай.")
                      : appText(
                          "Пока не обязательно — но отметка сохранится и пригодится при разборе.",
                          "Әлегә мотлаҡ түгел — әммә билдә һаҡлана һәм тикшереүҙә ярҙам итә."
                        )}
                  </p>
                </section>

                {/* PretripProgress: «ОТМЕЧЕНО · 2 / 3» и полоска 4dp. */}
                <div className="pretrip-progress">
                  <div className="pretrip-progress__row">
                    <span>{appText("ОТМЕЧЕНО", "БИЛДӘЛӘНГӘН")}</span>
                    <b className={done === items.length ? "is-done" : ""}>{done} / {items.length}</b>
                  </div>
                  <div className="pretrip-progress__track" aria-hidden>
                    <div className="pretrip-progress__fill" style={{ width: `${(done / items.length) * 100}%` }} />
                  </div>
                </div>

                {items.map((it) => (
                  <button
                    key={it.title}
                    type="button"
                    role="checkbox"
                    aria-checked={it.on}
                    disabled={busy || unknown}
                    className={"pretrip-item" + (it.on ? " is-on" : "")}
                    onClick={() => it.set(!it.on)}
                  >
                    <span className="pretrip-item__bubble" aria-hidden>{it.icon}</span>
                    <span className="pretrip-item__text">
                      <strong>{it.title}</strong>
                      <small>{it.sub}</small>
                    </span>
                    <span className="pretrip-item__mark" aria-hidden>{it.on && <IconCheck size={14} />}</span>
                  </button>
                ))}

                <label className="field dl-field">
                  <span className="field__label">{appText("Заметка (необязательно)", "Билдә (мотлаҡ түгел)")}</span>
                  <textarea
                    className="field__input field__area dl-field__area"
                    rows={2}
                    maxLength={300}
                    value={note}
                    disabled={busy || unknown}
                    onChange={(e) => edit("note", e.target.value)}
                    placeholder={appText("«Заменил лампу ближнего света»", "«Яҡын ут лампаһын алмаштырҙым»")}
                  />
                  <span className="field__hint">
                    {note.length === 0
                      ? appText("Коротко, до 300 знаков", "Ҡыҫҡа, 300 билдәгә тиклем")
                      : appText(`${note.length} / 300`, `${note.length} / 300`)}
                  </span>
                </label>

                <div className="pretrip-confirm">
                  {unknown ? (
                    <>
                      <p className="docs-notice is-error" role="alert">
                        {appText("Не удалось подтвердить готовность. Проверь статус.", "Әҙерлекте раҫлап булманы. Торошто тикшер.")}
                      </p>
                      <button type="button" className="btn-soft" onClick={() => retry(true)} disabled={checking}>
                        {checking ? appText("Проверяем…", "Тикшерәбеҙ…") : appText("Проверить статус", "Торошто тикшереү")}
                      </button>
                    </>
                  ) : (
                    <button type="button" className="btn-primary submit-btn" onClick={confirm} disabled={!allChecked || busy}>
                      {busy ? appText("Отмечаем…", "Билдәләйбеҙ…") : appText("Подтвердить готовность", "Әҙерлекте раҫлау")}
                    </button>
                  )}
                  {checkFailed && (
                    <p className="docs-notice is-error" role="status">
                      {appText("Не получилось проверить статус.", "Торошто тикшереп булманы.")}
                    </p>
                  )}
                  {!allChecked && (
                    <p className="dl-blocked pretrip-confirm__hint">
                      {appText(
                        "Если хоть один пункт не про тебя сегодня — не выезжай. Заказы подождут, здоровье нет.",
                        "Бөгөн пункттарҙың береһе лә тап килмәһә — сыҡма. Заказдар көтә, ә һаулыҡ көтмәй."
                      )}
                    </p>
                  )}
                  {err && (
                    <div className="docs-notice is-error" role="alert">
                      <IconWarn size={20} />
                      <span>{err}</span>
                    </div>
                  )}
                </div>
              </>
            )}
          </>
        )}
      </div>
    </>
  );
}
