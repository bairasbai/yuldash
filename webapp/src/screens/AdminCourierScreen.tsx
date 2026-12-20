// ================================================================
//  Заявки курьеров → /admin/courier (RequireAdmin).
//  GET /admin/courier-applications?status= — очередь заявок (проверка L1).
//  Селфи с документом защищено (GET /secure/docs/{name}, только админ/владелец) —
//  грузим с Bearer через fetchSecureDoc → blob-URL (как в AdminDrivers).
//  Одобрить: POST /admin/courier-applications/{id}/approve.
//  Отклонить с причиной: POST /admin/courier-applications/{id}/reject {reason}.
//  Двуязычно, все состояния, тач-цели ≥48px.
// ================================================================
import { useCallback, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchCourierApplications,
  approveCourierApp,
  rejectCourierApp,
  fetchSecureDoc,
  type AdminCourierApplication,
} from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton } from "../components/States";
import { AdminFilterChips, AdminIntro, AdminStatusBadge, ListedEmpty, ListedError } from "../components/adminUi";
import { IconBox, IconCar } from "../components/Icons";

const FILTERS: { key: string; ru: string; ba: string }[] = [
  { key: "pending", ru: "На проверке", ba: "Тикшереүҙә" },
  { key: "approved", ru: "Одобрены", ba: "Раҫланған" },
  { key: "rejected", ru: "Отклонены", ba: "Кире ҡағылған" },
  { key: "all", ru: "Все", ba: "Барыһы" },
];

/** courierTransportLabel: легковой / грузовой, незнакомое — как есть. */
function transportLabel(t: string, appText: (r: string, b: string) => string): string {
  const k = t.toLowerCase();
  if (k === "car") return appText("Легковой", "Еңел машина");
  if (k === "cargo") return appText("Грузовой", "Йөк машинаһы");
  return t;
}

type Decision = "approve" | "reject";
type QueueRead = { filter: string; revision: number; controller: AbortController };
type QueueView = { read: QueueRead } & (
  { phase: "loading" | "error" } | { phase: "ready"; apps: AdminCourierApplication[] }
);
type Decisions = Partial<Record<number, Decision>>;
type Owner = { generation: string; userId: number };
type PreviewRequest = { controller: AbortController; src: string | null };
type Preview = { phase: "loading" } | { phase: "error"; request: PreviewRequest } |
  { phase: "image"; request: PreviewRequest; src: string };

/** Селфи показывается только до смены запроса очереди, заявки или входа. */
function SecureImage({ url, alt, owner, queueSignal, onReady }: {
  url: string | null; alt: string; owner: Owner; queueSignal: AbortSignal; onReady: (ready: boolean) => void;
}) {
  const { appText } = useLang();
  const [preview, setPreview] = useState<Preview>({ phase: "loading" });
  const [attempt, setAttempt] = useState(0);
  const active = useRef<PreviewRequest | null>(null);
  const owns = useCallback((request: PreviewRequest) => (
    active.current === request && !request.controller.signal.aborted && !queueSignal.aborted && isAccountSession(owner)
  ), [owner, queueSignal]);

  const release = useCallback((request: PreviewRequest) => {
    request.controller.abort();
    if (request.src) {
      URL.revokeObjectURL(request.src);
      request.src = null;
    }
    onReady(false);
  }, [onReady]);

  const fail = useCallback((request: PreviewRequest) => {
    if (!owns(request)) return;
    release(request);
    setPreview({ phase: "error", request });
  }, [owns, release]);

  useLayoutEffect(() => {
    if (!url || queueSignal.aborted || !isAccountSession(owner)) return;
    const request: PreviewRequest = { controller: new AbortController(), src: null };
    active.current = request;
    const cancel = () => release(request);
    queueSignal.addEventListener("abort", cancel, { once: true });
    setPreview({ phase: "loading" });
    onReady(false);

    fetchSecureDoc(url, request.controller.signal).then(src => {
      if (!owns(request)) {
        URL.revokeObjectURL(src);
        return;
      }
      request.src = src;
      setPreview({ phase: "image", request, src });
    }).catch(() => fail(request));

    return () => {
      queueSignal.removeEventListener("abort", cancel);
      if (active.current === request) active.current = null;
      release(request);
    };
  }, [attempt, fail, onReady, owner, owns, queueSignal, release, url]);

  async function confirmImage(image: HTMLImageElement, request: PreviewRequest) {
    if (!owns(request)) return;
    try {
      if (typeof image.decode === "function") await image.decode();
      if (!owns(request)) return;
      if (image.naturalWidth > 0) onReady(true);
      else fail(request);
    } catch {
      fail(request);
    }
  }

  if (!url) return <small className="adoc-none">{appText("нет файла", "файл юҡ")}</small>;
  if (preview.phase === "error") {
    return (
      <>
        <small className="adoc-none" role="alert">{appText("Не удалось загрузить файл", "Файлды йөкләп булманы")}</small>
        <button type="button" className="btn-ghost" onClick={() => {
          if (active.current !== preview.request || queueSignal.aborted || !isAccountSession(owner)) return;
          active.current = null;
          setAttempt(previous => previous + 1);
        }}>
          {appText("Повторить загрузку файла", "Файлды ҡабат йөкләргә")}
        </button>
      </>
    );
  }
  if (preview.phase !== "image" || !owns(preview.request)) {
    return <div className="adoc adoc--tall skeleton" aria-hidden />;
  }
  return (
    <a href={preview.src} target="_blank" rel="noreferrer" className="adoc adoc--tall"
      onClick={event => { if (!owns(preview.request)) event.preventDefault(); }}>
      <img src={preview.src} alt={alt} loading="lazy"
        onLoad={event => void confirmImage(event.currentTarget, preview.request)}
        onError={() => fail(preview.request)} />
    </a>
  );
}

