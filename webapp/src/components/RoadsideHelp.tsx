// ================================================================
//  «Застрял на трассе» — помощь мягче красной кнопки SOS.
//  Зеркало Android RoadsideHelp.kt (надпись кнопки — как в приложении: «Застрял на трассе» /
//  «Юлда ҡалдым», тем же словом, что в подсказке «Поездку отменили в пути»).
//
//  Разница с SOS: там человек в опасности и зовёт всех сразу, тут —
//  машина не едет, и нужны координаты близким плюс запись у поддержки.
//  Зимой между сёлами это самая частая беда, и отправлять её через
//  «SOS» люди стесняются: кнопка выглядит слишком громкой.
//
//  В вебе кнопки не было ни у попутки, ни у такси, ни у доставки —
//  хотя сервер принимал сигнал от всех трёх (сверка с Android,
//  2026-08-30).
//
//  Числа в ответе честные. Экран, который писал «близкие получили
//  твои координаты» всегда, врал тому, кто доверенных не добавлял:
//  человек на морозе читал это и переставал звонить сам.
//
//  Перед отправкой — окно «Позвать помощь?», как в Android (паритет 16.10.2026): раньше
//  сигнал уходил с первого касания, и случайный тап в кармане поднимал дежурного.
// ================================================================
import { useLayoutEffect, useRef, useState } from "react";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import {
  roadsideHelpBooking,
  roadsideHelpOrder,
  roadsideHelpParcel,
  type RoadsideResult,
} from "../api/safety";
import { IconWarn } from "./Icons";
import { track } from "../analytics";
import AlertDialog from "./AlertDialog";

type Where = { kind: "booking" | "order" | "parcel"; id: number };

const sendRoadsideHelp = {
  booking: roadsideHelpBooking,
  order: roadsideHelpOrder,
  parcel: roadsideHelpParcel,
};

/**
 * Кнопка «застряли». Координаты берём, если браузер даёт: без них сигнал всё равно
 * уходит — сигнал без места лучше, чем ничего.
 */
