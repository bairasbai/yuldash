// ================================================================
//  Редактор объявления (ads.py, self-serve). RequireAuth.
//  /ads/new — создать; /ads/:id/edit — править черновик/отклонённое.
//  Форма: заголовок / текст / кнопка / ссылка-цель / города (CSV) +
//  выбор пакета (город/маршрут/главный из AD_PACKAGES — цена и срок).
//  «Сохранить черновик» (POST /ads или /ads/{id}) и «На модерацию»
//  (…/submit). Оплата и запуск — после одобрения, в кабинете /ads.
//  Появится на проде после мержа release → мягкая деградация 404/405.
// ================================================================
import { useCallback, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  fetchAdPackages,
  fetchAdsMine,
  createAd,
  updateAd,
  submitAd,
  type AdPackage,
  type AdMine,
} from "../api/ads";
import { RideCardSkeleton } from "../components/States";
import { ListedEmpty, ListedError } from "../components/adminUi";
import { SubHeader } from "./ConsentsScreen";
import { IconCheck, IconMegaphone } from "../components/Icons";
import { kopExactLabel } from "../utils/format";

type Status = "loading" | "error" | "soon" | "unavailable" | "ready";
type Intent = "draft" | "submit";
type EditorView = { request: AbortController; status: Status };

export default function AdEditorScreen() {
  const { id } = useParams<{ id: string }>();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const { status, user } = useAuth();
  const userId = status === "authed" ? user?.id ?? null : null;
  return <EditorForAd key={JSON.stringify([generation, id ?? null, userId])} id={id} generation={generation} userId={userId} />;
}