export default function AdminCourierScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const { status, user } = useAuth();
  const userId = status === "authed" && user?.role === "admin" ? user.id : null;
  const owner = useMemo(() => userId === null ? null : { generation, userId }, [generation, userId]);
  return <AdminCourierQueue key={JSON.stringify([generation, userId])} owner={owner} />;
}

function AdminCourierQueue({ owner }: { owner: Owner | null }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [view, setView] = useState<QueueView | null>(null);
  const [pending, setPending] = useState<Decisions>({});
  const live = useRef(false);
  const activeRead = useRef<QueueRead | null>(null);
  const revision = useRef(0);
  // Замок принадлежит очереди текущего входа, поэтому смена фильтра не снимает его с заявки.
  const actions = useRef<Decisions>({});

  const ownsQueue = useCallback(() => live.current && owner !== null && isAccountSession(owner), [owner]);
  const ownsRead = useCallback((read: QueueRead) => (
    ownsQueue() && activeRead.current === read && !read.controller.signal.aborted
  ), [ownsQueue]);

  const load = useCallback(async (filter: string) => {
    if (!ownsQueue()) return;
    const previous = activeRead.current;
    const read = { filter, revision: ++revision.current, controller: new AbortController() };
    activeRead.current = read;
    previous?.controller.abort();
    setView({ phase: "loading", read });
    try {
      const list = await fetchCourierApplications(filter, read.controller.signal);
      if (!ownsRead(read)) return;
      const rank = (app: AdminCourierApplication) => app.status === "pending" ? 1 : 0;
      const apps = [...list].sort((a, b) => rank(b) - rank(a) || (b.created_at ?? "").localeCompare(a.created_at ?? ""));
      setView({ phase: "ready", read, apps });
    } catch {
      if (ownsRead(read)) setView({ phase: "error", read });
    }
  }, [ownsQueue, ownsRead]);

  useLayoutEffect(() => {
    live.current = true;
    void load("pending");
    return () => {
      live.current = false;
      const read = activeRead.current;
      activeRead.current = null;
      read?.controller.abort();
    };
  }, [load]);

  function retry() {
    if (view?.phase === "error" && ownsRead(view.read)) void load(view.read.filter);
  }

  async function decide(read: QueueRead, app: AdminCourierApplication, decision: Decision, reason: string, onError: (message: string) => void) {
    if (!ownsRead(read) || app.status !== "pending" || actions.current[app.id] || (decision === "reject" && !reason)) return;
    actions.current = { ...actions.current, [app.id]: decision };
    setPending(actions.current);
    const report = (message: string) => { if (ownsRead(read)) onError(message); };
    try {
      const result = decision === "approve" ? await approveCourierApp(app.id) : await rejectCourierApp(app.id, reason);
      if (!ownsQueue()) return;
      const expected = decision === "approve" ? "approved" : "rejected";
      if (result?.id !== app.id || result.status !== expected) {
        report(appText("Ответ по заявке не подтверждён.", "Заявка буйынса яуап раҫланманы."));
        return;
      }
      if (activeRead.current) void load(activeRead.current.filter);
    } catch (err) {
      report(err instanceof ApiError && err.message
        ? err.message
        : appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла."));
    } finally {
      const next = { ...actions.current };
      delete next[app.id];
      actions.current = next;
      if (ownsQueue()) setPending(next);
    }
  }

  const filter = view?.read.filter ?? "pending";
  const state = view?.phase ?? "loading";
  const apps = view?.phase === "ready" ? view.apps : [];

  return (
    <>
      <SubHeader title={appText("Курьеры", "Курьерҙар")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>
          {appText(
            "Заявки «Стать курьером»: сверь селфи с документом, транспорт и кто пригласил, потом одобри или отклони с причиной.",
            "«Курьер булыу» заявкалары: документ менән селфины, транспортты һәм кем саҡырғанын тикшер, аҙаҡ раҫла йәки сәбәп менән кире ҡаҡ."
          )}
        </AdminIntro>

        <AdminFilterChips
          label={appText("Фильтр заявок", "Заявка фильтры")}
          options={FILTERS.map((f) => ({ key: f.key, label: appText(f.ru, f.ba) }))}
          value={filter}
          onChange={value => { if (value !== activeRead.current?.filter) void load(value); }}
        />

        {state === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {state === "error" && <ListedError onRetry={retry} />}

        {state === "ready" && apps.length === 0 && (
          <ListedEmpty
            title={appText("Заявок нет", "Заявка юҡ")}
            subtitle={appText("Здесь появятся соседи, которые хотят возить посылки.", "Бында бандероль илтергә теләгән күршеләр күренер.")}
          />
        )}

        {owner && view?.phase === "ready" && apps.map((app, index) => (
          <CourierCard key={JSON.stringify([view.read.revision, app.id, app.selfie_url])} app={app} index={index}
            owner={owner} read={view.read} busy={pending[app.id]}
            onDecide={(decision, reason, onError) => void decide(view.read, app, decision, reason, onError)} />
        ))}
      </div>
    </>
  );
}

function CourierCard({
  app, index, owner, read, busy, onDecide,
}: {
  app: AdminCourierApplication;
  index: number;
  owner: Owner;
  read: QueueRead;
  busy: Decision | undefined;
  onDecide: (decision: Decision, reason: string, onError: (message: string) => void) => void;
}) {
  const { appText } = useLang();
  const [error, setError] = useState<string | null>(null);
  const [rejecting, setRejecting] = useState(false);
  const [reason, setReason] = useState("");
  const [photoReady, setPhotoReady] = useState(false);
  const decoded = useRef(false);
  const onPhotoReady = useCallback((ready: boolean) => {
    decoded.current = ready;
    setPhotoReady(ready);
  }, []);

  function decide(decision: Decision) {
    if (decision === "approve" && !decoded.current) return;
    setError(null);
    onDecide(decision, reason.trim(), setError);
  }

  const isCargo = app.transport === "cargo";

  return (
    <article className="acard" style={{ animationDelay: `calc(var(--cascade-in) * ${Math.min(index, 6)})` }}>
      <div className="acard__row">
        <strong className="acard__title acard__grow">{app.name || appText("Без имени", "Исемһеҙ")}</strong>
        <AdminStatusBadge status={app.status} />
      </div>
      {app.phone && <span className="acard__sub">{app.phone}</span>}
      <span className="acard__text acard__iconline acard__iconline--green">
        {isCargo ? <IconBox size={18} /> : <IconCar size={18} />}
        {appText("Транспорт: ", "Транспорт: ") + transportLabel(app.transport, appText)}
      </span>
      {app.invited_by_name && <span className="atext atext--green acard__caption">{appText("Пригласил: ", "Саҡырҙы: ") + app.invited_by_name}</span>}
      <span className="acard__label">{appText("Селфи с документом (сверь лицо)", "Документ менән селфи (йөҙҙө сағыштыр)")}</span>
      <SecureImage key={JSON.stringify([owner.generation, app.id, app.selfie_url])}
        url={app.selfie_url} alt={appText("Фото документа курьера", "Курьер документы фотоһы")}
        owner={owner} queueSignal={read.controller.signal} onReady={onPhotoReady} />
      {app.status === "rejected" && app.reject_reason && (
        <span className="acard__text acard__text--danger">{appText("Причина: ", "Сәбәбе: ") + app.reject_reason}</span>
      )}

      {error && <div className="auth__error">{error}</div>}

      {app.status === "pending" && (
        <>
          <div className="acard__actions">
            <button type="button" className="abtn abtn--48" onClick={() => decide("approve")} disabled={Boolean(busy) || !photoReady}>
              {busy === "approve" ? appText("…", "…") : appText("Одобрить", "Раҫлау")}
            </button>
            <button
              type="button"
              className="abtn abtn--48 abtn--outline abtn--red"
              onClick={() => {
                setRejecting((v) => !v);
                setReason("");
              }}
              disabled={Boolean(busy)}
            >
              {appText("Отклонить", "Кире ҡағыу")}
            </button>
          </div>
          {rejecting && (
            <div className="acard__reject">
              <label className="field">
                <span className="field__label">{appText("Почему отклоняешь (увидит курьер)", "Ниңә кире ҡағаһың (курьер күрер)")}</span>
                <input className="field__input" value={reason} onChange={(e) => setReason(e.target.value.slice(0, 300))} autoFocus />
              </label>
              <button type="button" className="abtn abtn--48 abtn--danger" onClick={() => decide("reject")} disabled={Boolean(busy) || !reason.trim()}>
                {busy === "reject" ? appText("…", "…") : appText("Отклонить с причиной", "Сәбәп менән кире ҡағыу")}
              </button>
            </div>
          )}
        </>
      )}
    </article>
  );
}