export default function RoadsideHelp({ target }: { target: Where }) {
  const { appText } = useLang();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  /** Открыто окно «Позвать помощь?». */
  const [confirm, setConfirm] = useState<object | null>(null);
  const confirmation = useRef<object | null>(null);
  const generation = getSessionGeneration();
  const targetKey = `${target.kind}:${target.id}`;
  const flight = useRef<object | null>(null);
  const scope = useRef({ generation, targetKey, version: 0, epoch: 0, mounted: false });
  if (scope.current.generation !== generation || scope.current.targetKey !== targetKey) {
    scope.current.epoch++;
    scope.current.version++;
    confirmation.current = null;
    flight.current = null;
  }
  scope.current.generation = generation;
  scope.current.targetKey = targetKey;
  const renderVersion = scope.current.version;
  useLayoutEffect(() => {
    scope.current.mounted = true;
    setBusy(false); setNote(""); setConfirm(null);
    return () => {
      scope.current.mounted = false;
      scope.current.epoch++;
      confirmation.current = null;
      flight.current = null;
    };
  }, [generation, targetKey]);

  /** 429 — не «нет связи», а «слишком часто»: связь есть, сервер просит подождать. Срочное — 112 и близкие. */
  const tooOften = () => appText(
    "Слишком часто — подожди минуту и нажми снова. Если срочно, позвони близким или 112.",
    "Артыҡ йыш — бер минут көт һәм ҡабат баҫ. Ашығыс булһа, яҡындарыңа йәки 112-гә шылтырат." // DRAFT
  );

  function describe(r: RoadsideResult): string {
    if (target.kind === "order") {
      const saved = appText("Сигнал сохранён в Юлдаш.", "Сигнал Юлдашта һаҡланды.");
      if (!r.delivery_unconfirmed && r.contacts_total === 0) {
        return saved + " " + appText(
          "В приложении нет номеров близких.", "Юлдашта яҡындарыңдың телефон номерҙары юҡ.",
        );
      }
      const prepared = r.contacts_notified;
      const parts = [saved];
      if (!r.delivery_unconfirmed && typeof prepared === "number" && Number.isSafeInteger(prepared) && prepared > 0) {
        parts.push(appText(
          `Сообщений близким подготовлено: ${prepared}.`, `Яҡындарға әҙерләнгән хәбәрҙәр: ${prepared}.`,
        ));
      }
      parts.push(appText("Доставка сообщений не подтверждена.", "Хәбәрҙәрҙең барып етеүе раҫланманы."));
      return parts.join(" ");
    }
    if (r.delivery_unconfirmed) {
      return appText(
        r.hint_ru || "Сигнал сохранён в Юлдаш. Доставка сообщений не подтверждена. Позвони близким или 112.",
        r.hint_ba || r.hint_ru || "Сигнал Юлдашта һаҡланды. Хәбәрҙәрҙең барып етеүе раҫланманы. Яҡындарыңа йәки 112-гә шылтырат."
      );
    }
    if (r.contacts_total === 0) {
      return appText(
        "Сигнал сохранён в Юлдаш. Близких у тебя в приложении нет — добавь их в «Доверенных», чтобы в следующий раз им ушло сообщение.",
        "Сигнал Юлдашта һаҡланды. Ҡәҙерлеләрең өҫтәлмәгән — киләһе юлы хәбәр китһен өсөн уларҙы «Ышаныслы кешеләр»гә өҫтә."
      );
    }
    if (r.contacts_notified === 0) {
      return appText(
        "Сигнал сохранён в Юлдаш. Сообщение близким сейчас не уходит — позвони им сам.",
        "Сигнал Юлдашта һаҡланды. Хәбәр ҡәҙерлеләргә китмәй — уларға үҙең шылтырат."
      );
    }
    return appText(
      `Сигнал сохранён в Юлдаш. Сообщений близким подготовлено: ${r.contacts_notified}. Доставка не подтверждена. Если можешь, позвони им и 112 сам.`,
      `Сигнал Юлдашта һаҡланды. Яҡындарға әҙерләнгән хәбәрҙәр: ${r.contacts_notified}. Барып етеүе раҫланманы. Мөмкин булһа, уларға һәм 112-гә үҙең шылтырат.`
    );
  }

  function isCurrentRender() {
    return scope.current.mounted && renderVersion === scope.current.version && generation === getSessionGeneration();
  }

  function openConfirmation() {
    if (!isCurrentRender() || flight.current) return;
    const opening = {};
    confirmation.current = opening;
    setConfirm(opening);
  }

  function dismissConfirmation() {
    if (confirmation.current !== confirm) return;
    confirmation.current = null;
    setConfirm(null);
  }

  function call() {
    if (!confirm || confirmation.current !== confirm || flight.current || !isCurrentRender()) return;
    const epoch = scope.current.epoch;
    const ticket = {};
    const current = () => flight.current === ticket && scope.current.mounted && scope.current.epoch === epoch
      && scope.current.targetKey === targetKey && generation === getSessionGeneration();
    flight.current = ticket;
    dismissConfirmation();
    setBusy(true);
    setNote("");
    let fix: { lat: number; lng: number; timestamp: number } | null = null;
    let permission: PermissionStatus | null = null;
    let dispatched = false;
    const readWhere = () => {
      if (!current()) throw new ApiError(409, "");
      const point = fix;
      const age = point ? Date.now() - point.timestamp : -1;
      const fresh = point && age >= 0 && age < 60_000
        && permission?.state === "granted"
        ? point : null;
      return { lat: fresh?.lat, lng: fresh?.lng };
    };
    const send = () => {
      if (!current() || dispatched) return;
      dispatched = true;
      const where = readWhere();
      const options = { _generation: generation, readWhere };
      const request = sendRoadsideHelp[target.kind](target.id, where, options);
      request.then(r => {
        if (!current()) return;
        setNote(describe(r));
        try {
          track(target.kind === "parcel" ? "roadside_help_parcel" : "roadside_help");
        } catch {
          // Ошибка аналитики не меняет подтверждённый результат.
        }
      }).catch(error => {
        if (!current()) return;
        if (error instanceof ApiError && error.status === 429) {
          setNote(tooOften());
        } else if (target.kind === "order") {
          setNote(appText(
            "Не удалось подтвердить, что Юлдаш сохранил сигнал. Позвони близким или 112.",
            "Юлдашта сигналдың һаҡланыуын раҫлап булманы. Ҡәҙерлеләреңә йәки 112-гә шылтырат.",
          ));
        } else {
          setNote(target.kind === "parcel"
            ? appText("Сигнал не ушёл — нет связи. Позвони близким или 112.",
              "Сигнал китмәне — бәйләнеш юҡ. Ҡәҙерлеләреңә йәки 112-гә шылтырат.")
            : appText("Не удалось подтвердить отправку. Проверь связь, повтори сигнал или позвони 112 и близким, если можешь.",
              "Ебәреүҙе раҫлап булманы. Бәйләнеште тикшер, сигналды ҡабатла йәки, мөмкин булһа, 112-гә һәм яҡындарыңа шылтырат."));
        }
      }).finally(() => {
        const wasCurrent = current();
        if (flight.current === ticket) flight.current = null;
        if (wasCurrent) setBusy(false);
      });
    };
    try {
      if (navigator.permissions) {
        void navigator.permissions.query({ name: "geolocation" }).then(status => {
          if (current()) permission = status;
        }).catch(() => {});
      }
    } catch { /* A failed permission check leaves the signal available without coordinates. */ }
    try {
      const geolocation = navigator.geolocation;
      if (!geolocation) { send(); return; }
      geolocation.getCurrentPosition(p => {
        if (!current() || dispatched) return;
        const { latitude: lat, longitude: lng } = p.coords;
        if (Number.isFinite(p.timestamp) && Number.isFinite(lat) && Math.abs(lat) <= 90 &&
            Number.isFinite(lng) && Math.abs(lng) <= 180) {
          fix = { lat, lng, timestamp: p.timestamp };
        }
        send();
      }, send, { timeout: 8000 });
    } catch {
      send();
    }
  }

  return (
    <>
      <button type="button" className="btn-soft trip-btn trip-btn--warn" onClick={openConfirmation} disabled={busy}>
        <IconWarn size={18} /> {target.kind === "order"
          ? appText("Застряли на трассе", "Юлда ҡалдыҡ")
          : appText("Застрял на трассе", "Юлда ҡалдым")}
      </button>
      {/* Текст окна — из Android RoadsideHelp.kt, кроме одного слова: там «Кому из близких ушло
          SMS — покажем сразу после». SMS на проде выключены, поэтому здесь «сообщение» — то же
          слово, что в ответе после отправки («Близким отправлено: N»). */}
      {confirm !== null && confirm === confirmation.current && (
        <AlertDialog
          title={appText("Позвать помощь?", "Ярҙам саҡырырғамы?")}
          text={appText(
            "Отправим сигнал в Юлдаш. Если место доступно, приложим его. Если угрожает опасность — звони 112.",
            "Юлдашҡа сигнал ебәрәбеҙ. Урын билдәле булһа, уны ла өҫтәйбеҙ. Хәүеф янаһа — 112-гә шылтырат."
          )}
          onClose={dismissConfirmation}
          confirm={{ label: appText("Позвать помощь", "Ярҙам саҡырыу"), tone: "warn", onClick: call }}
          dismiss={{ label: appText("Отмена", "Кире алыу"), tone: "muted", onClick: dismissConfirmation }}
        />
      )}
      {note && (
        <div className="notice" role="status">
          {note}
        </div>
      )}
    </>
  );
}
