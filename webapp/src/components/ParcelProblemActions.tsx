// ================================================================
//  «Доставка не сложилась» — что делать курьеру и отправителю.
//  Зеркало backend parcels.py: attempt-failed / return-start /
//  return-done / dispute.
//
//  До этого выбор был бинарный: вручить (кому, если никого нет дома?)
//  или бросить заявку висеть. Теперь есть три честных пути:
//   • «Никого нет дома» — посылка остаётся у курьера, попробует ещё;
//   • «Везу обратно» → «Вернул» — груз возвращается отправителю,
//     комиссию платформа за это не берёт (услуга не оказана);
//   • спор — через настоящую «Справедливость»: вторая сторона
//     объясняется, решение приходит с причиной.
// ================================================================
import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { ApiError } from "../api/client";
import {
  parcelAttemptFailed,
  parcelDispute,
  parcelReturnDone,
  parcelReturnStart,
  releaseParcel,
  type Parcel,
  type ParcelDisputeType,
} from "../api/parcels";
import { IconArrow, IconFlag, IconWarn } from "./Icons";
import { canOpenParcelDispute } from "../utils/parcelDispute.js";

type Sheet = "failed" | "return" | "dispute" | "release";

const DISPUTE_TYPES: { key: ParcelDisputeType; ru: string; ba: string }[] = [
  { key: "parcel_damage", ru: "Повредили", ba: "Зыян күрҙе" },
  { key: "parcel_lost", ru: "Потеряли", ba: "Юғалтҡандар" },
  { key: "parcel_delay", ru: "Опоздали", ba: "Һуңлағандар" },
  { key: "recipient_absent", ru: "Получателя не было", ba: "Алыусы булманы" },
  { key: "wrong_contents", ru: "Не то содержимое", ba: "Эсендәгеһе тап килмәй" },
];

