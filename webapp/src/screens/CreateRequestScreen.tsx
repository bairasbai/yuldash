// ================================================================
//  Создание заявки пассажира (POST /requests). Требует вход.
//  Откуда/куда/когда/места/цена/категория + сворачиваемый блок
//  «Дополнительно» (условия, «только для своих», комментарий).
// ================================================================
import { useId, useRef, useState } from "react";
import { getFeatures, useFeatures } from "../features";
import { isRideCategoryOpen } from "../featureRules";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError } from "../api/client";
import { createRequest, type RequestInput, type RequestWheelchairType } from "../api/requests";
import type { ChildRestraintCount } from "../api/bookings";
import { validChildRestraintCount } from "../utils/childRestraint";
import { RequestRestraintEditor, RestraintOfferStatus, useRestraintOfferCapability } from "../components/RequestChildRestraint";
import { track } from "../analytics";
import type { RideCategory } from "../api/rides";
import { SubHeader } from "./ConsentsScreen";
import { IconCheck, IconBolt, IconHospital, IconUsers } from "../components/Icons";
import { YuModeRideshare } from "../components/BrandIcons";
import { AmenityIcon } from "../components/amenityIcons";
import CityField from "../components/CityField";
import { rideStopPickText } from "../components/StopSuggestField";
import type { Settlement } from "../api/geo";
import { minDateTimeNow } from "../utils/dateInput";
import { parseWholeRubles } from "../utils/format";
import { useRepeatRequestRoute, type RepeatedRequest } from "../utils/useRepeatRequestRoute";
import RequestWheelchairNotice from "../components/RequestWheelchairNotice";
import { requestWheelchairLabels } from "../utils/requestWheelchair";

const MAX_PRICE_RUBLES = 1_000_000;

type Opt =
  | "baggage"
  | "child_seat"
  | "pets"
  | "women_only"
  | "non_smoking"
  | "air_conditioner";

