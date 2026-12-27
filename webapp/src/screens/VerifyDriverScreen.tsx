// ================================================================
//  «Проверка водителя» / стать водителем. RequireAuth.
//  Правила + данные авто + загрузка фото прав/авто
//  (POST /upload/photo multipart `file` → защищённый url) →
//  отправка на проверку (POST /driver/verify {license_url, car_photo_url}).
//  Начальный статус из GET /driver/status, после отправки — из ответа POST.
// ================================================================
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { confirmSaved, recognizedDriverVerdict } from "../utils/taxiAdmission";
import {
  fetchDriverStatus,
  uploadDoc,
  submitDriverVerify,
  setDriverProfile,
  type DriverStatus,
} from "../api/driver";
import { LoadingList } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconCheck, IconCamera, IconShield, IconClock, IconWarn } from "../components/Icons";

type Status = "loading" | "error" | "ready";

/** Один слот загрузки фото (права / авто). */
function PhotoSlot({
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
      disabled={uploading || disabled}
    >
      <input
        ref={ref}
        type="file"
        accept="image/*"
        hidden
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) onPick(f);
          e.target.value = ""; // позволить выбрать тот же файл снова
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

export default function VerifyDriverScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const generation = useRef(getSessionGeneration()).current;
  const mounted = useRef(false);
  const writing = useRef(false);
  const isCurrent = () => mounted.current && getSessionGeneration() === generation;

  const [status, setStatus] = useState<Status>("loading");
  const [driver, setDriver] = useState<DriverStatus | null>(null);
  const [retry, setRetry] = useState(0);

  const [licenseUrl, setLicenseUrl] = useState("");
  const [carPhotoUrl, setCarPhotoUrl] = useState("");
  const [uploadingLic, setUploadingLic] = useState(false);
  const [uploadingCar, setUploadingCar] = useState(false);

  const [carMake, setCarMake] = useState("");
  const [carModel, setCarModel] = useState("");
  const [carPlate, setCarPlate] = useState("");
  const [carColor, setCarColor] = useState("");
  const [seats, setSeats] = useState("4");
  const [editingCar, setEditingCar] = useState(false);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    mounted.current = true;
    const current = () => !signal.aborted && getSessionGeneration() === generation;
    setStatus("loading");
    fetchDriverStatus(signal, generation)
      .then((st) => {
        if (!current()) return;
        if (!["none", "pending", "verified", "rejected"].includes(st?.docs_status) || typeof st.verified !== "boolean") {
          throw new TypeError("Invalid driver status");
        }
        setDriver(st);
        setFreshCar("");
        setError(null);
        setLicenseUrl(st.license_url || "");
        setCarPhotoUrl(st.car_photo_url || "");
        setCarMake(st.car_make || "");
        setCarModel(st.car_model || "");
        setCarPlate(st.car_plate || "");
        setCarColor(st.car_color || "");
        setSeats(String(st.seats || 4));
        setStatus("ready");
      })
      .catch((e) => {
        if (!current() || e?.name === "AbortError") return;
        setStatus("error");
      });
    return () => {
      mounted.current = false;
      controller.abort();
    };
  }, [generation, retry]);

  const [freshCar, setFreshCar] = useState("");
  const car = {
    car_make: carMake.trim(), car_model: carModel.trim(), car_plate: carPlate.trim(),
    car_color: carColor.trim(), seats: Number(seats),
  };
  const carKey = JSON.stringify(car);
  type CarProfile = Pick<DriverStatus, "car_make" | "car_model" | "car_plate" | "car_color" | "seats">;
  const carIdentityMatches = (value: CarProfile) =>
    car.car_make === (value.car_make || "") && car.car_model === (value.car_model || "") &&
    car.car_plate === (value.car_plate || "") && car.car_color === (value.car_color || "");
  const carMatches = (value: CarProfile) => carIdentityMatches(value) && car.seats === value.seats;
  const carChanged = Boolean(driver && !carMatches(driver));
  const carNeedsPhoto = (editingCar || !driver?.car_photo_url || !carIdentityMatches(driver) ||
    (driver.docs_status === "verified" && !driver.verified)) && freshCar !== carKey;

  async function pick(kind: "license" | "car", file: File) {
    if (writing.current || !isCurrent()) return;
    writing.current = true;
    const setUploading = kind === "license" ? setUploadingLic : setUploadingCar;
    const setUrl = kind === "license" ? setLicenseUrl : setCarPhotoUrl;
    setUploading(true);
    setUrl("");
    if (kind === "car") setFreshCar("");
    setError(null);
    try {
      const { url } = await uploadDoc(file, undefined, generation);
      if (!isCurrent()) return;
      setUrl(url);
      if (kind === "car") setFreshCar(carKey);
    } catch (e) {
      if (isCurrent()) {
        setError(e instanceof ApiError && e.message ? e.message :
          appText("Не удалось загрузить фото, попробуй ещё раз", "Фотоны йөкләп булманы. Ҡабат ҡара."));
      }
    } finally {
      writing.current = false;
      if (isCurrent()) setUploading(false);
    }
  }

  const needsReplacement = driver?.docs_status === "rejected" &&
    driver.license_url === licenseUrl && driver.car_photo_url === carPhotoUrl;
  const photoActionsDisabled = busy || uploadingLic || uploadingCar;
  const canSubmit = status === "ready" && !!licenseUrl && !!carPhotoUrl && !carNeedsPhoto && !needsReplacement &&
    Number.isInteger(car.seats) && car.seats >= 1 && car.seats <= 8 &&
    !photoActionsDisabled;

  async function submit() {
    if (!canSubmit || !driver || writing.current || !isCurrent()) return;
    writing.current = true;
    setBusy(true);
    setError(null);
    const read = () => fetchDriverStatus(undefined, generation);
    try {
      if (carChanged) {
        await confirmSaved(
          () => setDriverProfile(car, generation),
          read,
          value => !!value && carMatches(value),
          isCurrent,
        );
      }
      const body = { license_url: licenseUrl, car_photo_url: carPhotoUrl };
      const refreshed = await confirmSaved(
        async () => {
          await submitDriverVerify(body, generation);
          return read();
        },
        read,
        value => !!value && carMatches(value) &&
          ["pending", "verified", "rejected"].includes(value.docs_status) &&
          typeof value.verified === "boolean" &&
          value.license_url === body.license_url && value.car_photo_url === body.car_photo_url,
        isCurrent,
      );
      if (isCurrent()) {
        setDriver(refreshed);
        setEditingCar(false);
      }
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

  const docs = driver ? recognizedDriverVerdict(driver) : undefined;

  if (!editingCar && status === "ready" && (docs === "verified" || docs === "pending")) {
    const verified = docs === "verified";
    return (
      <>
        <SubHeader title={appText("Проверка водителя", "Йөрөтөүсе тикшереүе")} onBack={() => navigate("/driver")} />
        <div className="state">
          <div className="state__icon">{verified ? <IconCheck size={34} /> : <IconClock size={34} />}</div>
          <h2>
            {verified
              ? appText("Ты проверенный водитель", "Һин тикшерелгән йөрөтөүсе")
              : appText("Документы на проверке", "Документтар тикшереүҙә")}
          </h2>
          <p>
            {verified
              ? appText(
                  "Бейдж «Проверен» уже виден пассажирам. Спасибо за доверие 🤝",
                  "«Тикшерелгән» билдәһе юлаусыларға күренә инде. Ышаныс өсөн рәхмәт 🤝"
                )
              : appText(
                  "Мы проверим фото и данные. Обычно это недолго — пришлём уведомление.",
                  "Фото һәм мәғлүмәтте тикшерәбеҙ. Ғәҙәттә оҙаҡ түгел — хәбәр итәбеҙ."
                )}
          </p>
          <button type="button" className="btn-primary" onClick={() => navigate("/driver")}>
            {appText("В кабинет водителя", "Йөрөтөүсе кабинетына")}
          </button>
          {verified && <button type="button" className="btn-soft" onClick={() => {
            setFreshCar("");
            setEditingCar(true);
          }}>
            {appText("Изменить машину", "Машинаны үҙгәртеү")}
          </button>}
          {!verified && <button type="button" className="btn-soft" onClick={() => setRetry(value => value + 1)}>
            {appText("Обновить статус", "Статусты яңыртыу")}
          </button>}
        </div>
      </>
    );
  }

  return (
    <>
      <SubHeader
        title={editingCar ? appText("Изменить машину", "Машинаны үҙгәртеү") :
          appText("Стать водителем", "Йөрөтөүсе булыу")}
        subtitle={appText("Проверка — это доверие «между своими»", "Тикшереү — был «үҙебеҙ араһында» ышаныс")}
        onBack={() => navigate(-1)}
      />

      {status === "loading" && <LoadingList count={2} />}

      {status === "error" && (
        <div className="state" style={{ paddingTop: 28 }}>
          <div className="state__icon state__icon--warn"><IconWarn size={34} /></div>
          <h2>{appText("Не получилось загрузить", "Йөкләргә булманы")}</h2>
          <button type="button" className="btn-primary" onClick={() => setRetry(value => value + 1)}>
            {appText("Повторить", "Ҡабатлау")}
          </button>
        </div>
      )}

      {status === "ready" && (
        <>
          {docs === "rejected" && (
            <div className="consents__status" style={{ marginTop: 12 }}>
              <IconWarn size={15} /> {appText(
                "Прошлая проверка не пройдена. Проверь, что фото чёткие, и отправь снова.",
                "Үткән тикшереү үтмәне. Фото асыҡ булһын, ҡабат ебәр."
              )}
              {/* Отказ без совета — тупик: человек шлёт то же самое фото по второму
                  разу и снова получает отказ. Говорим, что именно проверить. */}
              <p className="verify-hint">
                {appText(
                  "Сделай фото прав чётким: хорошо освещено, без бликов, номер и срок читаются.",
                  "Права фотоһын асыҡ яһа: яҡшы яҡтыртылған, ялтырауһыҙ, номер һәм ваҡыт уҡыла."
                )}
              </p>
            </div>
          )}

          {/* Правила */}
          <div className="verify-rules">
            <div className="verify-rules__head">
              <IconShield size={22} />
              {appText("Что нужно", "Ни кәрәк")}
            </div>
            <ul>
              <li>{appText("Действующие водительские права", "Ғәмәлдәге йөрөтөүсе таныҡлығы")}</li>
              <li>{appText("Фото автомобиля целиком", "Автомобилдең тулы фотоһы")}</li>
              <li>{appText("Данные совпадают с документами", "Мәғлүмәт документтарға тап килә")}</li>
            </ul>
            <p>
              {appText(
                "Фото видят только модератор и ты. Мы не публикуем документы и телефон.",
                "Фотоны тик модератор һәм һин күрә. Документ һәм телефон баҫылмай."
              )}
            </p>
          </div>

          {/* Загрузка фото */}
          {/* Данные авто (необязательно, но помогает проверке) */}
          <h2 className="section-title">{appText("Об автомобиле", "Автомобиль тураһында")}</h2>
          <div className="field-row">
            <label className="field" style={{ flex: 1 }}>
              <span className="field__label">{appText("Марка", "Марка")}</span>
              <input className="field__input" value={carMake} onChange={(e) => setCarMake(e.target.value)}
                placeholder={appText("Лада", "Лада")} autoComplete="off" />
            </label>
            <label className="field" style={{ flex: 1 }}>
              <span className="field__label">{appText("Модель", "Модель")}</span>
              <input className="field__input" value={carModel} onChange={(e) => setCarModel(e.target.value)}
                placeholder={appText("Веста", "Веста")} autoComplete="off" />
            </label>
          </div>
          <label className="field">
            <span className="field__label">{appText("Госномер", "Дәүләт номеры")}</span>
            <input className="field__input" value={carPlate} onChange={(e) => setCarPlate(e.target.value)}
              placeholder="А123ВС 102" autoComplete="off" />
          </label>

          <div className="field-row">
            <label className="field">
              <span className="field__label">{appText("Цвет кузова", "Кузов төҫө")}</span>
              <input className="field__input" value={carColor} onChange={e => setCarColor(e.target.value)}
                maxLength={40} autoComplete="off" />
            </label>
            <label className="field">
              <span className="field__label">{appText("Мест для пассажиров", "Юлаусы урыны")}</span>
              <input className="field__input" value={seats} type="number" min={1} max={8}
                onChange={e => setSeats(e.target.value)} />
            </label>
          </div>

          <PhotoSlot
            title={appText("Водительские права", "Водитель праваһы")}
            hint={appText("Нажми, чтобы выбрать фото", "Фото һайлар өсөн баҫ")}
            url={licenseUrl}
            uploading={uploadingLic}
            disabled={photoActionsDisabled}
            onPick={file => pick("license", file)}
          />
          <PhotoSlot
            title={appText("Фото автомобиля", "Автомобиль фотоһы")}
            hint={appText("Машина целиком, виден госномер", "Машина тулыһынса, номер күренә")}
            url={carNeedsPhoto ? "" : carPhotoUrl}
            uploading={uploadingCar}
            disabled={photoActionsDisabled}
            onPick={file => pick("car", file)}
          />
          {carNeedsPhoto && (
            <p className="verify-hint">{appText("Прикрепи свежее фото этой машины.", "Ошо машинаның яңы фотоһын беркет.")}</p>
          )}

          {error && <div className="auth__error" role="alert">{error}</div>}

          <button type="button" className="btn-primary submit-btn" onClick={submit} disabled={!canSubmit}>
            {busy ? (
              appText("Отправляем…", "Ебәрәбеҙ…")
            ) : (
              <>
                <IconCheck size={18} /> {appText("Отправить на проверку", "Тикшереүгә ебәреү")}
              </>
            )}
          </button>
        </>
      )}
    </>
  );
}
