import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useLang } from "../i18n/lang";
import type { PaymentMethod } from "../api/instant";
import { useTaxiPaymentChange } from "../utils/useTaxiPaymentChange";
import {
  PAY_METHODS_OPEN,
  PAY_METHODS_SOON,
  rememberedPayMethod,
  rememberPayMethod,
} from "../components/PayMethodPicker";
import { IconCheck, IconReceipt, IconWallet } from "../components/Icons";
import { track } from "../analytics";
import { SubHeader } from "./ConsentsScreen";
import { useActiveTaxiOrder } from "../navSignals";

const SUBTITLES: Record<PaymentMethod, [string, string]> = {
  cash: ["Отдашь деньги водителю в конце поездки", "Сәфәр аҙағында аҡсаны йөрөтөүсегә бирәһең"],
  sbp: ["Переведёшь на телефон водителя", "Йөрөтөүсенең телефонына күсерәһең"],
  negotiate: ["Обсудишь с водителем", "Йөрөтөүсе менән һөйләшерһең"],
};

const SOON_SUBTITLES: Record<string, [string, string]> = {
  card: ["Спишем с карты автоматически", "Картанан автоматик рәүештә алабыҙ"],
  corporate: ["Поездки за счёт компании", "Компания иҫәбенә сәфәрҙәр"],
};

export default function PaymentMethodsScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const activeOrder = useActiveTaxiOrder();
  const requestedOrderId = Number(search.get("orderId"));
  const queryOrderId = Number.isSafeInteger(requestedOrderId) && requestedOrderId > 0 ? requestedOrderId : 0;
  const orderId = queryOrderId || activeOrder?.id || 0;
  const payment = useTaxiPaymentChange(orderId, activeOrder?.id === orderId ? activeOrder : null);
  const [localMethod, setLocalMethod] = useState<PaymentMethod>(rememberedPayMethod);
  const [wanted, setWanted] = useState<string | null>(null);
  const current = orderId ? payment.current : localMethod;

  async function choose(method: PaymentMethod) {
    if (!payment.canApply()) return;
    if (orderId && (!await payment.choose(method) || !payment.canApply())) return;
    rememberPayMethod(method);
    setLocalMethod(method);
  }

  function requestSoon(code: string) {
    setWanted(code);
    track(code === "card" ? "pay_wanted_card" : "pay_wanted_corporate");
  }

  return (
    <>
      <SubHeader title={appText("Способы оплаты", "Түләү ысулдары")} onBack={() => navigate(-1)} />

      <div className="pay-methods-hero" aria-hidden>
        <span className="pay-methods-hero__coin" />
        <span className="pay-methods-hero__wallet"><IconWallet size={56} /></span>
        <span className="pay-methods-hero__card"><IconReceipt size={34} /></span>
      </div>

      <section className="pay-methods-section">
        <h2>{appText("Как рассчитаетесь", "Нисек иҫәпләшәһегеҙ")}</h2>
        <div className="pay-methods-card">
          {PAY_METHODS_OPEN.map((method) => {
            const selected = current === method.code;
            const loading = payment.sending === method.code;
            const subtitle = SUBTITLES[method.code];
            return (
              <button
                key={method.code}
                type="button"
                className={"pay-method-row" + (selected ? " is-selected" : "")}
                disabled={payment.sending !== null || payment.uncertain}
                onClick={() => choose(method.code)}
                aria-pressed={selected}
              >
                <span className="pay-method-row__icon" aria-hidden><IconWallet size={28} /></span>
                <span className="pay-method-row__main">
                  <strong>{appText(method.ru, method.ba)}</strong>
                  <small>{appText(subtitle[0], subtitle[1])}</small>
                </span>
                <span className={"pay-method-row__check" + (selected && !loading ? " is-checked" : "")}>
                  {loading ? <span className="mini-spinner" /> : selected ? <IconCheck size={18} /> : null}
                </span>
              </button>
            );
          })}
        </div>
      </section>

      {(payment.uncertain || payment.rejected) && (
        <section className="pay-method-failed" role="alert">
          <div>
            <strong>
              {payment.uncertain
                ? appText("Не удалось подтвердить изменение", "Үҙгәреште раҫлап булманы")
                : appText("Не получилось изменить способ оплаты", "Түләү ысулын үҙгәртеп булманы")}
            </strong>
            <p>
              {payment.uncertain
                ? appText(
                    "Способ оплаты мог измениться. Проверь заказ.",
                    "Түләү ысулы үҙгәргән булыуы мөмкин. Заказды тикшер."
                  )
                : payment.message ?? appText("Выбери способ оплаты ещё раз.", "Түләү ысулын тағы бер тапҡыр һайла.")}
            </p>
          </div>
        </section>
      )}
      {payment.uncertain && (
        <button type="button" className="btn-primary trip-btn" disabled={payment.checking} onClick={() => void payment.verify()}>
          {payment.checking
            ? appText("Проверяем заказ…", "Заказды тикшерәбеҙ…")
            : appText("Проверить способ оплаты", "Түләү ысулын тикшерергә")}
        </button>
      )}

      {current === "sbp" && (
        <p className="pay-method-note">
          {orderId
            ? appText(
                "Номер водителя — в карточке поездки, кнопка «Позвонить».",
                "Йөрөтөүсенең номеры — сәфәр карточкаһында, «Шылтыратырға» төймәһе."
              )
            : appText(
                "Номер для перевода появится, когда водитель примет заказ.",
                "Күсереү өсөн номер йөрөтөүсе заказды алғас күренәсәк."
              )}
        </p>
      )}

      <section className="pay-methods-section">
        <h2>{appText("Скоро", "Тиҙҙән")}</h2>
        <div className="pay-methods-card">
          {PAY_METHODS_SOON.map((method) => {
            const subtitle = SOON_SUBTITLES[method.code];
            return (
              <button
                key={method.code}
                type="button"
                className="pay-method-row pay-method-row--soon"
                onClick={() => requestSoon(method.code)}
              >
                <span className="pay-method-row__icon" aria-hidden><IconReceipt size={28} /></span>
                <span className="pay-method-row__main">
                  <strong>{appText(method.ru, method.ba)}</strong>
                  <small>{appText(subtitle[0], subtitle[1])}</small>
                </span>
                <span className="badge badge--muted">{appText("скоро", "тиҙҙән")}</span>
              </button>
            );
          })}
        </div>
      </section>

      {wanted && (
        <p className="pay-method-note pay-method-note--success" role="status">
          {appText(
            "Записали. Сообщим, как только заработает — таких просьб мы считаем.",
            "Яҙып ҡуйҙыҡ. Эшләй башлаһа, хәбәр итәбеҙ — бындай һорауҙарҙы иҫәпләйбеҙ."
          )}
        </p>
      )}

      <section className="pay-method-info">
        <h2>{appText("Почему платим напрямую", "Ниңә тура түләйбеҙ")}</h2>
        <p>
          {appText(
            "Юлдаш не берёт деньги за поездку и не удерживает комиссию с этой суммы: пассажир рассчитывается с водителем сам. Приложение лишь записывает, о чём договорились, — чтобы на высадке не спорить.",
            "Юлдаш сәфәр өсөн аҡса алмай һәм был сумманан комиссия тотмай: пассажир йөрөтөүсе менән үҙе иҫәпләшә. Ҡушымта тик нимә тураһында килешеүҙе яҙып ҡуя — төшкәндә бәхәсләшмәҫ өсөн."
          )}
        </p>
      </section>
    </>
  );
}
