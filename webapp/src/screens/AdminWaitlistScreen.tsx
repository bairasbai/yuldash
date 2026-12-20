// ================================================================
//  Лист ожидания → /admin/waitlist (RequireAdmin).
//  GET /admin/waitlist?role=&invited= — счётчики (по всей базе) + список по фильтрам.
//  Отметить волну: POST /admin/waitlist/invite {ids} (проставит invited_at).
//  CSV-экспорт показанных строк: GET /admin/waitlist/page.csv?ids=... (с токеном → скачивание).
//  Телефоны видит только админ (152-ФЗ). Двуязычно, все состояния, тач-цели ≥48px.
// ================================================================
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { API_BASE, ApiError, getSessionGeneration, getToken } from "../api/client";
import {
  fetchWaitlist,
  inviteWaitlist,
  type WaitlistResponse,
  type WaitlistEntry,
} from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton } from "../components/States";
import { AdminIntro, AdminStatCard, ListedEmpty, ListedError } from "../components/adminUi";
import { IconShare } from "../components/Icons";
import { reconcileSession, subscribeSessionChanges } from "../utils/sessionCredentials";

type State = "loading" | "error" | "ready";

/** Фильтры как в приложении: роль — радио («Все / Пассажиры / Водители»), статус — переключаемые «Ждут» / «Позваны». */
type RoleFilter = "" | "passenger" | "driver";

