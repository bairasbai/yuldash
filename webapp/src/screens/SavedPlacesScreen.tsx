// ================================================================
//  «Мои адреса» — сохранённые места (Дом / Работа / свои).
//  GET/POST /places/saved, DELETE /places/saved/{id}. RequireAuth.
//  Адрес вводится вручную; если геокодер доступен — подсказываем
//  координаты (мягкая деградация: 404/ошибка → просто ручной ввод).
// ================================================================
import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { useAuth } from "../auth/AuthProvider";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  deleteSavedPlace,
  fetchSavedPlaces,
  upsertSavedPlace,
  type SavedPlace,
  type SavedPlaceKind,
} from "../api/places";
import { geocode, type GeoHit } from "../api/discovery";
import { LoadingList, ErrorState } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import RecentPlaces from "../components/RecentPlaces";
import { IconHome, IconWork, IconPin, IconTrash, IconCheck } from "../components/Icons";

type Status = "loading" | "error" | "ready";
type ListState = { phase: Status };
type Owner = NonNullable<ReturnType<typeof getAccountSession>>;
type Address = { text: string; coords: { lat: number; lng: number } | null; lookup: boolean };
type Hits = { query: Address; items: GeoHit[] };
type Removal = { phase: "sending" | "unknown" | "rejected" };
type PlaceRead = {
  controller: AbortController;
  removed: Set<number>;
  unknown: Map<number, Removal>;
};

const emptyAddress: Address = { text: "", coords: null, lookup: false };

function kindIcon(kind: string) {
  if (kind === "home") return <IconHome size={22} />;
  if (kind === "work") return <IconWork size={22} />;
  return <IconPin size={22} />;
}

export default function SavedPlacesScreen() {
  const { status, user } = useAuth();
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const owner = getAccountSession();
  if (status !== "authed" || !owner || owner.userId !== user?.id || owner.generation !== generation) return null;
  return <SavedPlacesForAccount key={generation + ":" + owner.userId} account={owner} />;
}