export default function CreateRequestScreen() {
  const { appText, lang } = useLang();
  const navigate = useNavigate();

  const repeated = useRepeatRequestRoute();
  const [enteredFrom, setEnteredFrom] = useState("");
  const [enteredTo, setEnteredTo] = useState("");
  const [routeEdits, setRouteEdits] = useState<{ route: RepeatedRequest; from?: string; to?: string }>();
  const edits = routeEdits?.route === repeated ? routeEdits : undefined;
  const from = repeated ? edits?.from ?? repeated.from : enteredFrom;
  const to = repeated ? edits?.to ?? repeated.to : enteredTo;

  function changePlace(side: "from" | "to", value: string) {
    if (repeated) {
      setRouteEdits(previous => ({
        ...(previous?.route === repeated ? previous : { route: repeated }),
        [side]: value,
      }));
    } else if (side === "from") {
      setEnteredFrom(value);
    } else {
      setEnteredTo(value);
    }
  }

  const [when, setWhen] = useState(""); // datetime-local
  const [seats, setSeats] = useState(1);
  const [maxPrice, setMaxPrice] = useState("");
  const [maxPriceError, setMaxPriceError] = useState(false);
  const maxPriceInput = useRef<HTMLInputElement>(null);
  const lastPriceBadInput = useRef(false);
  const maxPriceId = useId();
  const maxPriceErrorId = maxPriceId + "-error";
  const [category, setCategory] = useState<RideCategory>("regular");
  const features = useFeatures();
  const categoryOpen = isRideCategoryOpen(category, features);

  const [showMore, setShowMore] = useState(false);
  const [opts, setOpts] = useState<Record<Opt, boolean>>({
    baggage: false,
    child_seat: false,
    pets: false,
    women_only: false,
    non_smoking: false,
    air_conditioner: false,
  });
  const [onlyTrusted, setOnlyTrusted] = useState(false);
  const restraintCapability = useRestraintOfferCapability();
  const [restraint, setRestraint] = useState<ChildRestraintCount | null>(null);
  const [wheelchairType, setWheelchairType] = useState<RequestWheelchairType | "">("");
  const [comment, setComment] = useState("");

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [createdId, setCreatedId] = useState<number | null>(null);

  const cats: { key: RideCategory; label: string; icon: JSX.Element }[] = [
    { key: "regular", label: appText("Обычная", "Ябай"), icon: <YuModeRideshare size={20} /> },
    { key: "urgent", label: appText("Срочно", "Ашығыс"), icon: <IconBolt size={20} /> },
    { key: "hospital", label: appText("В больницу", "Дауаханаға"), icon: <IconHospital size={20} /> },
  ];

  const optList: { key: Opt; label: string }[] = [
    { key: "baggage", label: appText("Есть багаж", "Багаж бар") },
    { key: "child_seat", label: appText("Нужно детское кресло", "Бала урыны кәрәк") },
    { key: "pets", label: appText("Со мной питомец", "Хайуан менән") },
    { key: "women_only", label: appText("Только женщины", "Тик ҡатын-ҡыҙ") },
    { key: "non_smoking", label: appText("Без курения", "Тартмайынса") },
    { key: "air_conditioner", label: appText("С кондиционером", "Кондиционер менән") },
  ];

  const restraintReady = !opts.child_seat || category === "regular" && restraintCapability.state === "on" &&
    validChildRestraintCount(restraint) && restraint.seats + restraint.boosters > 0 && restraint.seats + restraint.boosters <= seats;
  const canSubmit = categoryOpen && from.trim().length > 0 && to.trim().length > 0 && !busy && restraintReady;
  // Как Android: сёла-тёзки сохраняют район; городам и райцентрам хватает их имени.
  const settlementText = (town: Settlement) => town.kind === "village"
    ? rideStopPickText(town, lang === "ba")
    : lang === "ba" ? town.name_ba || town.name_ru : town.name_ru;

  async function submit() {
    if (repeated && !repeated.isCurrent()) return;
    if (!canSubmit || !isRideCategoryOpen(category, getFeatures())) return;
    const badInput = maxPriceInput.current?.validity.badInput || lastPriceBadInput.current;
    const submittedMaxPrice = !badInput && maxPrice !== "" ? parseWholeRubles(maxPrice, MAX_PRICE_RUBLES) : null;
    if (badInput || (maxPrice !== "" && submittedMaxPrice === null)) {
      setMaxPriceError(true);
      setError(null);
      maxPriceInput.current?.focus();
      return;
    }

    setMaxPriceError(false);
    setBusy(true);
    setError(null);
    const body: RequestInput = {
      from_city: from.trim(),
      to_city: to.trim(),
      desired_at: when ? new Date(when).toISOString() : null,
      seats,
      max_price: submittedMaxPrice,
      category,
      only_trusted: onlyTrusted,
      comment: comment.trim(),
      ...opts,
      ...(opts.child_seat && restraint && { child_restraint_request: restraint }),
      ...(wheelchairType && { wheelchair: true, wheelchair_type: wheelchairType }),
    };
    try {
      const row = await createRequest(body);
      // Заявка создана — ключевая конверсия пассажира. Категория безопасна (не PII).
      track("create_request", { category });
      setCreatedId(row.id);
      setDone(true);
    } catch (e) {
      setError(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось отправить. Попробуй снова.", "Ебәрергә булманы. Ҡабат ҡара.") // DRAFT
      );
    } finally {
      setBusy(false);
    }
  }

  if (done) {
    return (
      <>
        <SubHeader
          title={appText("Заявка отправлена", "Заявка ебәрелде")}
          onBack={() => navigate("/map")}
        />
        <div className="state">
          <div className="state__icon"><IconCheck size={34} /></div>
          <h2>{wheelchairType ? appText("Заявка сохранена", "Ғариза һаҡланды")
            : appText("Готово! Ищем водителя", "Әҙер! Йөрөтөүсе эҙләйбеҙ")}</h2>
          {wheelchairType ? <RequestWheelchairNotice /> : <p>
            {appText(
              "Как только кто-то откликнется — покажем предложения. Загляни во «Мои заявки».",
              "Кемдер яуап бирһә — тәҡдимдәрҙе күрһәтәбеҙ. «Минең заявкалар»ға кил."
            )}
          </p>}
          {createdId != null && (
            <button
              type="button"
              className="btn-primary"
              onClick={() => navigate(wheelchairType ? "/my-requests" : `/requests/${createdId}/responses`)}
            >
              {wheelchairType ? appText("Мои заявки", "Минең заявкалар") : appText("Смотреть отклики", "Яуаптарҙы ҡарарға")}
            </button>
          )}
          <button
            type="button"
            className="btn-ghost"
            style={{ marginTop: 10 }}
            onClick={() => navigate("/map")}
          >
            {appText("На карту", "Картаға")}
          </button>
        </div>
      </>
    );
  }

  return (
    <>
      <SubHeader
        title={appText("Куда едем?", "Ҡайҙа барабыҙ?")}
        subtitle={appText("Оставь заявку — водители откликнутся", "Заявка ҡалдыр — йөрөтөүселәр яуап бирер")}
        onBack={() => navigate(-1)}
      />

      <div className="form">
        {/* Подсказки из справочника: заявка и поездка должны быть написаны
            одинаково, иначе они не встретятся в поиске. */}
        <CityField
          label={appText("Откуда", "Ҡайҙан")}
          value={from}
          suggestionsEnabled={!repeated || edits?.from !== undefined}
          onChange={(value) => changePlace("from", value)}
          onPick={(town) => changePlace("from", settlementText(town))}
          placeholder={appText("Город или село", "Ҡала йәки ауыл")}
        />

        <CityField
          label={appText("Куда", "Ҡайҙа")}
          value={to}
          suggestionsEnabled={!repeated || edits?.to !== undefined}
          onChange={(value) => changePlace("to", value)}
          onPick={(town) => changePlace("to", settlementText(town))}
          placeholder={appText("Город или село", "Ҡала йәки ауыл")}
        />

        <label className="field">
          <span className="field__label">{appText("Когда (необязательно)", "Ҡасан (мотлаҡ түгел)")}</span>
          <input
            className="field__input"
            type="datetime-local"
            min={minDateTimeNow()}
            value={when}
            onChange={(e) => setWhen(e.target.value)}
          />
        </label>

        <div className="field-row">
          <div className="field" style={{ flex: 1 }}>
            <span className="field__label">{appText("Мест", "Урын")}</span>
            <div className="stepper">
              <button
                type="button"
                onClick={() => setSeats((s) => Math.max(1, s - 1))}
                aria-label={appText("Меньше", "Кәм")}
              >
                −
              </button>
              <b>{seats}</b>
              <button
                type="button"
                onClick={() => setSeats((s) => Math.min(8, s + 1))}
                aria-label={appText("Больше", "Күберәк")}
              >
                +
              </button>
            </div>
          </div>
          <div className="field" style={{ flex: 1 }}>
            <label className="field__label" htmlFor={maxPriceId}>{appText("Цена до, ₽", "Хаҡ, ₽ ҡәҙәр")}</label>
            <input
              ref={maxPriceInput}
              id={maxPriceId}
              className="field__input"
              type="number"
              inputMode="numeric"
              min={0}
              max={MAX_PRICE_RUBLES}
              value={maxPrice}
              onInput={(e) => {
                // Временно некорректный ввод может иметь пустое value даже до настоящей очистки.
                lastPriceBadInput.current = e.currentTarget.validity.badInput;
                setMaxPriceError(false);
              }}
              onChange={(e) => setMaxPrice(e.target.value)}
              aria-invalid={maxPriceError || undefined}
              aria-describedby={maxPriceError ? maxPriceErrorId : undefined}
              placeholder={appText("не важно", "мөһим түгел")}
            />
            {maxPriceError && (
              <p id={maxPriceErrorId} className="auth__error" role="alert">
                {appText("Введи целую сумму от 0 до 1 000 000 ₽.", "0-ҙән 1 000 000 һумға тиклем бөтөн һан индер.")}
              </p>
            )}
          </div>
        </div>

        <span className="field__label" style={{ marginTop: 4 }}>
          {appText("Тип поездки", "Сәфәр төрө")}
        </span>
        <div className="seg">
          {cats.map((c) => (
            <button
              key={c.key}
              type="button"
              className={"seg__item" + (category === c.key ? " is-active" : "")}
              onClick={() => setCategory(c.key)}
            >
              <span>{c.icon}</span>
              {c.label}
            </button>
          ))}
        </div>

        <div className="more-block">
          <button
            type="button"
            className="more-toggle"
            onClick={() => setShowMore((v) => !v)}
            aria-expanded={showMore}
          >
            {appText("Дополнительно", "Өҫтәмә")}
            <span className={"more-toggle__chev" + (showMore ? " open" : "")}>⌄</span>
          </button>

          {showMore && (
          <div className="more-body">
            <div className="opt-grid">
              {optList.map((o) => (
                <button
                  key={o.key}
                  type="button"
                  className={"opt-chip" + (opts[o.key] ? " is-active" : "")}
                  onClick={() => setOpts((p) => ({ ...p, [o.key]: !p[o.key] }))}
                >
                  {opts[o.key] ? <IconCheck size={16} /> : <AmenityIcon amenity={o.key} size={16} />}
                  {o.label}
                </button>
              ))}
            </div>

            {opts.child_seat && <>
              <RestraintOfferStatus capability={restraintCapability} />
              {category !== "regular" && <p role="status">{appText("Запрос устройств доступен в обычной заявке на себя.",
                "Ҡулайламаларҙы үҙең өсөн ябай ғаризала һорап була.")}</p>}
              {category === "regular" && restraintCapability.state === "on" && <RequestRestraintEditor
                value={restraint} onChange={setRestraint} seats={seats} disabled={busy} />}
            </>}

            <label className="field" style={{ marginTop: 12 }}>
              <span className="field__label">{appText("Коляска", "Коляска")}</span>
              <select className="field__input" value={wheelchairType} disabled={busy} onChange={(event) => {
                const value = event.target.value;
                if (value === "" || value === "folded" || value === "seated") setWheelchairType(value);
              }}>
                <option value="">{appText("Без коляски", "Коляскаһыҙ")}</option>
                <option value="folded">{appText(...requestWheelchairLabels.folded)}</option>
                <option value="seated">{appText(...requestWheelchairLabels.seated)}</option>
              </select>
            </label>
            {wheelchairType && <RequestWheelchairNotice showHelp={false} />}

            <button
              type="button"
              className={"onb__simple" + (onlyTrusted ? " is-active" : "")}
              onClick={() => setOnlyTrusted((v) => !v)}
              style={{ marginTop: 12 }}
            >
              <span className="onb__simple-emoji"><IconUsers size={24} /></span>
              <span className="onb__simple-text">
                <b>{appText("Только для своих", "Тик үҙебеҙ өсөн")}</b>
                <span>
                  {appText(
                    "Заявку увидят только проверенные соседи",
                    "Заявканы тик тикшерелгән күршеләр күрер"
                  )}
                </span>
              </span>
              <span className={"switch" + (onlyTrusted ? " on" : "")} />
            </button>

            <label className="field" style={{ marginTop: 12 }}>
              <span className="field__label">{appText("Комментарий", "Аңлатма")}</span>
              <textarea
                className="field__input field__area"
                value={comment}
                maxLength={2000}
                onChange={(e) => setComment(e.target.value)}
                placeholder={appText(
                  "Например: заберите у школы, еду с одной сумкой",
                  "Мәҫәлән: мәктәп янынан алығыҙ, бер сумка менән"
                )}
              />
            </label>
          </div>
          )}
        </div>

        {error && <div className="auth__error">{error}</div>}
        {features.ready && !categoryOpen && <p role="status" className="sheet__note">
          {appText("Заявки этой категории пока недоступны.", "Был төр ғаризалар әлегә мөмкин түгел.")}
        </p>}

        <button
          type="button"
          className="btn-primary submit-btn"
          onClick={submit}
          disabled={!canSubmit}
        >
          {busy ? appText("Отправляем…", "Ебәрәбеҙ…") : wheelchairType
            ? appText("Опубликовать заявку", "Заявканы баҫтырыу")
            : appText("Найти водителя", "Йөрөтөүсе табырға")}
        </button>
      </div>
    </>
  );
}
