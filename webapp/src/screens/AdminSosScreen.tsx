// ================================================================
//  Лента SOS → /admin/sos (RequireAdmin).
//  GET /admin/sos?status=open|handled + POST /admin/sos/{id}/handle.
//  Зеркало Android AdminSosScreen.kt: чипы «Открытые / Разобранные», красная
//  шапка «Ждут помощи: N» с дышащей иконкой, карточка с цветной полосой категории,
//  имя 19, маршрут, большая кнопка «Позвонить», слова человека в рамке, след
//  разбора мятным, «Отметить, что принял» → заметка и «Принял».
//
//  Раньше этой ленты НЕ СУЩЕСТВОВАЛО: сигнал уходил одним сообщением
//  в Telegram, статус не менялся никем и никогда, и если сообщение
//  не прочитали (ночь, шумный чат) — следа о происшествии не
//  оставалось нигде. Телефон здесь виден намеренно: админ должен
//  позвонить человеку.
// ================================================================
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { fetchSosEvents, handleSos, type AdminSosEvent } from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton, ErrorState, EmptyStateCard } from "../components/States";
import { NearbyChip } from "../components/adminUi";
import { IconCar, IconCheck, IconClock, IconHospital, IconInfo, IconPhone, IconUsers, IconWarn } from "../components/Icons";
import { formatWhen } from "../utils/format";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type State = "loading" | "error" | "unavailable" | "ready";
type Filter = "open" | "handled" | "all";

function isSosSnapshot(value: unknown): value is AdminSosEvent[] {
  return Array.isArray(value) && value.every((event) =>
    Number.isInteger(event?.id) && (event.status === "open" || event.status === "handled"));
}

/** Иконка и подпись категории сигнала (значения сервера: medical | breakdown | other). */
function categoryBadge(c: string, appText: (r: string, b: string) => string): { icon: JSX.Element; label: string } {
  if (c === "medical") return { icon: <IconHospital size={20} />, label: appText("Плохо человеку", "Кешегә насар") };
  if (c === "breakdown") return { icon: <IconCar size={20} />, label: appText("Машина сломалась", "Машина ватылған") };
  return { icon: <IconInfo size={20} />, label: appText("Другое", "Башҡа") };
}

export default function AdminSosScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminSosQueue key={generation} generation={generation} />;
}

