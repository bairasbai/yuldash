// ================================================================
//  «Стать таксистом Юлдаша» (580-ФЗ). RequireAuth → /taxi-onboarding
//  (зеркало backend routers/taxi.py: GET /taxi/application,
//  POST /taxi/apply, GET /instant/availability для гейта города).
//
//  Правила + заявка (ИНН, разрешение, ОСАГО, селфи, класс авто) +
//  статус проверки (pending/approved/rejected + причина).
//  Гейт «Такси скоро в твоём городе», если taxi выключено.
//
//  Фото грузим через POST /upload/photo (uploadDoc) → защищённый url.
// ================================================================
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { canJoinTaxiLine, confirmSaved, needsNewTaxiPolicy } from "../utils/taxiAdmission";
import { fetchDriverStatus, uploadDoc } from "../api/driver";
import {
  fetchTaxiApplication,
  applyTaxi,
  fetchTaxiAvailability,
  type TaxiApplication,
  type TaxiApplyInput,
} from "../api/instant";
import { SubHeader } from "./ConsentsScreen";
import { LoadingList } from "../components/States";
import { IconCheck, IconCamera, IconShield, IconWarn, IconCar, IconClock, IconIdCard } from "../components/Icons";
import { useDraftSync, clearDraft, TAXI_APPLICATION_DRAFT } from "../utils/formDraft";
import { track } from "../analytics";

type DocumentKind = "permit" | "osago" | "selfie" | "criminal";
type Boot = "loading" | "error" | "gate" | "ready";

/** Ключ черновика анкеты таксиста. */

/** Слот загрузки документа (переиспользуем паттерн проверки водителя). */
function DocSlot({
  title,
  hint,
  url,
  uploading,
  disabled,
  onPick,
}: {
  title: string;
  hint: string;
  url: string;
  uploading: boolean;
  disabled: boolean;
  onPick: (f: File) => void;
}) {
  const { appText } = useLang();
  const ref = useRef<HTMLInputElement>(null);
  return (
    <button
      type="button"
      className={"photo-slot" + (url ? " is-done" : "")}
      onClick={() => ref.current?.click()}
      disabled={disabled || uploading}
    >
      <input
        ref={ref}
        type="file"
        accept="image/*"
        hidden
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) onPick(f);
          e.target.value = "";
        }}
      />
      <span className="photo-slot__icon">
        {url ? <IconCheck size={24} /> : <IconCamera size={24} />}
      </span>
      <span className="photo-slot__text">
        <b>{title}</b>
        <span>
          {uploading
            ? appText("Загружаем…", "Йөкләйбеҙ…")
            : url
              ? appText("Фото загружено", "Фото йөкләнде")
              : hint}
        </span>
      </span>
    </button>
  );
}