function EditorForAd({ id, generation, userId }: { id?: string; generation: string; userId: number | null }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const isEdit = id !== undefined;
  const lifetime = useRef<AbortController | null>(null);
  const activeRead = useRef<AbortController | null>(null);
  const activePackages = useRef<AbortController | null>(null);
  const running = useRef(false);
  const saved = useRef<{ id: string; bodyKey: string } | null>(null);

  const [view, setView] = useState<EditorView | null>(null);
  const [packages, setPackages] = useState<AdPackage[]>([]);
  const [packagesError, setPackagesError] = useState(false);
  const [title, setTitle] = useState("");
  const [text, setText] = useState("");
  const [button, setButton] = useState("");
  const [target, setTarget] = useState("");
  const [cities, setCities] = useState("");
  const [pkg, setPkg] = useState("");
  const [busy, setBusy] = useState<Intent | null>(null);
  const [error, setError] = useState<string | null>(null);

  const isCurrent = useCallback((scope: AbortController) => (
    lifetime.current === scope && !scope.signal.aborted &&
    userId !== null && isAccountSession({ generation, userId })
  ), [generation, userId]);

  const load = useCallback(async (scope: AbortController) => {
    if (!isCurrent(scope)) return;
    activeRead.current?.abort();
    activePackages.current?.abort();
    const request = new AbortController();
    activeRead.current = request;
    const { signal } = request;
    const ownsRead = () => isCurrent(scope) && activeRead.current === request && !signal.aborted;
    setView({ request, status: "loading" });

    try {
      const [catalog, mine] = await Promise.all([
        fetchAdPackages(signal)
          .then(items => ({ items, failed: false }))
          .catch((err: unknown) => {
            if (err instanceof ApiError && (err.status === 404 || err.status === 405)) throw err;
            return { items: [] as AdPackage[], failed: true };
          }),
        id !== undefined ? fetchAdsMine(signal) : Promise.resolve<AdMine[]>([]),
      ]);
      if (!ownsRead()) return;
      if (id !== undefined) {
        const ad = mine.find(candidate => candidate.id === id);
        if (!ad || (ad.status !== "draft" && ad.status !== "rejected")) {
          setView({ request, status: "unavailable" });
          return;
        }
        setTitle(ad.title);
        setText(ad.text);
        setButton(ad.button);
        setTarget(ad.target);
        setCities(ad.cities.join(", "));
        setPkg(ad.package ?? "");
      }
      setPackages(catalog.items);
      setPackagesError(catalog.failed);
      setView({ request, status: "ready" });
    } catch (err) {
      if (!ownsRead()) return;
      setView({ request, status: err instanceof ApiError && (err.status === 404 || err.status === 405) ? "soon" : "error" });
    }
  }, [id, isCurrent]);

  useLayoutEffect(() => {
    const scope = new AbortController();
    lifetime.current = scope;
    void load(scope);
    return () => {
      lifetime.current = null;
      scope.abort();
      activeRead.current?.abort();
      activePackages.current?.abort();
    };
  }, [load]);

  function scopeFor(expected: Status): AbortController | null {
    const scope = lifetime.current;
    return scope && isCurrent(scope) && view?.status === expected &&
      activeRead.current === view.request && !view.request.signal.aborted ? scope : null;
  }

  function retry() {
    const scope = scopeFor("error");
    if (scope) void load(scope);
  }

  async function reloadPackages() {
    const scope = scopeFor("ready");
    if (!scope || running.current) return;
    activePackages.current?.abort();
    const request = new AbortController();
    activePackages.current = request;
    const ownsPackages = () => isCurrent(scope) && activePackages.current === request && !request.signal.aborted;
    setPackagesError(false);
    try {
      const items = await fetchAdPackages(request.signal);
      if (ownsPackages()) setPackages(items);
    } catch {
      if (ownsPackages()) setPackagesError(true);
    }
  }

  const body = useMemo(
    () => ({
      title: title.trim(),
      text: text.trim(),
      button: button.trim(),
      target: target.trim(),
      cities: cities.trim(),
      package: pkg,
    }),
    [title, text, button, target, cities, pkg]
  );

  const status = view?.status ?? "loading";
  const canDraft = status === "ready" && title.trim().length > 0 && busy === null;
  const canSave = canDraft && pkg.length > 0;

  async function save(intent: Intent) {
    const scope = scopeFor("ready");
    if (!scope || running.current || (intent === "draft" ? !canDraft : !canSave)) return;
    running.current = true;
    setBusy(intent);
    setError(null);
    try {
      const bodyKey = JSON.stringify(body);
      const targetId = id ?? saved.current?.id;
      let draft = saved.current;
      if (!draft || draft.id !== targetId || draft.bodyKey !== bodyKey) {
        const ad = targetId ? await updateAd(targetId, body) : await createAd(body);
        if (!isCurrent(scope)) return;
        if (typeof ad?.id !== "string" || !/^[1-9]\d*$/.test(ad.id) || (targetId && ad.id !== targetId)) {
          setError(appText("Не удалось подтвердить сохранение.", "Һаҡлауҙы раҫлап булманы."));
          return;
        }
        draft = { id: ad.id, bodyKey };
        saved.current = draft;
      }

      if (!isCurrent(scope)) return;
      if (intent === "submit") {
        const submitted = await submitAd(draft.id);
        if (!isCurrent(scope)) return;
        if (submitted?.id !== draft.id) {
          setError(appText("Не удалось подтвердить отправку.", "Ебәреүҙе раҫлап булманы."));
          return;
        }
      }
      navigate("/ads");
    } catch (err) {
      if (isCurrent(scope)) {
        setError(err instanceof ApiError && err.message ? err.message : intent === "draft"
          ? appText("Не получилось сохранить. Попробуй снова.", "Һаҡларға булманы. Ҡабат ҡара.")
          : appText("Не получилось отправить. Попробуй снова.", "Ебәрергә булманы. Ҡабат ҡара."));
      }
    } finally {
      running.current = false;
      if (isCurrent(scope)) setBusy(null);
    }
  }

  return (
    <>
      <SubHeader
        title={isEdit ? appText("Изменить объявление", "Иғланды үҙгәртергә") : appText("Новое объявление", "Яңы иғлан")}
        onBack={() => {
          if (!busy) navigate(-1);
        }}
      />
      <div className="alist">
        {status === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}

        {status === "soon" && (
          <ListedEmpty
            icon={<IconMegaphone size={34} />}
            title={appText("Реклама скоро", "Реклама тиҙҙән")}
            subtitle={appText("Кабинет рекламы включится после обновления сервиса.", "Реклама кабинеты яңыртыуҙан һуң эшләй башлар.")}
          />
        )}

        {status === "error" && <ListedError onRetry={retry} />}

        {status === "unavailable" && (
          <ListedEmpty
            title={appText("Объявление недоступно для редактирования", "Иғланды үҙгәртеп булмай")}
            subtitle={appText("Текущий статус виден в кабинете.", "Ағымдағы торошо кабинетта күренә.")}
          />
        )}

        {status === "ready" && (
          <>
            <label className="field">
              <span className="field__label">{appText("Заголовок", "Башлыҡ")}</span>
              <input className="field__input" type="text" maxLength={120} value={title} disabled={busy !== null} onChange={(e) => setTitle(e.target.value)} />
            </label>
            <label className="field">
              <span className="field__label">{appText("Описание", "Аңлатма")}</span>
              <textarea className="field__input field__area" rows={3} maxLength={2000} value={text} disabled={busy !== null} onChange={(e) => setText(e.target.value)} />
            </label>
            <label className="field">
              <span className="field__label">{appText("Текст кнопки (напр. «Позвонить»)", "Төймә тексты (мәҫ. «Шылтыратырға»)")}</span>
              <input className="field__input" type="text" maxLength={60} value={button} disabled={busy !== null} onChange={(e) => setButton(e.target.value)} />
            </label>
            <label className="field">
              <span className="field__label">{appText("Ссылка или телефон", "Һылтанма йәки телефон")}</span>
              <input className="field__input" type="text" maxLength={300} value={target} disabled={busy !== null} onChange={(e) => setTarget(e.target.value)} />
            </label>
            <label className="field">
              <span className="field__label">{appText("Город(а) через запятую — пусто = все", "Ҡала(лар) өтөр аша — буш = бөтәһе")}</span>
              <input className="field__input" type="text" maxLength={500} value={cities} disabled={busy !== null} onChange={(e) => setCities(e.target.value)} />
            </label>

            <strong className="acard__title">{appText("Тариф", "Тариф")}</strong>
            {packages.length === 0 && packagesError && (
              /* Без тарифов «На модерацию» не сработает — честно объясняем и даём повтор. */
              <div className="queue-section queue-section--plain">
                <span className="acard__sub acard__grow">{appText("Не удалось загрузить тарифы", "Тарифтарҙы йөкләп булманы")}</span>
                <button type="button" className="btn-ghost queue-section__go" disabled={busy !== null} onClick={() => void reloadPackages()}>
                  {appText("Повторить", "Ҡабатлау")}
                </button>
              </div>
            )}
            <div className="adpkg-list" role="radiogroup" aria-label={appText("Тариф", "Тариф")}>
              {packages.map((p) => {
                const selected = pkg === p.code;
                return (
                  <button key={p.code} type="button" role="radio" aria-checked={selected} className={"adpkg" + (selected ? " is-on" : "")} disabled={busy !== null} onClick={() => setPkg(p.code)}>
                    <span className="adpkg__dot" aria-hidden>{selected ? <IconCheck size={20} /> : <i />}</span>
                    <strong>{appText(p.title, p.title_ba || p.title)}</strong>
                    <b>
                      {kopExactLabel(p.amount_kop)} / {p.period_days}
                      {appText(" дн", " көн")}
                    </b>
                  </button>
                );
              })}
            </div>

            {error && <div className="auth__error">{error}</div>}

            <div className="acard__actions">
              <button type="button" className="abtn abtn--52 abtn--outline abtn--body" onClick={() => void save("draft")} disabled={!canDraft}>
                {busy === "draft" ? appText("Сохраняем…", "Һаҡлайбыҙ…") : appText("Сохранить", "Һаҡларға")}
              </button>
              <button type="button" className="abtn abtn--52 abtn--body" onClick={() => void save("submit")} disabled={!canSave}>
                {busy === "submit" ? appText("Отправляем…", "Ебәрәбеҙ…") : appText("На модерацию", "Модерацияға")}
              </button>
            </div>
            <small className="acard__date">
              {appText(
                "После отправки объявление проверит модератор. Затем оплатишь размещение — и оно пойдёт в показы.",
                "Ебәргәс, иғланды модератор тикшерә. Аҙаҡ урынлаштырыуҙы түләйһең — һәм ул күрһәтелә башлай."
              )}
            </small>
          </>
        )}
      </div>
    </>
  );
}
