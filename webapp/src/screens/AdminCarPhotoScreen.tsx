// ================================================================
//  Фотоконтроль машин → /admin/carphoto (RequireAdmin).
//  Зеркало backend carphoto.py (580-ФЗ).
//
//  Что это. Раз в две недели водитель показывает, на чём он возит
//  людей: четыре стороны кузова, багажник, салон. Автопроверка ловит
//  очевидное (скриншот, старое фото, дубль), а человек смотрит то,
//  чего машина не увидит: чисто ли, цел ли кузов, есть ли «шашечки».
//
//  Снимки уходили на сервер с 30.08 и ложились в очередь, которую
//  НЕ БЫЛО ГДЕ ОТКРЫТЬ. Водитель снимал машину и ждал ответа, а
//  ответить ему было некому — фича упиралась в отсутствие экрана.
//
//  Отказ здесь обязан быть объяснён словами: «не принято» без причины
//  это тупик — человек не знает, что переснимать. Сервер такой отказ
//  и не примет.
// ================================================================
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  decideCarPhoto,
  fetchCarPhotoQueue,
  loadSecureDocPreview,
  type CarPhotoCheckRow,
} from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { RideCardSkeleton } from "../components/States";
import { AdminIntro, AdminTag, ListedEmpty, ListedError } from "../components/adminUi";
import { IconCar, IconCheck, IconWarn } from "../components/Icons";
import { formatRelative } from "../utils/format";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type State = "loading" | "error" | "unavailable" | "ready";

/** Что автопроверка сказала о кадре. Незнакомый код показываем как есть. */
const VERDICTS: Record<string, { ru: string; ba: string }> = {
  ok: { ru: "принято автоматом", ba: "автомат менән ҡабул ителде" },
  too_small: { ru: "слишком мелкое фото", ba: "фото бик ваҡ" },
  screenshot: { ru: "похоже на скриншот", ba: "скриншотҡа оҡшаған" },
  stale: { ru: "снято давно", ba: "күптән төшөрөлгән" },
  duplicate: { ru: "уже присылали", ba: "элек ебәрелгән" },
};

export function AdminSecurePhoto({ url, alt, generation, linkClassName, imageClassName, placeholderClassName }: {
  url: string | null;
  alt: string;
  generation: string;
  linkClassName?: string;
  imageClassName: string;
  placeholderClassName: string;
}) {
  const { appText } = useLang();
  const placeholder = useRef<HTMLSpanElement>(null);
  const [result, setResult] = useState<{ url: string; generation: string; src: string | null }>();
  const current = result && result.url === url && result.generation === generation ? result : undefined;

  useEffect(() => {
    if (!url) return;
    let active = true;
    let stop: (() => void) | undefined;
    const update = (src: string | null) => setResult({ url, generation, src });
    const load = () => {
      if (active && !stop) stop = loadSecureDocPreview(url, generation, update, () => update(null));
    };
    let observer: IntersectionObserver | undefined;
    if (placeholder.current && typeof IntersectionObserver === "function") {
      observer = new IntersectionObserver((entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        observer?.disconnect();
        load();
      });
      observer.observe(placeholder.current);
    } else {
      load();
    }
    return () => {
      active = false;
      observer?.disconnect();
      stop?.();
    };
  }, [url, generation]);

  if (current?.src && generation === getSessionGeneration()) {
    return (
      <a
        className={linkClassName}
        href={current.src}
        target="_blank"
        rel="noreferrer"
        onClick={(event) => { if (generation !== getSessionGeneration()) event.preventDefault(); }}
      >
        <img
          className={imageClassName}
          src={current.src}
          alt={alt}
          loading="lazy"
          onError={() => setResult((shown) => shown === current ? { ...current, src: null } : shown)}
        />
      </a>
    );
  }
  let label = appText("Фото загружается…", "Фото тейәлә…");
  if (!url) label = appText("нет фото", "фото юҡ");
  else if (current?.src === null) label = appText("Не удалось загрузить фото", "Фотоны тейәп булманы");
  return <span ref={placeholder} className={placeholderClassName}>{label}</span>;
}

export default function AdminCarPhotoScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminCarPhotoQueue key={generation} generation={generation} />;
}

