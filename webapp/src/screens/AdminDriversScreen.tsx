// ================================================================
//  Модерация водителей → /admin/drivers (RequireAdmin).
//  GET /admin/drivers/pending — очередь на проверку (docs_status=pending).
//  Фото прав/авто защищены (GET /secure/docs/{name}, только админ/владелец) —
//  грузим с Bearer-токеном через fetchSecureDoc → blob-URL (<img> не шлёт заголовки).
//  Одобрить/отклонить: POST /admin/drivers/{id}/moderate {approve, review_version}.
//  Вид — зеркало AdminDriversContent (SecondaryScreens.kt): вводная строка,
//  карточка с рамкой, AutoCheckRow, подписи документов, тумблер пола,
//  «Одобрить» + контурная «Отклонить».
// ================================================================
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  fetchPendingDrivers,
  moderateDriver,
  fetchSecureDoc,
  type PendingDriver,
} from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { AdminIntro, ListedEmpty, ListedError, ListedLoading } from "../components/adminUi";
import { SettingSwitchRow } from "../components/cabinetUi";
import { IconProfile } from "../components/Icons";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type State = "loading" | "error" | "ready";

function hasReviewVersion(version: unknown): version is string {
  return typeof version === "string" && /^[a-f0-9]{32}$/.test(version);
}

/**
 * Что распознала автопроверка: номер прав и срок действия. Модератору важен
 * не сам вердикт робота, а то, что робот прочитал, — цифры он сверит с фото
 * глазами за секунду.
 */
function autocheckDetails(dataJson: string): { num: string; expiry: string } {
  try {
    const p = JSON.parse(dataJson || "{}");
    return { num: String(p.license_number ?? ""), expiry: String(p.expiry ?? "") };
  } catch {
    return { num: "", expiry: "" }; // мусор в поле — просто не показываем строку
  }
}

/** AutoCheckRow: вердикт робота 14 Bold на подложке 10 % его цвета + распознанные данные 12. */
function AutoCheckRow({ result, dataJson }: { result: string; dataJson: string }) {
  const { appText } = useLang();
  if (!result) return null;
  const { num, expiry } = autocheckDetails(dataJson);
  const [label, tone] =
    result === "pass"
      ? [appText("🤖 Авто: похоже на действительные права", "🤖 Авто: ысын права кеүек"), "green"]
      : result === "reject"
        ? [appText("🤖 Авто: фото не распознано", "🤖 Авто: фото танылманы"), "red"]
        : result === "error"
          ? [appText("🤖 Авто: проверка недоступна", "🤖 Авто: тикшереп булманы"), "muted"]
          : [appText("🤖 Авто: нужна ручная проверка", "🤖 Авто: ҡул менән тикшерергә"), "muted"];
  const recog = [
    num ? appText("№ прав ", "права № ") + num : "",
    expiry ? appText("срок до ", "ваҡыты ") + expiry : "",
  ]
    .filter(Boolean)
    .join("  ·  ");
  return (
    <div className={`autocheck autocheck--${tone}`}>
      <strong>{label}</strong>
      {recog && <small>{recog}</small>}
    </div>
  );
}

/** Защищённое фото документа: тянем с токеном → objectURL, чистим при размонтировании. */
function SecureImage({ url, alt }: { url: string | null; alt: string }) {
  const { appText } = useLang();
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!url) {
      setFailed(true);
      return;
    }
    let objUrl: string | null = null;
    const ac = new AbortController();
    fetchSecureDoc(url, ac.signal)
      .then((u) => {
        if (ac.signal.aborted) {
          URL.revokeObjectURL(u);
          return;
        }
        objUrl = u;
        setSrc(u);
      })
      .catch((e) => {
        if (ac.signal.aborted || e?.name === "AbortError") return;
        setFailed(true);
      });
    return () => {
      ac.abort();
      if (objUrl) URL.revokeObjectURL(objUrl);
    };
  }, [url]);

  // Android DocImage: без файла — строка «нет файла» 12 muted, без пустой дыры.
  if (failed) {
    return <small className="adoc-none">{appText("нет файла", "файл юҡ")}</small>;
  }
  if (!src) {
    return <div className="adoc skeleton" aria-hidden />;
  }
  return (
    <a href={src} target="_blank" rel="noreferrer" className="adoc">
      <img src={src} alt={alt} loading="lazy" />
    </a>
  );
}