export default function TaxiOnboardingScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();

  const [boot, setBoot] = useState<Boot>("loading");
  const [gateMsg, setGateMsg] = useState<{ ru: string; ba: string } | null>(null);
  const [app, setApp] = useState<TaxiApplication | null>(null);
  const [editing, setEditing] = useState(false);
  const [retry, setRetry] = useState(0);
  const [profileCar, setProfileCar] = useState<{ color: string; seats: number } | null>(null);
  const generation = useRef(getSessionGeneration()).current;
  const mounted = useRef(false);
  const writing = useRef(false);
  const completedDraft = useRef(false);
  const isCurrent = () => mounted.current && getSessionGeneration() === generation;

  // Форма.
  const [inn, setInn] = useState("");
  const [permit, setPermit] = useState("");
  const [birth, setBirth] = useState("");
  const [licenseYear, setLicenseYear] = useState("");
  const [carClass, setCarClass] = useState<"economy" | "comfort">("economy");
  const [carYear, setCarYear] = useState("");
  const [seats, setSeats] = useState("");
  const [carColor, setCarColor] = useState("");
  // Нет ответа — сохранить имеющиеся сведения. Явное «нет» меняет сохранённое «да».
  const [carAc, setCarAc] = useState<boolean>();
  const [carSedan, setCarSedan] = useState<boolean>();
  const [carLeather, setCarLeather] = useState<boolean>();
  const [carLightSalon, setCarLightSalon] = useState<boolean>();
  const [permitUrl, setPermitUrl] = useState("");
  const [osagoUrl, setOsagoUrl] = useState("");
  const [selfieUrl, setSelfieUrl] = useState("");
  const [uploading, setUploading] = useState<DocumentKind | "">("");
  const [osagoUntil, setOsagoUntil] = useState("");
  const [permitUntil, setPermitUntil] = useState("");
  const [inspectionUntil, setInspectionUntil] = useState("");
  const [osgopUntil, setOsgopUntil] = useState("");
  const [draftReview, setDraftReview] = useState("");
  const [unresolvedUploads, setUnresolvedUploads] = useState<DocumentKind[]>([]);
  const [draftUploads, setDraftUploads] = useState<DocumentKind[]>([]);
  // Справка о несудимости — необязательна, но её видит модератор, и с ней
  // заявку одобряют увереннее: соседи доверяют человеку, а не бумаге.
  const [criminalUrl, setCriminalUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Личные поля и загруженные документы относятся только к открытой форме.
  // После перезагрузки экран заново получает действующую заявку с сервера.
  const carDraft = { carClass, carYear, seats, carColor, carAc, carSedan, carLeather, carLightSalon,
    carFeaturesExplicit: true, unresolvedUploads: draftUploads };
  useDraftSync(TAXI_APPLICATION_DRAFT, carDraft, (draft) => {
    const restored = {
      ...carDraft,
      carClass: draft.carClass || carClass,
      carYear: draft.carYear ? String(draft.carYear) : carYear,
      seats: draft.seats ? String(draft.seats) : seats,
      carColor: draft.carColor ? String(draft.carColor) : carColor,
      // Старые черновики записывали false и для нетронутых полей.
      carAc: draft.carFeaturesExplicit ? draft.carAc : draft.carAc || undefined,
      carSedan: draft.carFeaturesExplicit ? draft.carSedan : draft.carSedan || undefined,
      carLeather: draft.carFeaturesExplicit ? draft.carLeather : draft.carLeather || undefined,
      carLightSalon: draft.carFeaturesExplicit ? draft.carLightSalon : draft.carLightSalon || undefined,
      unresolvedUploads: draft.unresolvedUploads ?? draftUploads,
    };
    setCarClass(restored.carClass);
    setCarYear(restored.carYear);
    setSeats(restored.seats);
    setCarColor(restored.carColor);
    setCarAc(restored.carAc);
    setCarSedan(restored.carSedan);
    setCarLeather(restored.carLeather);
    setCarLightSalon(restored.carLightSalon);
    setDraftUploads(restored.unresolvedUploads);
    setUnresolvedUploads(restored.unresolvedUploads);
    return restored;
  });

  useEffect(() => {
    mounted.current = true;
    const controller = new AbortController();
    const { signal } = controller;
    const current = () => !signal.aborted && getSessionGeneration() === generation;
    setBoot("loading");

    async function load() {
      try {
        const application = await fetchTaxiApplication(signal, generation).catch(error => {
          if (!(error instanceof ApiError && error.status === 404)) throw error;
          return null;
        });
        if (!current()) return;
        if (!application) {
          const availability = await fetchTaxiAvailability(undefined, undefined, signal).catch(error => {
            if (!(error instanceof ApiError && error.status === 404)) throw error;
            return null;
          });
          if (!current()) return;
          if (availability && !availability.enabled) {
            setGateMsg(availability.message);
            setBoot("gate");
            return;
          }
        }
        if (!application || application.status === "rejected") {
          const profile = await fetchDriverStatus(signal, generation);
          if (!current()) return;
          const profileHasCar = Boolean(profile.car_make || profile.car_model ||
            profile.car_color || profile.car_plate || profile.car_photo_url);
          setProfileCar(profileHasCar ? { color: profile.car_color || "", seats: profile.seats || 0 } : null);
        }
        setApp(application);
        setBoot("ready");
      } catch {
        if (current()) setBoot("error");
      }
    }
    void load();
    return () => {
      mounted.current = false;
      controller.abort();
    };
  }, [generation, retry]);

  async function pick(kind: DocumentKind, file: File) {
    if (writing.current || !isCurrent()) return;
    writing.current = true;
    const setUrl = { permit: setPermitUrl, osago: setOsagoUrl, selfie: setSelfieUrl, criminal: setCriminalUrl }[kind];
    if (kind !== "criminal" || criminalUrl) {
      setUnresolvedUploads(previous => previous.includes(kind) ? previous : [...previous, kind]);
      setDraftUploads(previous => previous.includes(kind) ? previous : [...previous, kind]);
    }
    setUrl("");
    setUploading(kind);
    setError(null);
    try {
      const { url } = await uploadDoc(file, undefined, generation);
      if (!isCurrent()) return;
      setUrl(url);
      setUnresolvedUploads(previous => previous.filter(document => document !== kind));
    } catch (e) {
      if (isCurrent()) {
        setError(e instanceof ApiError && e.message ? e.message :
          appText("Не удалось загрузить фото, попробуй ещё раз", "Фотоны йөкләп булманы. Ҡабат ҡара."));
      }
    } finally {
      writing.current = false;
      if (isCurrent()) setUploading("");
    }
  }

  const needsNewPolicy = needsNewTaxiPolicy(app, osagoUntil);
  const missingPolicyPhoto = needsNewPolicy && (!osagoUrl || osagoUrl === app?.osago_url);
  const canSubmit = boot === "ready" && !uploading && !unresolvedUploads.length && !busy &&
    !missingPolicyPhoto && permitUrl && osagoUrl && selfieUrl && osagoUntil && permitUntil && inspectionUntil &&
    (!app?.osgop_until || osgopUntil) && inn.trim().length >= 10 && permit.trim() && birth && licenseYear.trim();

  async function submit() {
    if (!canSubmit || writing.current || !isCurrent()) return;
    writing.current = true;
    setBusy(true);
    setError(null);
    const body: TaxiApplyInput = {
      inn: inn.trim(),
      permit_number: permit.trim(),
      birth_date: birth,
      license_since_year: Number(licenseYear),
      license_since_date: Number(licenseYear) === app?.license_since_year ? app.license_since_date : undefined,
      permit_photo_url: permitUrl,
      osago_url: osagoUrl,
      selfie_url: selfieUrl,
      criminal_record_url: criminalUrl || undefined,
      osago_until: osagoUntil,
      permit_until: permitUntil,
      inspection_until: inspectionUntil,
      osgop_until: osgopUntil || undefined,
      car_class: carClass,
      car_year: carYear.trim() ? Number(carYear) : undefined,
      seats: !profileCar && seats.trim() ? Number(seats) : undefined,
      car_color: profileCar ? undefined : carColor.trim() || undefined,
      car_ac: carAc,
      car_sedan: carSedan,
      car_leather: carLeather,
      car_light_salon: carLightSalon,
    };
    try {
      const saved = await confirmSaved(
        () => applyTaxi(body, generation),
        () => fetchTaxiApplication(undefined, generation),
        value => typeof value.osago_photo_required === "boolean" && (!app || (
          app.id === value.id && (app.created_at !== value.created_at || value.status !== app.status)
        )) && value.inn === body.inn && value.permit_number === body.permit_number &&
          value.birth_date === body.birth_date && value.license_since_year === body.license_since_year &&
          value.permit_photo_url === body.permit_photo_url && value.osago_url === body.osago_url &&
          value.selfie_url === body.selfie_url && (value.criminal_record_url || "") === criminalUrl &&
          value.osago_until === body.osago_until && value.permit_until === body.permit_until &&
          value.inspection_until === body.inspection_until && (value.osgop_until || "") === osgopUntil,
        isCurrent,
      );
      if (!isCurrent()) return;
      setApp(saved);
      completedDraft.current = true;
      setEditing(false);
      clearDraft(TAXI_APPLICATION_DRAFT);
      track("taxi_apply");
    } catch (e) {
      if (isCurrent()) {
        setError(e instanceof ApiError && e.message ? e.message :
          appText("Не удалось подтвердить отправку. Попробуй снова.", "Ебәреүҙе раҫлап булманы. Ҡабат ҡара."));
      }
    } finally {
      writing.current = false;
      if (isCurrent()) setBusy(false);
    }
  }

  // ---------------- Состояния ----------------
  if (boot === "loading") {
    return (
      <>
        <SubHeader title={appText("Стать таксистом Юлдаша", "Юлдаш таксисы булыу")} onBack={() => navigate(-1)} />
        <LoadingList count={2} />
      </>
    );
  }

  if (boot === "error") {
    return (
      <>
        <SubHeader title={appText("Стать таксистом Юлдаша", "Юлдаш таксисы булыу")} onBack={() => navigate(-1)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon state__icon--warn"><IconWarn size={34} /></div>
          <h2>{appText("Не получилось загрузить", "Йөкләргә булманы")}</h2>
          <button type="button" className="btn-primary" onClick={() => setRetry(value => value + 1)}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      </>
    );
  }

  if (boot === "gate") {
    return (
      <>
        <SubHeader title={appText("Такси Юлдаш", "Юлдаш такси")} onBack={() => navigate(-1)} />
        <div className="state" style={{ paddingTop: 40 }}>
          <div className="state__icon"><IconCar size={34} /></div>
          <h2>{appText("Такси скоро в твоём городе 🚕", "Такси тиҙҙән ҡалаңда 🚕")}</h2>
          <p>
            {gateMsg
              ? appText(gateMsg.ru, gateMsg.ba)
              : appText(
                  "Мы запускаем такси Юлдаша по городам постепенно. Оставайся с нами — скоро откроем и у тебя.",
                  "Юлдаш таксиһын ҡалалар буйынса аҫтабан асабыҙ. Беҙҙең менән ҡал — тиҙҙән һиндә лә асыла."
                )}
          </p>
          <button type="button" className="btn-primary" onClick={() => navigate("/driver")}>
            {appText("В кабинет водителя", "Йөрөтөүсе кабинетына")}
          </button>
        </div>
      </>
    );
  }

  // Статус: заявка уже подана и не в режиме редактирования.
  const st = app?.status;
  if (app && !editing && (st === "pending" || st === "approved" || st === "rejected")) {
    const map = {
      approved: {
        Icon: IconCheck,
        warn: false,
        title: appText("Ты в такси Юлдаша!", "Һин Юлдаш таксиһында!"),
        body: app.docs_expired
          ? appText("Обнови документы, чтобы снова принимать заказы.", "Заказдарҙы ҡабат алыр өсөн документтарҙы яңырт.")
          : app.osago_photo_required
            ? appText("Прикрепи фото нового ОСАГО в документах.", "Документтарҙа яңы ОСАГО фотоһын беркет.")
            : appText("Заявка одобрена. Можно выходить на линию.", "Ғариза хупланды. Линияға сығырға була."),
      },
      pending: {
        Icon: IconClock,
        warn: false,
        title: appText("Заявка на проверке", "Ғариза тикшереүҙә"),
        body: appText(
          "Мы проверяем документы. Обычно это недолго — пришлём уведомление.",
          "Документтарҙы тикшерәбеҙ. Ғәҙәттә оҙаҡ түгел — хәбәр итәбеҙ."
        ),
      },
      rejected: {
        Icon: IconWarn,
        warn: true,
        title: appText("Заявка отклонена", "Ғариза кире ҡағылды"),
        body: appText(
          "Поправь данные или документы и подай снова.",
          "Мәғлүмәтте йәки документтарҙы төҙәт тә ҡабат ебәр."
        ),
      },
    }[st as "approved" | "pending" | "rejected"];

    return (
      <>
        <SubHeader title={appText("Такси Юлдаш", "Юлдаш такси")} onBack={() => navigate(-1)} />
        <div className="state" style={{ paddingTop: 36 }}>
          <div className={"state__icon" + (map.warn ? " state__icon--warn" : "")}>
            <map.Icon size={34} />
          </div>
          <h2>{map.title}</h2>
          <p>{map.body}</p>
          {st === "rejected" && app.comment && (
            <div className="consents__status" style={{ marginTop: 4 }}>
              <IconWarn size={15} /> {app.comment}
            </div>
          )}
          {st === "approved" ? (
            <>
              {canJoinTaxiLine(app) && (
                <button type="button" className="btn-primary" onClick={() => navigate("/taxi-drive")}>
                  {appText("Выйти на линию", "Линияға сығыу")}
                </button>
              )}
              {(app.docs_expired || app.osago_photo_required) && (
                <button type="button" className={app.docs_expired ? "btn-primary" : "btn-soft"} onClick={() => navigate("/taxi-docs")}>
                  {appText("Открыть документы", "Документтарҙы асыу")}
                </button>
              )}
            </>
          ) : st === "rejected" ? (
            <button
              type="button"
              className="btn-primary"
              onClick={() => {
                const review = String(app.id) + ":" + (app.reviewed_at ?? app.created_at);
                if (draftReview !== review) {
                  const pending = completedDraft.current ? [] : unresolvedUploads;
                  if (completedDraft.current) {
                    completedDraft.current = false;
                    setDraftUploads([]);
                    setUnresolvedUploads([]);
                  }
                  setInn(app.inn);
                  setPermit(app.permit_number);
                  setBirth(app.birth_date);
                  setLicenseYear(String(app.license_since_year));
                  setPermitUrl(pending.includes("permit") ? "" : app.permit_photo_url || "");
                  setOsagoUrl(app.osago_photo_required || pending.includes("osago") ? "" : app.osago_url || "");
                  setSelfieUrl(pending.includes("selfie") ? "" : app.selfie_url || "");
                  setCriminalUrl(pending.includes("criminal") ? "" : app.criminal_record_url || "");
                  setOsagoUntil(app.osago_until || "");
                  setPermitUntil(app.permit_until || "");
                  setInspectionUntil(app.inspection_until || "");
                  setOsgopUntil(app.osgop_until || "");
                  setDraftReview(review);
                }
                setEditing(true);
              }}
            >
              {appText("Подать снова", "Ҡабат ебәреү")}
            </button>
          ) : (
            <button type="button" className="btn-primary" onClick={() => setRetry(value => value + 1)}>
              {appText("Обновить статус", "Статусты яңыртыу")}
            </button>
          )}
        </div>
      </>
    );
  }

  // Форма заявки.
  return (
    <>
      <SubHeader
        title={appText("Стать таксистом Юлдаша", "Юлдаш таксисы булыу")}
        subtitle={appText("По 580-ФЗ · документы под защитой", "580-ФЗ буйынса · документтар яҡлауҙа")}
        onBack={() => navigate(-1)}
      />

      {/* Условия — до формы: по ним человек и решает, идти к нам или нет.
          Проценты и часы дублируют backend/app/config.py (fee_tier*_percent, taxi_shift_limit_hours)
          и текст приложения. Публичной ручки с ними нет — меняются вместе, в трёх местах. */}
      <div className="act-card act-card--mint">
        <div className="act-card__title">
          <IconCheck size={18} /> {appText("Наши условия", "Беҙҙең шарттар")}
        </div>
        <p className="act-card__text">
          {appText(
            "Вози своих — по-соседски и без жадных процентов.",
            "Үҙеңдекеләрҙе йөрөт — күршеләрсә, комач процентһыҙ."
          )}
        </p>
        <div className="info-list">
          <div className="info-row">
            <span className="info-row__k">
              {appText("Комиссия", "Комиссия")}
            </span>
            <span className="info-row__v">
              {appText("Действующая ставка — в кабинете", "Ғәмәлдәге ставка — кабинетта")}
            </span>
          </div>
          <div className="info-row">
            <span className="info-row__k">{appText("Как платится", "Нисек түләнә")}</span>
            <span className="info-row__v">
              {appText("Раз в неделю по СБП", "Аҙнаға бер СБП аша")}
            </span>
          </div>
          <div className="info-row">
            <span className="info-row__k">{appText("На линии", "Линияла")}</span>
            <span className="info-row__v">{appText("до 8 часов в день", "көнөнә 8 сәғәткә тиклем")}</span>
          </div>
        </div>
        <p className="act-card__text" style={{ margin: "10px 0 0" }}>
          {appText(
            "Текущая ставка комиссии показана в кабинете водителя. Начисления и остаток к оплате проверяй в выписке и кошельке.",
            "Хәҙерге комиссия ставкаһы йөрөтөүсе кабинетында күрһәтелгән. Иҫәпләнгән сумманы һәм түләү ҡалдығын өҙөмтәлә һәм янсыҡта тикшер."
          )}
        </p>
      </div>

      {/* Что требует закон — отдельно от «что понадобится»: это не наши правила, а 580-ФЗ */}
      <div className="act-card">
        <div className="act-card__title">
          <IconIdCard size={18} /> {appText("По закону (580-ФЗ) нужно", "Закон буйынса (580-ФЗ) кәрәк")}
        </div>
        <div className="info-list">
          <div className="info-row">
            <span className="info-row__k">{appText("Самозанятость (ИНН)", "Үҙ эшмәкәрлеге (ИНН)")}</span>
            <span className="info-row__v">
              {appText("Бесплатно в «Мой налог», 10 минут", "«Мой налог»та бушлай, 10 минут")}
            </span>
          </div>
          <div className="info-row">
            <span className="info-row__k">{appText("Разрешение на такси", "Такси рөхсәте")}</span>
            <span className="info-row__v">
              {appText("Минтранс через Госуслуги", "Минтранс, Госуслуги аша")}
            </span>
          </div>
          <div className="info-row">
            <span className="info-row__k">{appText("ОСАГО", "ОСАГО")}</span>
            <span className="info-row__v">{appText("Действующий, на твою машину", "Ғәмәлдә, һинең машинаға")}</span>
          </div>
          <div className="info-row">
            <span className="info-row__k">{appText("Возраст 20+ и стаж от 2 лет", "Йәш 20+ һәм стаж 2 йылдан")}</span>
            <span className="info-row__v">{appText("Проверим по заявке", "Ғариза буйынса тикшерәбеҙ")}</span>
          </div>
          <div className="info-row">
            <span className="info-row__k">{appText("Чек после каждой поездки", "Һәр сәфәрҙән һуң чек")}</span>
            <span className="info-row__v">
              {appText("В «Мой налог» — обязанность самозанятого", "«Мой налог»та — үҙ эшмәкәренең бурысы")}
            </span>
          </div>
        </div>
      </div>

      <div className="verify-rules">
        <div className="verify-rules__head">
          <IconShield size={22} />
          {appText("Что понадобится", "Ни кәрәк")}
        </div>
        <ul>
          <li>{appText("ИНН — 10–12 цифр", "ИНН (10–12 һан)")}</li>
          <li>{appText("Номер разрешения на такси", "Такси рөхсәте номеры")}</li>
          <li>{appText("Стаж вождения от 2 лет, возраст 20+", "Йөрөтөү стажы 2 йылдан, йәш 20+")}</li>
          <li>{appText("Фото разрешения и ОСАГО", "Рөхсәт һәм ОСАГО фотоһы")}</li>
        </ul>
        <p>
          {appText(
            "Документы видит только модератор. Браузер не сохраняет личные поля и ссылки на фото в черновике.",
            "Документтарҙы тик модератор күрә. Браузер ҡараламаға шәхси мәғлүмәтте һәм фото һылтанмаларын һаҡламай."
          )}
        </p>
      </div>

      <label className="field">
        <span className="field__label">{appText("ИНН", "ИНН")}</span>
        <input
          className="field__input"
          value={inn}
          onChange={(e) => setInn(e.target.value.replace(/\D/g, ""))}
          inputMode="numeric"
          placeholder="1234567890"
          autoComplete="off"
        />
      </label>

      <label className="field" style={{ marginTop: 10 }}>
        <span className="field__label">{appText("Номер разрешения на такси", "Такси рөхсәте номеры")}</span>
        <input
          className="field__input"
          value={permit}
          onChange={(e) => setPermit(e.target.value)}
          placeholder="АА-102-000123"
          autoComplete="off"
        />
      </label>

      <div className="field-row" style={{ marginTop: 10 }}>
        <label className="field" style={{ flex: 1 }}>
          <span className="field__label">{appText("Дата рождения", "Тыуған көн")}</span>
          <input className="field__input" type="date" value={birth} onChange={(e) => setBirth(e.target.value)} />
        </label>
        <label className="field" style={{ flex: 1 }}>
          <span className="field__label">{appText("Права с года", "Права алған йыл")}</span>
          <input
            className="field__input"
            value={licenseYear}
            onChange={(e) => setLicenseYear(e.target.value.replace(/\D/g, "").slice(0, 4))}
            inputMode="numeric"
            placeholder="2015"
          />
        </label>
      </div>

      <h2 className="section-title">{appText("Машина", "Машина")}</h2>
      <p className="taxi-note" style={{ marginTop: 0 }}>
        {appText(
          "После одобрения заявки доступен Эконом. Комфорт, Бизнес и Минивэн подтверждает модератор. При смене машины нужна повторная проверка.",
          "Заявка раҫланғас, Эконом асыла. Комфорт, Бизнес һәм Минивэнды модератор раҫлай. Машина алмашынһа, ҡабат тикшереү кәрәк."
        )}
      </p>
      <div className="grid-2">
        <label className="field">
          <span className="field__label">{appText("Год выпуска", "Сығарылған йыл")}</span>
          <input
            className="field__input"
            inputMode="numeric"
            value={carYear}
            onChange={(e) => setCarYear(e.target.value.replace(/[^\d]/g, "").slice(0, 4))}
            placeholder="2019"
          />
        </label>
        <label className="field">
          <span className="field__label">{appText("Мест для пассажиров", "Юлаусы урыны")}</span>
          <input
            className="field__input"
            inputMode="numeric"
            value={profileCar?.seats ?? seats}
            readOnly={Boolean(profileCar)}
            onChange={(e) => setSeats(e.target.value.replace(/[^\d]/g, "").slice(0, 2))}
            placeholder="4"
          />
          {profileCar && <span className="field__hint">
            {appText("Число мест меняется в профиле водителя.", "Урын һаны йөрөтөүсе профилендә үҙгәртелә.")}
          </span>}
        </label>
      </div>
      <label className="field">
        <span className="field__label">{appText("Цвет кузова", "Кузов төҫө")}</span>
        <input
          className="field__input"
          value={profileCar?.color ?? carColor}
          readOnly={Boolean(profileCar)}
          onChange={(e) => setCarColor(e.target.value.slice(0, 40))}
          placeholder={appText("белый", "аҡ")}
        />
        {profileCar && <span className="field__hint">
          {appText("Цвет машины меняется в профиле водителя.", "Машина төҫө йөрөтөүсе профилендә үҙгәртелә.")}
        </span>}
        <span className="field__hint">
          {appText(
            "В Башкирии такси возят только чёрные, белые и жёлтые машины — это закон республики, не наше правило.",
            "Башҡортостанда такси булып тик ҡара, аҡ һәм һары машиналар йөрөй — был республика закны, беҙҙең ҡағиҙә түгел."
          )}
        </span>
      </label>
      {profileCar && (
        <button type="button" className="btn-soft" onClick={() => navigate("/verify-driver")}>
          {appText("Изменить машину в профиле водителя", "Йөрөтөүсе профилендә машинаны үҙгәртеү")}
        </button>
      )}
      <div className="chips">
        <button
          type="button"
          className={"chip" + (carAc ? " chip--on" : "")}
          aria-pressed={Boolean(carAc)}
          onClick={() => setCarAc(!carAc)}
        >
          {appText("Кондиционер работает", "Кондиционер эшләй")}
        </button>
        <button
          type="button"
          className={"chip" + (carSedan ? " chip--on" : "")}
          aria-pressed={Boolean(carSedan)}
          onClick={() => setCarSedan(!carSedan)}
        >
          {appText("Седан", "Седан")}
        </button>
        <button
          type="button"
          className={"chip" + (carLeather ? " chip--on" : "")}
          aria-pressed={Boolean(carLeather)}
          onClick={() => setCarLeather(!carLeather)}
        >
          {appText("Кожаный салон", "Күн салон")}
        </button>
        <button
          type="button"
          className={"chip" + (carLightSalon ? " chip--on" : "")}
          aria-pressed={Boolean(carLightSalon)}
          onClick={() => setCarLightSalon(!carLightSalon)}
        >
          {appText("Светлый салон", "Яҡты салон")}
        </button>
      </div>

      {/* Документы */}
      <h2 className="section-title">{appText("Документы", "Документтар")}</h2>
      <DocSlot
        title={appText("Разрешение на такси", "Такси рөхсәте")}
        hint={appText("Фото разрешения", "Рөхсәт фотоһы")}
        url={permitUrl}
        uploading={uploading === "permit"}
        disabled={!!uploading || busy}
        onPick={(f) => pick("permit", f)}
      />
      <label className="field">
        <span className="field__label">{appText("Разрешение действует до", "Рөхсәттең ғәмәлдә булыу ваҡыты")}</span>
        <input className="field__input" type="date" required value={permitUntil} onChange={e => setPermitUntil(e.target.value)} />
      </label>
      <DocSlot
        title={appText("Полис ОСАГО", "ОСАГО полисы")}
        hint={needsNewPolicy
          ? appText("Фото нового полиса", "Яңы полис фотоһы")
          : appText("Фото полиса", "Полис фотоһы")}
        url={missingPolicyPhoto ? "" : osagoUrl}
        uploading={uploading === "osago"}
        disabled={!!uploading || busy}
        onPick={(f) => pick("osago", f)}
      />
      <label className="field">
        <span className="field__label">{appText("ОСАГО действует до", "ОСАГО-ның ғәмәлдә булыу ваҡыты")}</span>
        <input className="field__input" type="date" required value={osagoUntil} onChange={e => setOsagoUntil(e.target.value)} />
      </label>
      <label className="field">
        <span className="field__label">{appText("Диагностическая карта действует до", "Диагностика картаһының ғәмәлдә булыу ваҡыты")}</span>
        <input className="field__input" type="date" required value={inspectionUntil} onChange={e => setInspectionUntil(e.target.value)} />
      </label>
      <label className="field">
        <span className="field__label">{appText("ОСГОП действует до", "ОСГОП-тың ғәмәлдә булыу ваҡыты")}</span>
        <input className="field__input" type="date" required={Boolean(app?.osgop_until)} value={osgopUntil} onChange={e => setOsgopUntil(e.target.value)} />
      </label>
      <DocSlot
        title={appText("Селфи с правами", "Права менән селфи")}
        hint={appText("Селфи с водительскими правами в руках", "Йөрөтөүсе таныҡлығын ҡулда тотоп селфи")}
        url={selfieUrl}
        uploading={uploading === "selfie"}
        disabled={!!uploading || busy}
        onPick={(f) => pick("selfie", f)}
      />
      <DocSlot
        title={appText("Справка о несудимости", "Судимлек юҡлығы белешмәһе")}
        hint={appText(
          "С Госуслуг. По желанию, но повышает доверие соседей.",
          "Госуслугиҙан. Теләк буйынса, әммә күршеләр ышанысын арттыра."
        )}
        url={criminalUrl}
        uploading={uploading === "criminal"}
        disabled={!!uploading || busy}
        onPick={(f) => pick("criminal", f)}
      />

      {error && <div className="auth__error" role="alert">{error}</div>}
      {!error && !uploading && unresolvedUploads.length > 0 && <div className="auth__error" role="alert">
        {appText("Загрузи выбранные фото ещё раз.", "Һайланған фотоларҙы тағы йөклә.")}
      </div>}

      <button type="button" className="btn-primary submit-btn" style={{ marginTop: 14 }} onClick={submit} disabled={!canSubmit}>
        {busy ? (
          appText("Отправляем…", "Ебәрәбеҙ…")
        ) : (
          <>
            <IconCheck size={18} /> {appText("Отправить заявку", "Ғариза ебәреү")}
          </>
        )}
      </button>
    </>
  );
}