export default function AdminWaitlistScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [roleFilter, setRoleFilter] = useState<RoleFilter>("");
  const [invitedFilter, setInvitedFilter] = useState<boolean | null>(false);
  const [reloadKey, setReloadKey] = useState(0);
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const [loadState, setLoadState] = useState<{
    role: RoleFilter; invited: boolean | null; reload: number; generation: string; phase: State;
  }>({
    role: roleFilter, invited: invitedFilter, reload: reloadKey, generation, phase: "loading",
  });
  const [data, setData] = useState<WaitlistResponse | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [inviting, setInviting] = useState(false);
  const [exporting, setExporting] = useState(false);
  const exportRequest = useRef<AbortController | null>(null);
  const viewKey = JSON.stringify([generation, roleFilter, invitedFilter, reloadKey]);
  const currentView = useRef(viewKey);
  currentView.current = viewKey;
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const filters = { role: roleFilter, invited: invitedFilter, reload: reloadKey, generation };
    setLoadState({ ...filters, phase: "loading" });
    setSelected(new Set());
    setExporting(false);
    fetchWaitlist({
      role: roleFilter || undefined,
      invited: invitedFilter ?? undefined,
      limit: 500,
      signal,
    })
      .then((res) => {
        if (signal.aborted || generation !== getSessionGeneration()) return;
        setData(res);
        setLoadState({ ...filters, phase: "ready" });
      })
      .catch((e) => {
        if (signal.aborted || generation !== getSessionGeneration() || e?.name === "AbortError") return;
        setLoadState({ ...filters, phase: "error" });
      });
    return () => {
      controller.abort();
      exportRequest.current?.abort();
      exportRequest.current = null;
    };
  }, [roleFilter, invitedFilter, reloadKey, generation]);

  function toggle(id: number) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function invite() {
    if (inviting || selected.size === 0) return;
    setInviting(true);
    setError(null);
    setNotice(null);
    try {
      const res = await inviteWaitlist([...selected]);
      setNotice(appText(`Волна помечена: ${res.invited}`, `Тулҡын билдәләнде: ${res.invited}`)); // DRAFT
      setReloadKey((key) => key + 1);
    } catch (e) {
      setError(e instanceof ApiError && e.message ? e.message : appText("Не получилось отметить волну.", "Тулҡынды билдәләп булманы.") /* DRAFT */);
    } finally {
      setInviting(false);
    }
  }

  const state = loadState.role === roleFilter && loadState.invited === invitedFilter
    && loadState.reload === reloadKey && loadState.generation === generation
    ? loadState.phase
    : "loading";
  const rows = state === "ready" ? data?.items ?? [] : [];
  const canExport = state === "ready" && rows.length > 0 && !exporting;

  async function exportCsv() {
    if (!canExport || exportRequest.current || viewKey !== currentView.current || generation !== getSessionGeneration()) return;
    const request = new AbortController();
    exportRequest.current = request;
    const current = () => !request.signal.aborted && viewKey === currentView.current && generation === getSessionGeneration();
    setExporting(true);
    setError(null);
    try {
      const query = new URLSearchParams({ ids: rows.map((entry) => entry.id).join(",") });
      if (roleFilter) query.set("role", roleFilter);
      if (invitedFilter !== null) query.set("invited", String(invitedFilter));
      await reconcileSession();
      if (!current()) return;
      const token = getToken();
      if (!token) throw new Error("csv authorization unavailable");
      const res = await fetch(`${API_BASE}/admin/waitlist/page.csv?${query}`, {
        headers: { Authorization: `Bearer ${token}` },
        signal: request.signal,
        cache: "no-store",
      });
      if (!res.ok || res.headers.get("content-type")?.split(";")[0] !== "text/csv") {
        throw new Error(`csv ${res.status}`);
      }
      const csv = await res.text();
      const lines = csv.split("\r\n");
      const phones = new Set(rows.map((entry) => entry.phone));
      if (lines.shift() !== '"phone"' || lines.pop() !== "" || lines.length !== rows.length ||
          lines.some((line) => {
            const cell = /^"(\+?\p{Decimal_Number}{10,15})"$/u.exec(line);
            return !cell || !phones.delete(cell[1]);
          }) || phones.size !== 0) {
        throw new Error("unexpected csv rows");
      }
      await reconcileSession();
      if (!current()) return;
      const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
      const a = document.createElement("a");
      try {
        a.href = url;
        a.download = "waitlist.csv";
        document.body.appendChild(a);
        a.click();
      } finally {
        a.remove();
        URL.revokeObjectURL(url);
      }
    } catch {
      if (current()) {
        setError(appText("Не удалось выгрузить CSV.", "CSV-ны төшөрөп булманы.")); // DRAFT
      }
    } finally {
      if (exportRequest.current === request) {
        exportRequest.current = null;
        setExporting(false);
      }
    }
  }

  return (
    <>
      <SubHeader title={appText("Лист ожидания", "Көтөү исемлеге")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>
          {appText(
            "Ранний доступ: кто ждёт запуска такси. Выбери записи и пометь волну — рассылку делаешь сам, СМС отсюда не уходят.",
            "Иртә инеү: такси асылыуын кем көтә. Яҙмаларҙы һайла ла тулҡынды билдәлә — хәбәрҙе үҙең ебәрәһең, СМС бынан китмәй."
          )}
        </AdminIntro>

        {/* Счётчики: всего / ждут / позваны, пассажиры / водители — по всей базе, не по фильтру. */}
        {data && (
          <>
            <div className="astat-row">
              <AdminStatCard label={appText("Всего", "Барлығы")} value={String(data.total)} />
              <AdminStatCard label={appText("Ждут", "Көтәләр")} value={String(data.total - data.invited)} />
              <AdminStatCard label={appText("Позваны", "Саҡырылған")} value={String(data.invited)} />
            </div>
            <div className="astat-row">
              <AdminStatCard label={appText("Пассажиры", "Пассажирҙар")} value={String(data.by_role.passenger)} />
              <AdminStatCard label={appText("Водители", "Йөрөтөүселәр")} value={String(data.by_role.driver)} />
            </div>
            {data.by_city.length > 0 && (
              <div className="afilter-row" aria-label={appText("По городам", "Ҡалалар буйынса")}>
                {data.by_city.map((c) => (
                  <span key={c.city} className="acity-chip">
                    {c.city} · {c.count}
                  </span>
                ))}
              </div>
            )}
          </>
        )}

        {/* Фильтры: роль — радио, «Ждут» / «Позваны» — переключаются повторным нажатием. */}
        <div className="afilter-row" role="group" aria-label={appText("Фильтр листа ожидания", "Көтөү фильтры")}>
          {(
            [
              ["", appText("Все", "Барыһы")],
              ["passenger", appText("Пассажиры", "Пассажирҙар")],
              ["driver", appText("Водители", "Йөрөтөүселәр")],
            ] as [RoleFilter, string][]
          ).map(([key, label]) => (
            <button
              key={key || "all"}
              type="button"
              role="radio"
              aria-checked={roleFilter === key}
              className={"afilter" + (roleFilter === key ? " is-on" : "")}
              onClick={() => setRoleFilter(key)}
            >
              {label}
            </button>
          ))}
          <button
            type="button"
            aria-pressed={invitedFilter === false}
            className={"afilter" + (invitedFilter === false ? " is-on" : "")}
            onClick={() => setInvitedFilter(invitedFilter === false ? null : false)}
          >
            {appText("Ждут", "Көтәләр")}
          </button>
          <button
            type="button"
            aria-pressed={invitedFilter === true}
            className={"afilter" + (invitedFilter === true ? " is-on" : "")}
            onClick={() => setInvitedFilter(invitedFilter === true ? null : true)}
          >
            {appText("Позваны", "Саҡырылған")}
          </button>
        </div>

        {notice && <p className="dl-hint">{notice}</p>}
        {error && <div className="auth__error">{error}</div>}

        {state === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {state === "error" && <ListedError onRetry={() => setReloadKey((key) => key + 1)} />}

        {state === "ready" && rows.length === 0 && (
          <ListedEmpty
            title={appText("Пока никого", "Әлегә бер кем дә юҡ")}
            subtitle={appText("Здесь появятся номера с лендинга и из приложения.", "Бында лендингтан һәм ҡушымтанан номерҙар күренер.")}
          />
        )}

        {rows.map((e) => <WaitRow key={e.id} entry={e} selected={selected.has(e.id)} onToggle={() => toggle(e.id)} />)}

        {/* Пометить волну — появляется, когда что-то выбрано. */}
        {state === "ready" && selected.size > 0 && (
          <button type="button" className="abtn abtn--tall" onClick={invite} disabled={inviting}>
            {inviting
              ? appText("…", "…")
              : appText(`Пометить волну (${selected.size})`, `Тулҡынды билдәләү (${selected.size})`)}
          </button>
        )}

        {/* Есть только в вебе: выгрузка CSV для рассылки. */}
        <button type="button" className="abtn abtn--text" onClick={exportCsv} disabled={!canExport}
          aria-busy={exporting} aria-describedby="waitlist-csv-fields">
          <IconShare size={18} />{state === "ready"
            ? appText(`Выгрузить CSV (${rows.length})`, `CSV төшөрөү (${rows.length})`)
            : appText("Выгрузить CSV", "CSV төшөрөү")}
        </button>
        <p className="dl-hint" id="waitlist-csv-fields">
          {appText("В файле только номера телефонов.", "Файлда тик телефон номерҙары.")}
        </p>
      </div>
    </>
  );
}

/** Строка листа: чекбокс (позванных заново не помечаем), телефон 16 Bold, «город · роль · дата», бейдж «Позван». */
function WaitRow({ entry, selected, onToggle }: { entry: WaitlistEntry; selected: boolean; onToggle: () => void }) {
  const { appText } = useLang();
  const invited = !!entry.invited_at;
  const meta = [
    entry.city || "",
    entry.role === "driver" ? appText("водитель", "йөрөтөүсе") : appText("пассажир", "пассажир"),
    entry.created_at.slice(0, 10),
  ]
    .filter(Boolean)
    .join("  ·  ");
  return (
    <label className="await">
      <input
        type="checkbox"
        className="await__check"
        checked={selected}
        onChange={onToggle}
        disabled={invited}
        aria-label={appText("Выбрать для волны", "Тулҡынға һайлау")}
      />
      <span className="await__text">
        <strong>{entry.phone}</strong>
        <small>{meta}</small>
      </span>
      {invited && <span className="abadge abadge--ok">{appText("Позван", "Саҡырылған")}</span>}
    </label>
  );
}