function SavedPlacesForAccount({ account }: { account: Owner }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [owner] = useState(() => account);
  const lifetime = useRef<AbortController | null>(null);
  const activeRead = useRef<PlaceRead | null>(null);
  const [listState, setListState] = useState<ListState>(() => ({ phase: "loading" }));
  const currentListState = useRef(listState);
  const status = listState.phase;
  const [places, setPlaces] = useState<SavedPlace[]>([]);
  const livePlaces = useRef<SavedPlace[]>([]);
  const [removals, setRemovals] = useState<ReadonlyMap<number, Removal>>(() => new Map());
  const activeRemovals = useRef(new Map<number, Removal>());
  const [checking, setChecking] = useState(false);
  const [checkError, setCheckError] = useState(false);

  const [kind, setKind] = useState<SavedPlaceKind>("custom");
  const [label, setLabel] = useState("");
  const [address, setAddress] = useState(emptyAddress);
  const currentAddress = useRef(emptyAddress);
  const [matches, setMatches] = useState<Hits | null>(null);
  const currentMatches = useRef<Hits | null>(null);
  const [busy, setBusy] = useState(false);
  const saving = useRef(false);
  const [error, setError] = useState<string | null>(null);

  const owns = useCallback(() => lifetime.current?.signal.aborted === false && isAccountSession(owner), [owner]);
  const putStatus = useCallback((phase: Status) => {
    const next = { phase };
    currentListState.current = next;
    setListState(next);
  }, []);
  const putPlaces = useCallback((rows: SavedPlace[]) => {
    livePlaces.current = rows;
    setPlaces(rows);
  }, []);
  const putHits = useCallback((next: Hits | null) => {
    currentMatches.current = next;
    setMatches(next);
  }, []);
  function putAddress(next: Address) {
    currentAddress.current = next;
    setAddress(next);
    putHits(null);
  }

  const load = useCallback(async (shown?: ReadonlyMap<number, Removal>) => {
    if (!owns()) return;
    const verify = shown !== undefined;
    const unknown = new Map([...activeRemovals.current].filter(([, item]) => item.phase === "unknown"));
    if (shown && (activeRead.current || !unknown.size || unknown.size !== shown.size ||
        [...unknown].some(([id, item]) => shown.get(id) !== item))) return;
    const read: PlaceRead = {
      controller: new AbortController(), removed: new Set(), unknown: verify ? unknown : new Map(),
    };
    activeRead.current?.controller.abort();
    activeRead.current = read;
    const current = () => owns() && activeRead.current === read && !read.controller.signal.aborted;
    const keepUntilResolved = (row: SavedPlace) => {
      const removal = activeRemovals.current.get(row.id);
      return removal?.phase === "sending" || (removal?.phase === "unknown" && read.unknown.get(row.id) !== removal);
    };
    setChecking(verify);
    setCheckError(false);
    if (!verify) putStatus("loading");

    try {
      const rows = await fetchSavedPlaces(read.controller.signal, {
        owner, allowAttempt: async () => current(), oneShot: verify,
      });
      if (!current()) return;
      if (!Array.isArray(rows) || rows.some(row => !row || !Number.isSafeInteger(row.id) || row.id <= 0 ||
        typeof row.kind !== "string" || typeof row.address !== "string" || typeof row.label !== "string") ||
        new Set(rows.map(row => row.id)).size !== rows.length) throw new TypeError("Invalid saved-place list");
      const listed = rows.filter(row => !read.removed.has(row.id));
      const listedIds = new Set(listed.map(row => row.id));
      // Чтение не закрывает ещё выполняющееся удаление или неизвестный исход вне этой сверки.
      const retained = livePlaces.current.filter(row => !listedIds.has(row.id) && keepUntilResolved(row));
      putPlaces([...listed, ...retained]);
      for (const [id, item] of read.unknown) {
        if (activeRemovals.current.get(id) === item) activeRemovals.current.delete(id);
      }
      if (read.unknown.size) setRemovals(new Map(activeRemovals.current));
      putStatus("ready");
    } catch (failure) {
      if (!current()) return;
      if (verify) setCheckError(true);
      // На старом API списка могло не быть. Сбой сверки ничего не подтверждает.
      else if (failure instanceof ApiError && failure.status === 404) {
        putPlaces(livePlaces.current.filter(keepUntilResolved));
        putStatus("ready");
      } else putStatus("error");
    } finally {
      if (current()) {
        activeRead.current = null;
        setChecking(false);
      }
    }
  }, [owner, owns, putPlaces, putStatus]);

  useLayoutEffect(() => {
    if (!isAccountSession(owner)) return;
    const opened = new AbortController();
    lifetime.current = opened;
    void load();
    return () => {
      lifetime.current = null;
      opened.abort();
      activeRead.current?.controller.abort();
      activeRead.current = null;
    };
  }, [load, owner]);

  useEffect(() => {
    const q = address.text.trim();
    if (!address.lookup || q.length < 2 || !owns()) return;
    const ac = new AbortController();
    const current = () => owns() && currentAddress.current === address && !ac.signal.aborted;
    const timer = setTimeout(() => {
      if (!current()) return;
      void geocode(q, ac.signal)
        .then(result => {
          if (current()) {
            const items = result.items.filter(hit => typeof hit.title === "string" && hit.title.trim() &&
              Number.isFinite(hit.lat) && Number.isFinite(hit.lon)).slice(0, 4);
            putHits({ query: address, items });
          }
        })
        .catch(() => {
          if (current()) putHits(null);
        });
    }, 350);
    return () => {
      clearTimeout(timer);
      ac.abort();
    };
  }, [address, owns, putHits]);

  const kinds: { key: SavedPlaceKind; label: string }[] = [
    { key: "home", label: appText("Дом", "Өй") },
    { key: "work", label: appText("Работа", "Эш") },
    { key: "custom", label: appText("Другое", "Башҡа") },
  ];

  async function add() {
    const opened = lifetime.current;
    if (!opened || !owns() || currentAddress.current !== address || !address.text.trim() || saving.current) return;
    saving.current = true;
    setBusy(true);
    setError(null);
    const current = () => owns() && !opened.signal.aborted;
    try {
      await upsertSavedPlace({
        kind, label: label.trim(), address: address.text.trim(),
        lat: address.coords?.lat ?? null, lng: address.coords?.lng ?? null,
      });
      if (!current()) return;
      if (currentAddress.current === address) {
        setLabel("");
        putAddress(emptyAddress);
        setKind("custom");
      }
      void load();
    } catch (failure) {
      if (current()) setError(failure instanceof ApiError && failure.message ? failure.message :
        appText("Не получилось сохранить. Попробуй снова.", "Һаҡлап булманы. Ҡабат ҡара."));
    } finally {
      if (current()) {
        saving.current = false;
        setBusy(false);
      }
    }
  }

  function putRemoval(id: number, removal?: Removal) {
    if (removal) activeRemovals.current.set(id, removal);
    else activeRemovals.current.delete(id);
    setRemovals(new Map(activeRemovals.current));
  }

  async function remove(place: SavedPlace, rendered: Removal | undefined) {
    const opened = lifetime.current;
    if (!opened || !owns() || !livePlaces.current.includes(place) || activeRemovals.current.get(place.id) !== rendered ||
        (rendered && rendered.phase !== "rejected")) return;
    const started: Removal = { phase: "sending" };
    putRemoval(place.id, started);
    const current = () => owns() && !opened.signal.aborted && activeRemovals.current.get(place.id) === started;
    let attempted = false;
    try {
      const result = await deleteSavedPlace(place.id, {
        owner, signal: opened.signal,
        allowAttempt: async () => {
          attempted = current() && livePlaces.current.includes(place);
          return attempted;
        },
      });
      if (!current()) return;
      if (result?.ok !== true) {
        putRemoval(place.id, { phase: "unknown" });
        return;
      }
      // Чтение, начатое до ACK, может вернуть ту же строку.
      activeRead.current?.removed.add(place.id);
      putPlaces(livePlaces.current.filter(row => row.id !== place.id));
      putRemoval(place.id);
    } catch (failure) {
      if (!current()) return;
      if (!attempted) {
        putRemoval(place.id, rendered);
      } else {
        const declined = failure instanceof ApiError && [400, 401, 403, 409, 422, 429].includes(failure.status);
        putRemoval(place.id, { phase: declined ? "rejected" : "unknown" });
      }
    }
  }

  if (!isAccountSession(owner)) return null;
  const uncertain = new Map([...removals].filter(([, removal]) => removal.phase === "unknown"));
  const rejected = [...removals.values()].some(removal => removal.phase === "rejected");

  return (
    <>
      <SubHeader
        title={appText("Мои адреса", "Адрестарым")}
        subtitle={appText("Дом, работа и любимые места", "Өй, эш һәм яратҡан урындар")}
        onBack={() => navigate(-1)}
      />

      {status === "loading" && <LoadingList count={3} />}
      {status === "error" && (
        <ErrorState onRetry={() => {
          if (currentListState.current === listState) void load();
        }} />
      )}

      {status === "ready" && (
        <>
          {places.length === 0 ? (
            <div className="state" style={{ paddingBottom: 24 }}>
              <div className="state__icon"><IconPin size={34} /></div>
              <h2>{appText("Пока нет адресов", "Әле адрестар юҡ")}</h2>
              <p>
                {appText(
                  "Сохрани дом и работу — заказывать поездку станет на пару касаний быстрее.",
                  "Өй менән эште һаҡла — сәфәр ҡалдырыу бер-ике баҫыуға тиҙерәк булыр."
                )}
              </p>
            </div>
          ) : (
            <div className="list">
              {places.map((p) => (
                <div key={p.id} className="list-row">
                  <span className="list-row__icon">{kindIcon(p.kind)}</span>
                  <div className="list-row__main">
                    <div className="list-row__title">
                      {p.label ||
                        (p.kind === "home"
                          ? appText("Дом", "Өй")
                          : p.kind === "work"
                          ? appText("Работа", "Эш")
                          : appText("Место", "Урын"))}
                    </div>
                    <div className="list-row__sub">{p.address}</div>
                  </div>
                  <button
                    type="button"
                    className="icon-btn"
                    disabled={removals.get(p.id)?.phase === "sending" || removals.get(p.id)?.phase === "unknown"}
                    onClick={() => void remove(p, removals.get(p.id))}
                    aria-label={appText("Удалить", "Юйыу")}
                  >
                    <IconTrash size={20} />
                  </button>
                </div>
              ))}
            </div>
          )}

          {rejected && (
            <p className="auth__error" role="alert">
              {appText("Не получилось удалить адрес. Попробуй ещё раз.", "Адрес юйылманы. Ҡабат ҡара.")}
            </p>
          )}
          {uncertain.size > 0 && (
            <div className="invite-redeem">
              <p className="auth__error" role="alert">
                {appText("Не удалось подтвердить удаление адреса.", "Адрес юйылыуын раҫлап булманы.")}
              </p>
              <button type="button" className="btn-soft" disabled={checking} onClick={() => void load(uncertain)}>
                {checking ? appText("Проверяем…", "Тикшерәбеҙ…") : appText("Проверить список", "Исемлекте тикшереү")}
              </button>
              {checkError && (
                <p className="auth__error" role="status">
                  {appText("Не удалось обновить список адресов.", "Адрестар исемлеген яңыртып булманы.")}
                </p>
              )}
            </div>
          )}

          {/* Форма добавления */}
          <h2 className="section-title">{appText("Добавить адрес", "Адрес өҫтәргә")}</h2>
          <div className="form">
            <div className="seg">
              {kinds.map((k) => (
                <button
                  key={k.key}
                  type="button"
                  className={"seg__item" + (kind === k.key ? " is-active" : "")}
                  onClick={() => setKind(k.key)}
                >
                  <span>{kindIcon(k.key)}</span>
                  {k.label}
                </button>
              ))}
            </div>

            <label className="field">
              <span className="field__label">{appText("Название (необязательно)", "Исем (мотлаҡ түгел)")}</span>
              <input
                className="field__input"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder={appText("Например: У мамы", "Мәҫәлән: Әсәйҙә")}
                autoComplete="off"
              />
            </label>

            <label className="field">
              <span className="field__label">{appText("Адрес", "Адрес")}</span>
              <input
                className="field__input"
                value={address.text}
                onChange={(e) => {
                  if (owns() && currentAddress.current === address) {
                    putAddress({ text: e.target.value, coords: null, lookup: true });
                  }
                }}
                placeholder={appText("Город, улица, дом", "Ҡала, урам, йорт")}
                autoComplete="off"
              />
              {address.coords && (
                <span className="field__hint">
                  <IconCheck size={13} />{" "}
                  {appText("Точка на карте выбрана", "Картала нөктә һайланды")}
                </span>
              )}
            </label>

            {matches && matches.query === address && matches.items.length > 0 && (
              <div className="geo-hits">
                {matches.items.map((h, i) => (
                  <button
                    key={i}
                    type="button"
                    className="geo-hit"
                    onClick={() => {
                      if (!owns() || currentAddress.current !== matches.query || currentMatches.current !== matches) return;
                      putAddress({ text: h.title, coords: { lat: h.lat, lng: h.lon }, lookup: false });
                    }}
                  >
                    <IconPin size={18} />
                    <span>{h.title}</span>
                  </button>
                ))}
              </div>
            )}

            {error && <div className="auth__error">{error}</div>}

            <button
              type="button"
              className="btn-primary submit-btn"
              onClick={add}
              disabled={!address.text.trim() || busy}
            >
              {busy ? (
                appText("Сохраняем…", "Һаҡлайбыҙ…")
              ) : (
                <>
                  <IconCheck size={18} /> {appText("Сохранить адрес", "Адресты һаҡларға")}
                </>
              )}
            </button>
          </div>

          {/* Недавние адреса копятся сами — значит и убирать их человек должен уметь.
              Это его история поездок, а не наша база. */}
          <RecentPlaces />
        </>
      )}
    </>
  );
}