function AdminCarPhotoQueue({ generation }: { generation: string }) {
  const { appText, lang } = useLang();
  const ru = lang !== "ba";
  const navigate = useNavigate();

  const [state, setState] = useState<State>("loading");
  const [rows, setRows] = useState<CarPhotoCheckRow[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [reason, setReason] = useState<Record<number, string>>({});
  const [note, setNote] = useState("");

  const reads = useRef<AbortController | null>(null);
  const action = useRef<AbortController | null>(null);
  const [unconfirmed, setUnconfirmed] = useState<ReadonlySet<number>>(() => new Set());
  const isCurrent = useCallback((request: AbortController) =>
    !request.signal.aborted && generation === getSessionGeneration(), [generation]);

  const load = useCallback(async () => {
    if (generation !== getSessionGeneration()) return;
    reads.current?.abort();
    const request = new AbortController();
    reads.current = request;
    setState("loading");
    try {
      const current = await fetchCarPhotoQueue(request.signal);
      if (!isCurrent(request)) return;
      setRows(current);
      setUnconfirmed(new Set());
      setState("ready");
    } catch (error) {
      if (!isCurrent(request)) return;
      setState(error instanceof ApiError && error.status === 404 ? "unavailable" : "error");
    }
  }, [generation, isCurrent]);

  useEffect(() => {
    void load();
    return () => {
      reads.current?.abort();
      action.current?.abort();
    };
  }, [load]);

  async function decide(row: CarPhotoCheckRow, ok: boolean) {
    if (action.current || unconfirmed.has(row.id) || generation !== getSessionGeneration()) return;
    const why = (reason[row.id] ?? "").trim();
    if (!ok && !why) {
      setNote(appText("Напиши, что переснять", "Нимәне яңынан төшөрөргә — яҙ"));
      return;
    }
    const request = new AbortController();
    action.current = request;
    setBusyId(row.id);
    setNote("");
    try {
      const saved = await decideCarPhoto(row.id, ok, why);
      if (saved?.ok !== true || saved.status !== (ok ? "passed" : "failed")) {
        throw new Error("Unconfirmed photo check");
      }
      if (isCurrent(request)) setRows((prev) => prev.filter((item) => item.id !== row.id));
    } catch (error) {
      if (!isCurrent(request)) return;
      const queue = await fetchCarPhotoQueue(request.signal).catch(() => null);
      if (!isCurrent(request)) return;
      if (queue) {
        setRows(queue);
        setUnconfirmed(new Set());
      } else {
        setUnconfirmed((previous) => new Set(previous).add(row.id));
      }
      if (queue && !queue.some((item) => item.id === row.id)) {
        setNote(appText("Фотоконтроля уже нет в очереди.", "Фотоконтроль сиратта юҡ инде."));
      } else {
        const status = error instanceof ApiError ? error.status : 0;
        const rejected = status >= 400 && status < 500 && status !== 408 && status !== 429;
        setNote(rejected && error instanceof ApiError && error.message ? error.message : appText(
          "Не удалось подтвердить решение. Проверь очередь перед повтором.",
          "Ҡарарҙы раҫлап булманы. Ҡабатлау алдынан сиратты тикшер.",
        ));
      }
    } finally {
      if (action.current === request) action.current = null;
      if (isCurrent(request)) setBusyId(null);
    }
  }

  return (
    <>
      <SubHeader title={appText("Фотоконтроль машин", "Машина фотоконтроле")} onBack={() => navigate(-1)} />
      <div className="alist">
      <AdminIntro>
        {appText(
          "Снимки машин по 580-ФЗ: раз в две недели и по жалобе. Прими или попроси переснять — с причиной.",
          "580-ФЗ буйынса машина рәсемдәре: ике аҙнаға бер һәм зар буйынса. Ҡабул ит йәки сәбәп менән яңынан төшөрөргә һора."
        )}
      </AdminIntro>

      {state === "loading" && (
        <>
          <RideCardSkeleton />
          <RideCardSkeleton />
        </>
      )}
      {state === "error" && <ListedError onRetry={() => load()} />}
      {state === "unavailable" && <ListedError
        message={appText("Очередь сейчас недоступна. Попробуй ещё раз.", "Сиратты әлегә асып булмай. Ҡабатлап ҡара.")}
        onRetry={() => load()} />}

      {state === "ready" && rows.length === 0 && (
        <ListedEmpty
          icon={<IconCheck size={34} />}
          title={appText("Очередь пуста", "Сират буш")}
          subtitle={appText(
            "Все фотоконтроли разобраны. Новые появятся здесь, как только водители пришлют снимки.",
            "Бөтә фотоконтролдәр ҡаралған. Йөрөтөүселәр рәсем ебәреү менән яңылары бында күренер."
          )}
        />
      )}

      {state === "ready" &&
        rows.map((row) => (
          <article key={row.id} className="acard">
            <div className="acard__row">
              <strong className="acard__title acard__iconline acard__iconline--green acard__grow">
                <IconCar size={18} />
                {row.mode === "courier" ? appText("Курьер", "Курьер") : appText("Таксист", "Таксист")} #{row.user_id}
              </strong>
              {row.kind !== "periodic" && <AdminTag tone="warn">{appText("по жалобе", "зар буйынса")}</AdminTag>}
            </div>

            <p className="acard__sub">
              {row.submitted_at
                ? appText(
                    `Прислано ${formatRelative(row.submitted_at, true)}`,
                    `Ебәрелде: ${formatRelative(row.submitted_at, false)}`
                  )
                : appText("Ждём снимки", "Рәсемдәрҙе көтәбеҙ")}
              {row.seq > 0 &&
                appText(` · контроль №${row.seq}`, ` · ${row.seq}-се контроль`)}
            </p>

            {/* Что именно смотреть глазами. Зимой чистоту кузова не спрашиваем —
                это было бы требование к погоде, а не к человеку. */}
            <ul className="price-factors">
              {row.check_clean_body && (
                <li className="price-factors__row">
                  <span className="price-factors__dot" aria-hidden />
                  <span className="price-factors__text">
                    <span className="price-factors__title">
                      {appText("Кузов целый и чистый", "Кузов бөтөн һәм таҙа")}
                    </span>
                  </span>
                </li>
              )}
              {row.check_signs && (
                <li className="price-factors__row">
                  <span className="price-factors__dot" aria-hidden />
                  <span className="price-factors__text">
                    <span className="price-factors__title">
                      {appText("Опознавательные знаки: фонарь и «шашечки»", "Танытыу билдәләре: фонарь һәм «шашка»")}
                    </span>
                  </span>
                </li>
              )}
              {row.clean_rules.map((r, i) => (
                <li key={i} className="price-factors__row">
                  <span className="price-factors__dot" aria-hidden />
                  <span className="price-factors__text">
                    <span className="price-factors__title">{ru ? r.ru : r.ba}</span>
                  </span>
                </li>
              ))}
            </ul>

            {/* Сами снимки. Открываются в новой вкладке: смотреть надо крупно. */}
            <div className="photo-grid">
              {row.photos.map((p) => (
                <div key={p.code} className="photo-grid__cell">
                  <AdminSecurePhoto
                    key={p.url}
                    url={p.url}
                    alt={appText(p.ru, p.ba)}
                    generation={generation}
                    imageClassName="photo-grid__img"
                    placeholderClassName="photo-grid__empty"
                  />
                  <div className="photo-grid__cap">{appText(p.ru, p.ba)}</div>
                  {p.verdict && p.verdict !== "ok" && (
                    <div className="photo-grid__verdict">
                      <IconWarn size={12} />{" "}
                      {VERDICTS[p.verdict]
                        ? appText(VERDICTS[p.verdict].ru, VERDICTS[p.verdict].ba)
                        : p.verdict}
                    </div>
                  )}
                </div>
              ))}
            </div>

            {/* Причина отказа. Обязательна: человеку нужно знать, что переснимать. */}
            <label className="field">
              <span className="field__label">
                {appText("Что переснять (если не принято)", "Нимәне яңынан төшөрөргә (ҡабул ителмәһә)")}
              </span>
              <input
                className="field__input"
                value={reason[row.id] ?? ""}
                onChange={(e) =>
                  setReason((prev) => ({ ...prev, [row.id]: e.target.value.slice(0, 200) }))
                }
                placeholder={appText("«Номер не читается на фото сзади»", "«Арттағы фотола номер уҡылмай»")}
              />
            </label>

            <div className="acard__actions">
              <button type="button" className="abtn abtn--48" disabled={busyId !== null || unconfirmed.has(row.id)} onClick={() => void decide(row, true)}>
                {appText("Принять", "Ҡабул итеү")}
              </button>
              <button type="button" className="abtn abtn--48 abtn--outline abtn--red" disabled={busyId !== null || unconfirmed.has(row.id)} onClick={() => void decide(row, false)}>
                {appText("Переснять", "Яңынан төшөрөргә")}
              </button>
            </div>
          </article>
        ))}

      {note && <p className="dl-hint" role="status">{note}</p>}
      {state === "ready" && unconfirmed.size > 0 && (
        <button type="button" className="btn-soft" onClick={() => void load()} disabled={busyId !== null}>
          {appText("Проверить очередь", "Сиратты тикшерергә")}
        </button>
      )}
      </div>
    </>
  );
}