export default function ParcelProblemActions({
  parcel,
  role,
  onChanged,
}: {
  parcel: Parcel;
  /** courier — везёт посылку; sender — отправитель. */
  role: "courier" | "sender";
  onChanged: (p?: Parcel) => void;
}) {
  const { appText } = useLang();
  const { user } = useAuth();
  const [activeForm, setActiveForm] = useState<{ kind: Sheet; context: string } | null>(null);
  const [reason, setReason] = useState("");
  const [dtype, setDtype] = useState<ParcelDisputeType>("parcel_damage");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [incidentHref, setIncidentHref] = useState("");

  const assignedCourier = role === "courier" && user != null && parcel.courier_id === user.id;
  const accepted = parcel.status === "accepted";
  const carrying = parcel.status === "in_transit";
  const canFinishReturn = assignedCourier && parcel.status === "returning";
  const allowed = {
    release: assignedCourier && accepted,
    failed: assignedCourier && carrying,
    return: assignedCourier && (accepted || carrying),
    dispute: canOpenParcelDispute(parcel, user?.id),
  };
  const owner = [parcel.id, parcel.sender_id, parcel.courier_id, user?.id, role].join(":");
  const context = [owner, parcel.status].join(":");
  const sheet = activeForm?.context === context && allowed[activeForm.kind] ? activeForm.kind : null;
  const currentContext = useRef<{ key: string } | null>(null);
  const commandInFlight = useRef(false);

  useLayoutEffect(() => {
    currentContext.current = { key: context };
    return () => { currentContext.current = null; };
  }, [context]);

  useLayoutEffect(() => {
    setNote("");
    setIncidentHref("");
  }, [owner]);

  useLayoutEffect(() => {
    if (activeForm && !sheet) {
      setActiveForm(null);
      setReason("");
      setNote("");
    }
  }, [activeForm, sheet]);

  function openSheet(kind: Sheet) {
    if (busy || !allowed[kind]) return;
    setReason("");
    setDtype("parcel_damage");
    setNote("");
    setActiveForm({ kind, context });
  }

  function closeSheet() {
    setActiveForm(null);
    setReason("");
    setNote("");
  }

  async function run<T>(action: () => Promise<T>, okText: string, onSuccess?: (result: T) => void) {
    const startedIn = currentContext.current;
    if (commandInFlight.current || startedIn?.key !== context) return;
    commandInFlight.current = true;
    setBusy(true);
    setNote("");
    try {
      const res = await action();
      if (currentContext.current !== startedIn) return;
      closeSheet();
      setNote(okText);
      if (onSuccess) onSuccess(res);
      else onChanged((res as Parcel)?.id ? (res as Parcel) : undefined);
    } catch (e) {
      if (currentContext.current !== startedIn) return;
      setNote(
        e instanceof ApiError && e.message
          ? e.message
          : appText("Не получилось. Проверь сеть и повтори.", "Булманы. Селтәрҙе тикшереп ҡабатла.")
      );
    } finally {
      commandInFlight.current = false;
      if (currentContext.current) setBusy(false);
    }
  }

  return (
    <>
      {/* Курьер: везёт и что-то пошло не так */}
      {(allowed.return || canFinishReturn) && !sheet && (
        <div className="act-card__actions" style={{ marginTop: 10, flexWrap: "wrap" }}>
          {allowed.failed && (
            <button type="button" className="btn-soft" disabled={busy} onClick={() => openSheet("failed")}>
              {appText("Никого нет дома", "Өйҙә бер кем юҡ")}
            </button>
          )}
          {allowed.return && (
            <button type="button" className="btn-soft" disabled={busy} onClick={() => openSheet("return")}>
              <IconArrow size={16} /> {appText("Везу обратно", "Кире алып барам")}
            </button>
          )}
          {/* Пока посылку не забрали, курьер может вернуть заявку в общий список. */}
          {allowed.release && (
            <button type="button" className="btn-soft" disabled={busy} onClick={() => openSheet("release")}>
              {appText("Не смогу везти", "Илтә алмайым")}
            </button>
          )}
          {canFinishReturn && (
            <button
              type="button"
              className="btn-primary"
              onClick={() =>
                run(
                  () => parcelReturnDone(parcel.id),
                  appText("Возврат закрыт", "Кире ҡайтарыу ябылды")
                )
              }
              disabled={busy}
            >
              {appText("Вернул отправителю", "Ебәреүсегә ҡайтарҙым")}
            </button>
          )}
        </div>
      )}

      {/* Обе стороны: спор */}
      {allowed.dispute && !sheet && (
        <button
          type="button"
          className="link-btn"
          style={{ marginTop: 8 }}
          disabled={busy}
          onClick={() => openSheet("dispute")}
        >
          <IconFlag size={14} /> {appText("Открыть спор", "Бәхәс асыу")}
        </button>
      )}

      {/* Не смогу везти — посылка возвращается в общий список */}
      {sheet === "release" && (
        <div className="act-card act-card--warn">
          <div className="act-card__title">
            <IconWarn size={18} /> {appText("Не смогу везти", "Илтә алмайым")}
          </div>
          <p className="act-card__text">
            {appText(
              "Заявка вернётся в общий список, её возьмёт другой курьер. Отправитель увидит причину — напиши её, чтобы он не гадал.",
              "Заявка дөйөм исемлеккә ҡайта, уны башҡа курьер ала. Ебәреүсе сәбәпте күрә — уны яҙ, юҡһа ул уйлап ултырасаҡ."
            )}
          </p>
          <label className="field">
            <input
              className="field__input"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={200}
              placeholder={appText("«Замело дорогу на Баймак»", "«Баймаҡҡа юлды ҡар баҫҡан»")}
            />
          </label>
          <div className="act-card__actions" style={{ marginTop: 10 }}>
            <button
              type="button"
              className="btn-primary"
              disabled={busy}
              onClick={() =>
                run(
                  () => releaseParcel(parcel.id, reason),
                  appText("Сняли с заявки", "Заявканан алындың")
                )
              }
            >
              {appText("Снять с себя", "Үҙемдән алыу")}
            </button>
            <button type="button" className="btn-ghost" onClick={closeSheet} disabled={busy}>
              {appText("Всё-таки повезу", "Барыбер илтәм")}
            </button>
          </div>
        </div>
      )}

      {/* Никого нет дома — посылка остаётся у курьера */}
      {sheet === "failed" && (
        <div className="act-card act-card--warn">
          <div className="act-card__title">
            <IconWarn size={18} /> {appText("Никого нет дома", "Өйҙә бер кем юҡ")}
          </div>
          <p className="act-card__text">
            {appText(
              "Посылка останется у тебя — попробуешь вручить ещё раз. Отправитель увидит причину.",
              "Аҫылма һиндә ҡала — тағы тапшырып ҡарарһың. Ебәреүсе сәбәпте күрәсәк."
            )}
          </p>
          <label className="field">
            <input
              className="field__input"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={200}
              placeholder={appText("«Никто не открыл, звонил трижды»", "«Асмайҙар, өс тапҡыр шылтыраттым»")}
            />
          </label>
          <div className="act-card__actions" style={{ marginTop: 10 }}>
            <button
              type="button"
              className="btn-primary"
              onClick={() =>
                run(
                  () => parcelAttemptFailed(parcel.id, reason.trim()),
                  appText("Отметили попытку", "Тырышыу билдәләнде")
                )
              }
              disabled={busy}
            >
              {busy ? appText("Отмечаем…", "Билдәләйбеҙ…") : appText("Отметить", "Билдәләү")}
            </button>
            <button type="button" className="btn-ghost" disabled={busy} onClick={closeSheet}>
              {appText("Отмена", "Баш тартыу")}
            </button>
          </div>
        </div>
      )}

      {/* Возврат отправителю */}
      {sheet === "return" && (
        <div className="act-card act-card--warn">
          <div className="act-card__title">
            <IconArrow size={18} /> {appText("Везу обратно", "Кире алып барам")}
          </div>
          <p className="act-card__text">
            {(() => {
              // Курьер, который зря съездил, должен видеть, что дорога ему оплачена: иначе
              // возврат читается как «полдня и бензин впустую», и в село он больше не поедет.
              const дорога = Math.round((parcel.return_fee_parts?.total_kop ?? 0) / 100);
              // Заезды по просьбе отправителя называем отдельно: курьер должен видеть, что
              // вторая поездка оплачена, иначе он читает просьбу как «съезди по-человечески».
              const заезды = (parcel.return_fee_parts?.redeliver_kop ?? 0) > 0;
              const заЧтоRu = заезды ? "за дорогу, повторные заезды и ожидание" : "за дорогу и ожидание";
              const заЧтоBa = заезды ? "юл, ҡабат инеүҙәр һәм көтөү өсөн" : "юл һәм көтөү өсөн";
              return дорога > 0
                ? appText(
                    `Комиссию за возврат мы не берём — услуга не оказана. Ты приезжал и не застал получателя: отправитель вернёт тебе ${дорога} ₽ ${заЧтоRu}. Напиши причину для отправителя.`,
                    `Кире ҡайтарыу өсөн комиссия алмайбыҙ — хеҙмәт күрһәтелмәгән. Һин килдең, әммә алыусыны тапманың: ебәреүсе һиңә ${заЧтоBa} ${дорога} һум ҡайтара. Ебәреүсегә сәбәпте яҙ.`
                  )
                : appText(
                    "Комиссию за возврат мы не берём — услуга не оказана. Напиши причину для отправителя.",
                    "Кире ҡайтарыу өсөн комиссия алмайбыҙ — хеҙмәт күрһәтелмәгән. Ебәреүсегә сәбәпте яҙ."
                  );
            })()}
          </p>
          <label className="field">
            <input
              className="field__input"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={200}
              placeholder={appText("«Получатель отказался»", "«Алыусы баш тартты»")}
            />
          </label>
          <div className="act-card__actions" style={{ marginTop: 10 }}>
            <button
              type="button"
              className="btn-primary"
              onClick={() =>
                run(
                  () => parcelReturnStart(parcel.id, reason.trim()),
                  appText("Возврат начат", "Кире ҡайтарыу башланды")
                )
              }
              disabled={busy}
            >
              {busy ? appText("Отправляем…", "Ебәрәбеҙ…") : appText("Начать возврат", "Кире ҡайтарыуҙы башлау")}
            </button>
            <button type="button" className="btn-ghost" onClick={closeSheet} disabled={busy}>
              {appText("Отмена", "Баш тартыу")}
            </button>
          </div>
        </div>
      )}

      {/* Спор по доставке */}
      {sheet === "dispute" && (
        <div className="act-card">
          <div className="act-card__title">
            <IconFlag size={18} /> {appText("Спор по доставке", "Илтеү буйынса бәхәс")}
          </div>
          <p className="act-card__text">
            {appText(
              "Вторая сторона объяснится, решение придёт с причиной — это разбор, а не жалоба в пустоту.",
              "Икенсе яҡ аңлатма бирер, ҡарар сәбәбе менән килер — был бушлыҡҡа зарланыу түгел."
            )}
          </p>
          <div className="chips">
            {DISPUTE_TYPES.map((t) => (
              <button
                key={t.key}
                type="button"
                className={"chip" + (dtype === t.key ? " chip--on" : "")}
                onClick={() => setDtype(t.key)}
              >
                {appText(t.ru, t.ba)}
              </button>
            ))}
          </div>
          <label className="field" style={{ marginTop: 10 }}>
            <textarea
              className="field__area"
              rows={3}
              maxLength={1000}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder={appText("Что случилось — спокойно и по делу", "Нимә булды — тыныс һәм эш буйынса")}
            />
          </label>

          {/* От чего будут считать. Без объявленной ценности разбор упирается
              в «она стоила дорого» против «она ничего не стоила» — и решать
              приходится вслепую. Говорим об этом до того, как спор открыт. */}
          <p className="act-card__text" style={{ marginTop: 6 }}>
            {(parcel.declared_value_kop ?? 0) > 0
              ? appText(
                  `Ориентир при споре — объявленная ценность: ${Math.round((parcel.declared_value_kop ?? 0) / 100)} ₽.`,
                  `Бәхәстә ориентир — иғлан ителгән хаҡ: ${Math.round((parcel.declared_value_kop ?? 0) / 100)} һум.`
                )
              : appText(
                  "Ценность не объявлена — решаем по договорённости между своими.",
                  "Хаҡ иғлан ителмәгән — үҙ-ара килешеү буйынса хәл итәбеҙ."
                )}
          </p>
          <div className="act-card__actions" style={{ marginTop: 10 }}>
            <button
              type="button"
              className="btn-primary"
              onClick={() =>
                run(
                  () => parcelDispute(parcel.id, { reason: reason.trim(), type: dtype }),
                  appText("Спор открыт — смотри в «Справедливости»", "Бәхәс асылды — «Ғәҙеллек»тә ҡара"),
                  (created) => {
                    const incidentId = created.id ?? created.incident_id;
                    setIncidentHref(incidentId ? `/incidents/${incidentId}` : "/fairness");
                  }
                )
              }
              disabled={busy || !reason.trim()}
            >
              {busy ? appText("Открываем…", "Асабыҙ…") : appText("Открыть спор", "Бәхәс асыу")}
            </button>
            <button type="button" className="btn-ghost" onClick={closeSheet} disabled={busy}>
              {appText("Отмена", "Баш тартыу")}
            </button>
          </div>
        </div>
      )}

      {note && <p className="demand__quiet">{note}</p>}
      {incidentHref && (
        <Link className="link-btn" to={incidentHref}>
          <IconFlag size={14} /> {appText("Открыть разбор", "Бәхәсте асыу")}
        </Link>
      )}
    </>
  );
}