export default function AdminDriversScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminDriversQueue key={generation} generation={generation} />;
}

function AdminDriversQueue({ generation }: { generation: string }) {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [state, setState] = useState<State>("loading");
  const [drivers, setDrivers] = useState<PendingDriver[]>([]);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [rowError, setRowError] = useState<{ id: number; msg: string } | null>(null);
  const [conflict, setConflict] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const isCurrent = useCallback((request: AbortController) =>
    pending.current === request && !request.signal.aborted && generation === getSessionGeneration(), [generation]);

  const load = useCallback(async () => {
    if (pending.current || generation !== getSessionGeneration()) return;
    const request = new AbortController();
    pending.current = request;
    setState("loading");
    try {
      const list = await fetchPendingDrivers(request.signal);
      if (!isCurrent(request)) return;
      setDrivers(list);
      setState("ready");
    } catch {
      if (isCurrent(request)) setState("error");
    } finally {
      if (pending.current === request) pending.current = null;
    }
  }, [generation, isCurrent]);

  useEffect(() => {
    void load();
    return () => {
      pending.current?.abort();
      pending.current = null;
    };
  }, [load]);

  const [genderOk, setGenderOk] = useState<Record<number, { version: string; checked: boolean }>>({});
  const shownGenderOk = (driver: PendingDriver) => {
    const selection = genderOk[driver.user_id];
    if (selection && selection.version === driver.review_version) return selection.checked;
    return driver.gender_verified ?? false;
  };

  async function moderate(driver: PendingDriver, approve: boolean) {
    const { user_id: userId, review_version: version } = driver;
    if (pending.current || generation !== getSessionGeneration() || !hasReviewVersion(version)) return;
    const request = new AbortController();
    pending.current = request;
    setBusyId(userId);
    setRowError(null);
    setConflict(false);
    let refreshQueue = false;
    try {
      // Ничего не заявил — нечего и подтверждать: поле не шлём вовсе.
      const genderVerified = approve && driver.gender_claimed ? shownGenderOk(driver) : undefined;
      await moderateDriver(userId, approve, version, genderVerified, request.signal);
      if (isCurrent(request)) setDrivers((prev) => prev.filter((d) => d.user_id !== userId));
    } catch (e) {
      if (!isCurrent(request)) return;
      if (e instanceof ApiError && e.status === 409) {
        setConflict(true);
        refreshQueue = true;
      } else {
        setRowError({
          id: userId,
          msg:
            e instanceof ApiError && e.message
              ? e.message
              : appText("Не получилось. Попробуй ещё раз.", "Булманы. Ҡабат ҡара."), // DRAFT
        });
      }
    } finally {
      if (isCurrent(request)) setBusyId(null);
      if (pending.current === request) pending.current = null;
    }
    if (refreshQueue) void load();
  }

  return (
    <>
      <SubHeader title={appText("Модерация водителей", "Йөрөтөүселәрҙе модерациялау")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>
          {appText("Проверь права и фото авто. Одобри или отклони.", "Права һәм авто фотоһын тикшер. Раҫла йәки кире ҡаҡ.")}
        </AdminIntro>

        {conflict && (
          <div className="auth__error" role="alert">
            {appText(
              "Заявка изменилась или её уже проверили. Сверь документы в обновлённой очереди.",
              "Заявка үҙгәргән йәки уны тикшергәндәр инде. Яңыртылған сиратта документтарҙы сағыштыр.",
            )}
          </div>
        )}

        {state === "loading" && <ListedLoading />}
        {state === "error" && <ListedError onRetry={() => load()} />}

        {state === "ready" && drivers.length === 0 && (
          <ListedEmpty
            title={appText("Нет заявок на проверку", "Тикшереүгә заявка юҡ")}
            subtitle={appText("Здесь появятся водители, отправившие документы.", "Бында документ ебәргән йөрөтөүселәр күренер")}
          />
        )}

        {state === "ready" &&
          drivers.map((d) => {
            const version = d.review_version;
            const canModerate = hasReviewVersion(version);
            const actionsDisabled = busyId !== null || !canModerate;
            return <article key={`${d.user_id}:${canModerate ? version : ""}`} className="acard">
              <strong className="acard__title">{d.name}</strong>
              <span className="acard__sub">{(d.car || "—") + " · " + d.phone}</span>
              <AutoCheckRow result={d.autocheck_result} dataJson={d.autocheck_data} />

              <span className="acard__label">{appText("Водительское удостоверение", "Йөрөтөүсе таныҡлығы")}</span>
              <SecureImage url={d.license_url} alt={appText("Водительские права", "Водитель праваһы")} />
              <span className="acard__label">{appText("Фото автомобиля", "Автомобиль фотоһы")}</span>
              <SecureImage url={d.car_photo_url} alt={appText("Фото авто", "Авто фотоһы")} />

              {/* Пол подтверждает человек по фото прав. Пока не подтверждён — бейдж
                  «женщина за рулём» скрыт и женские заказы такси не приходят: иначе
                  фильтр, который женщина включает ради безопасности, ничего не значит. */}
              {d.gender_claimed && (
                <div className="acard__switch">
                  <SettingSwitchRow
                    icon={<IconProfile size={24} />}
                    title={
                      d.gender_claimed === "female"
                        ? appText("Это женщина — подтверждаю", "Был ҡатын-ҡыҙ — раҫлайым")
                        : appText("Это мужчина — подтверждаю", "Был ир-ат — раҫлайым")
                    }
                    subtitle={appText(
                      "Сверь с фото прав. Без подтверждения бейдж и женские заказы не работают.",
                      "Права фотоһы менән сағыштыр. Раҫлауһыҙ билдә лә, ҡатын-ҡыҙ заказы ла эшләмәй."
                    )}
                    checked={shownGenderOk(d)}
                    disabled={actionsDisabled}
                    onChange={(next) => {
                      if (canModerate && !pending.current) {
                        setGenderOk((prev) => ({ ...prev, [d.user_id]: { version, checked: next } }));
                      }
                    }}
                  />
                </div>
              )}

              {rowError?.id === d.user_id && <div className="auth__error">{rowError.msg}</div>}
              {!canModerate && (
                <div className="auth__error">
                  {appText(
                    "Версия заявки недоступна. Обнови очередь перед решением.",
                    "Заявка версияһы күренмәй. Ҡарар ҡабул итер алдынан сиратты яңырт.",
                  )}
                </div>
              )}

              <div className="acard__actions">
                <button type="button" className="abtn" onClick={() => moderate(d, true)} disabled={actionsDisabled}>
                  {busyId === d.user_id ? appText("…", "…") : appText("Одобрить", "Раҫлау")}
                </button>
                <button
                  type="button"
                  className="abtn abtn--outline abtn--red"
                  onClick={() => moderate(d, false)}
                  disabled={actionsDisabled}
                >
                  {busyId === d.user_id ? appText("…", "…") : appText("Отклонить", "Кире ҡағыу")}
                </button>
              </div>
              {!canModerate && (
                <button type="button" className="abtn abtn--outline" onClick={() => load()} disabled={busyId !== null}>
                  {appText("Обновить очередь", "Сиратты яңыртыу")}
                </button>
              )}
            </article>;
          })}
      </div>
    </>
  );
}