function AdminSosQueue({ generation }: { generation: string }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();

  const [filter, setFilter] = useState<Filter>("open");
  const [loadedFilter, setLoadedFilter] = useState<Filter | null>(null);
  const [state, setState] = useState<State>("loading");
  const [rows, setRows] = useState<AdminSosEvent[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [noteFor, setNoteFor] = useState<number | null>(null);
  const [note, setNote] = useState("");
  const [unconfirmed, setUnconfirmed] = useState<ReadonlySet<number>>(() => new Set());
  const [verifiedOpen, setVerifiedOpen] = useState<number | null>(null);
  const [unsavedNotes, setUnsavedNotes] = useState<{ id: number; text: string; handled: boolean }[]>([]);

  const reads = useRef<AbortController | null>(null);
  const action = useRef<AbortController | null>(null);
  const reloadAfterAction = useRef(false);
  const latestFilter = useRef(filter);
  latestFilter.current = filter;
  const isCurrent = useCallback((request: AbortController) =>
    !request.signal.aborted && generation === getSessionGeneration(), [generation]);

  const load = useCallback(async (f: Filter) => {
    if (generation !== getSessionGeneration()) return;
    if (action.current) {
      reloadAfterAction.current = true;
      setState("loading");
      return;
    }
    reads.current?.abort();
    const request = new AbortController();
    reads.current = request;
    setState("loading");
    try {
      const list = await fetchSosEvents(f, request.signal);
      if (!isCurrent(request)) return;
      if (!isSosSnapshot(list)) {
        setState("error");
        return;
      }
      setRows(list);
      setLoadedFilter(f);
      setVerifiedOpen((id) => list.some((event) => event.id === id && event.status === "open") ? id : null);
      setUnsavedNotes((previous) => previous.flatMap((draft) => {
        const row = list.find((event) => event.id === draft.id && event.status === "handled");
        if (!row) return [draft];
        return row.handled_note === draft.text ? [] : [{ ...draft, handled: true }];
      }));
      setUnconfirmed((previous) => {
        const current = new Set(previous);
        for (const event of list) {
          if (event?.status === "open" || event?.status === "handled") current.delete(event.id);
        }
        return current;
      });
      setState("ready");
    } catch (error) {
      if (!isCurrent(request)) return;
      setState(error instanceof ApiError && error.status === 404 ? "unavailable" : "error");
    } finally {
      if (reads.current === request) reads.current = null;
    }
  }, [generation, isCurrent]);

  useEffect(() => {
    void load(filter);
    return () => reads.current?.abort();
  }, [load, filter]);

  useEffect(() => () => action.current?.abort(), []);

  async function take(id: number) {
    if (action.current || unconfirmed.has(id) || generation !== getSessionGeneration()) return;
    const request = new AbortController();
    action.current = request;
    if (reads.current && !reads.current.signal.aborted) {
      reads.current.abort();
      reloadAfterAction.current = true;
    }
    setBusyId(id);
    setVerifiedOpen(null);
    const submittedNote = note.trim();
    try {
      const saved = await handleSos(id, submittedNote).catch(() => null);
      if (!isCurrent(request)) return;
      const complete = saved?.ok === true && saved.status === "handled";
      const already = complete && saved.already === true;
      const written = complete && typeof saved.handled_at === "string" && saved.handled_at.length > 0 &&
        Array.isArray(saved.closed_with);
      let noteConfirmed = written && !already;
      if (!already && !written) {
        const current = await fetchSosEvents("all", request.signal).catch(() => null);
        if (!isCurrent(request)) return;
        const verified = isSosSnapshot(current) ? current.find((event) => event.id === id) : undefined;
        if (verified?.status === "open") {
          setVerifiedOpen(id);
          return;
        }
        if (verified?.status !== "handled") {
          if (submittedNote) {
            setUnsavedNotes((previous) => [
              ...previous.filter((entry) => entry.id !== id),
              { id, text: submittedNote, handled: false },
            ]);
          }
          setUnconfirmed((previous) => new Set(previous).add(id));
          return;
        }
        noteConfirmed = verified.handled_note === submittedNote;
      }
      setUnsavedNotes((previous) => {
        const other = previous.filter((entry) => entry.id !== id);
        return !noteConfirmed && submittedNote ? [...other, { id, text: submittedNote, handled: true }] : other;
      });
      setNoteFor(null);
      setNote("");
      reloadAfterAction.current = true;
    } finally {
      if (action.current === request) action.current = null;
      if (isCurrent(request)) {
        setBusyId(null);
        if (reloadAfterAction.current) {
          reloadAfterAction.current = false;
          void load(latestFilter.current);
        }
      }
    }
  }

  const confirmedOpen = rows.filter((event) => event?.status === "open" && !unconfirmed.has(event.id)).length;
  const visibleState = state === "ready" && loadedFilter !== filter ? "loading" : state;
  const banner = visibleState !== "ready" ? "" : filter === "open" && confirmedOpen > 0 ? "alarm" : filter !== "open" ? "history" : "";

  return (
    <>
      <SubHeader title={appText("Сигналы SOS", "SOS сигналдары")} onBack={() => navigate(-1)} />
      <div className="alist">
        {unsavedNotes.filter((draft) => draft.handled || noteFor !== draft.id ||
          visibleState !== "ready" || !rows.some((event) => event.id === draft.id && event.status === "open")
        ).map((unsavedNote) => (
          <div key={unsavedNote.id} role="status">
            <p className="inc-hint">{unsavedNote.handled ? appText(
              `Сигнал №${unsavedNote.id} разобран. Твоя заметка не подтверждена.`,
              `№${unsavedNote.id} сигнал ҡаралған. Яҙмаң раҫланманы.`,
            ) : appText(
              `Статус сигнала №${unsavedNote.id} не подтверждён. Твоя заметка осталась здесь.`,
              `№${unsavedNote.id} сигналдың хәле раҫланманы. Яҙмаң бында ҡалды.`,
            )}</p>
            <p className="asos-note">{unsavedNote.text}</p>
            <button type="button" className="btn-soft" onClick={() => setUnsavedNotes((previous) => previous.filter((entry) => entry.id !== unsavedNote.id))}>
              {appText("Закрыть заметку", "Яҙманы ябыу")}
            </button>
          </div>
        ))}
        {/* В приложении два чипа; «Все» — только в вебе, тем же чипом. */}
        <div className="afilter-row" role="group" aria-label={appText("Состояние сигнала", "Сигнал хәле")}>
          <NearbyChip icon={<IconWarn size={15} />} label={appText("Открытые", "Асыҡ")} active={filter === "open"} onClick={() => setFilter("open")} />
          <NearbyChip icon={<IconClock size={15} />} label={appText("Разобранные", "Ҡаралған")} active={filter === "handled"} onClick={() => setFilter("handled")} />
          <NearbyChip icon={<IconUsers size={15} />} label={appText("Все", "Барыһы")} active={filter === "all"} onClick={() => setFilter("all")} />
        </div>

        {banner === "alarm" && (
          /* Красная шапка: сколько сигналов ждут ответа. Иконка «дышит» — это тревога, а не декор. */
          <div className="asos-alarm" role="status">
            <span className="asos-alarm__icon" aria-label={appText("Открытые сигналы SOS", "Асыҡ SOS сигналдары")}><IconWarn size={24} /></span>
            <span className="asos-alarm__text">
              <strong>{appText(`Ждут помощи: ${confirmedOpen}`, `Ярҙам көтә: ${confirmedOpen}`)}</strong>
              <span>{appText("Сначала позвони — разбираться будешь потом.", "Башта шылтырат — аҙаҡ асыҡларһың.")}</span>
            </span>
          </div>
        )}
        {banner === "history" && (
          <p className="inc-hint">
            <IconClock size={16} /> {appText("Видно, кто принял сигнал и что сделал.", "Сигналды кем ҡабул иткәнен һәм нимә эшләгәнен күреп була.")}
          </p>
        )}

        {visibleState === "loading" && (
          <>
            <RideCardSkeleton />
            <RideCardSkeleton />
            <RideCardSkeleton />
          </>
        )}
        {visibleState === "error" && <ErrorState onRetry={() => load(filter)} />}
        {visibleState === "unavailable" && <ErrorState
          title={appText("Очередь SOS сейчас недоступна", "SOS сираты әлегә асылмай")}
          hint={appText("Попробуй загрузить список ещё раз.", "Исемлекте яңынан йөкләп ҡара.")}
          onRetry={() => load(filter)} />}
        {visibleState === "ready" && rows.length === 0 && (
          <EmptyStateCard
            icon={<IconCheck size={36} />}
            title={filter === "open" ? appText("Открытых сигналов нет", "Асыҡ сигнал юҡ") : appText("Разобранных пока нет", "Ҡаралғандары әлегә юҡ")}
            text={
              filter === "open"
                ? appText("Тишина — это хорошая новость. Все дома.", "Тынлыҡ — ул яҡшы хәбәр. Бөтәһе лә өйҙә.")
                : appText("Здесь будут сигналы, которые ты уже принял.", "Бында һин ҡабул иткән сигналдар буласаҡ.")
            }
          />
        )}

        {visibleState === "ready" &&
          rows.map((e, idx) => {
            const open = e.status === "open";
            const needsCheck = unconfirmed.has(e.id);
            const cat = categoryBadge(e.category, appText);
            const hasPhone = !!e.user_phone && e.user_phone !== "—";
            const stamp = e.handled_at ? formatWhen(e.handled_at, ru) : "";
            return (
              <article key={e.id} className="inc-card" style={{ animationDelay: `calc(var(--cascade-in) * ${Math.min(idx, 6)})` }}>
                {/* Полоса состояния во всю ширину: цвет карточки читается раньше, чем текст. */}
                <div className={"inc-card__strip " + (open ? "is-danger" : "is-ok")}>
                  {cat.icon}
                  <strong>{cat.label}</strong>
                  <small>{needsCheck
                    ? appText("Статус уточняется", "Хәле асыҡлана")
                    : open ? appText("Открыт", "Асыҡ") : appText("Разобран", "Ҡаралған")}</small>
                </div>
                <div className="inc-card__body">
                  {/* Кто и когда. Имя — самое крупное на карточке: за сигналом стоит человек. */}
                  <div className="asos-who">
                    <strong>{e.user_name || appText("Без имени", "Исемһеҙ")}</strong>
                    <span>{formatWhen(e.created_at, ru)}</span>
                  </div>
                  {e.route && (
                    <span className="asos-route">
                      <IconCar size={16} /> {e.route}
                    </span>
                  )}

                  {/* Главное действие стоит ВЫШЕ текста сигнала намеренно: человеку в беде нужен голос. */}
                  {hasPhone ? (
                    <a className={open ? "btn-danger asos-call asos-call--open" : "btn-soft asos-call"} href={`tel:${e.user_phone}`}>
                      <IconPhone size={20} /> {appText("Позвонить", "Шылтыратыу")} {e.user_phone}
                    </a>
                  ) : (
                    <span className="acard__sub">
                      {appText("Телефон не передан — свяжись через чат поездки.", "Телефон бирелмәгән — сәфәр чаты аша бәйләнеш ҡор.")}
                    </span>
                  )}

                  {/* Слова человека: без красной заливки, но с красной волосяной рамкой у открытого. */}
                  {e.note && <p className={"asos-note" + (open ? " is-open" : "")}>{e.note}</p>}

                  {/* След разбора: важен сам факт «принято» и когда, даже без заметки. */}
                  {!open && (e.handled_note || stamp) && (
                    <div className="inc-resolution">
                      <small>
                        {(e.handled_note ? appText("Что сделали", "Нимә эшләнде") : appText("Принято", "Ҡабул ителгән")) + (stamp ? ` · ${stamp}` : "")}
                      </small>
                      {e.handled_note && <p>{e.handled_note}</p>}
                    </div>
                  )}

                  {verifiedOpen === e.id && noteFor === e.id && <p className="inc-hint" role="status">{appText(
                    "Сигнал ещё открыт. Проверь заметку и повтори.",
                    "Сигнал әле асыҡ. Яҙманы тикшереп ҡабатла.",
                  )}</p>}
                  {needsCheck && (
                    <div>
                      <p className="inc-hint" role="status">{appText(
                        "Не удалось подтвердить, что сигнал разобран.",
                        "Сигналдың ҡаралыуын раҫлап булманы.",
                      )}</p>
                      <button type="button" className="btn-soft" onClick={() => void load(filter)}>
                        {appText("Проверить статус", "Хәлен тикшерергә")}
                      </button>
                    </div>
                  )}

                  {open &&
                    (noteFor === e.id ? (
                      <div className="asos-handle">
                        <label className="field">
                          <span className="field__label">{appText("Что сделали (для истории)", "Нимә эшләнде (тарих өсөн)")}</span>
                          <textarea className="field__input field__area" rows={2} maxLength={500} value={note} disabled={busyId !== null} onChange={(e2) => setNote(e2.target.value)} />
                        </label>
                        <div className="acard__actions">
                          <button
                            type="button"
                            className="btn-soft"
                            onClick={() => {
                              setNoteFor(null);
                              setNote("");
                            }}
                            disabled={busyId === e.id}
                          >
                            {appText("Отмена", "Кире алыу")}
                          </button>
                          <button type="button" className="btn-primary" onClick={() => take(e.id)} disabled={busyId !== null || needsCheck}>
                            {busyId === e.id ? appText("Отмечаем…", "Билдәләйбеҙ…") : <><IconCheck size={18} /> {appText("Принял", "Ҡабул иттем")}</>}
                          </button>
                        </div>
                      </div>
                    ) : (
                      <button
                        type="button"
                        className="asos-take"
                        disabled={busyId !== null || needsCheck}
                        onClick={() => {
                          setNoteFor(e.id);
                          setNote("");
                          setVerifiedOpen(null);
                        }}
                      >
                        <IconCheck size={20} /> {appText("Отметить, что принял", "Ҡабул иттем тип билдәләү")}
                      </button>
                    ))}
                </div>
              </article>
            );
          })}
      </div>
    </>
  );
}
