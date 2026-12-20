// ================================================================
//  💳 Перевод по СБП: номер, банк, получатель + кнопка «Оплатить в Сбербанке».
//  Зеркало Android SbpTransferSheet / SberPayBlock.
//
//  QR из приложения здесь не повторяем намеренно: человек и так с телефона,
//  сканировать собственный экран нечем. Вместо этого — прямая ссылка, которая
//  открывает Сбербанк с уже подставленным номером; не сработала (десктоп,
//  другой банк) — рядом номер и пошаговая инструкция.
// ================================================================
import { useLayoutEffect, useRef, useState } from "react";
import { useLang } from "../i18n/lang";
import { IconCheck, IconCopy } from "./Icons";

/** Ссылка «перевод по номеру» в Сбербанк-онлайн. Только цифры — так её ждёт банк. */
export function sberPayLink(phone: string): string {
  return `https://www.sberbank.com/sms/pbpn?requisiteNumber=${phone.replace(/\D/g, "")}`;
}

export default function SbpPay({
  phone,
  bank,
  name,
  amountRub,
  canAct,
}: {
  phone: string;
  bank?: string;
  name?: string;
  amountRub?: number;
  /** The receipt may have been replaced by another booking or login. */
  canAct?: () => boolean;
}) {
  const { appText } = useLang();
  const [copied, setCopied] = useState(false);
  const activeCopy = useRef<{ phone: string; attempt: number; timer?: number } | null>(null);

  useLayoutEffect(() => {
    const current: NonNullable<typeof activeCopy.current> = { phone, attempt: 0 };
    activeCopy.current = current;
    setCopied(false);
    return () => {
      activeCopy.current = null;
      window.clearTimeout(current.timer);
    };
  }, [phone]);

  if (!phone) {
    return (
      <p className="sbp-pay__note">
        {appText("Реквизиты уточняются — напиши в поддержку.", "Реквизиттар асыҡлана — ярҙамға яҙ.")}
      </p>
    );
  }

  const showCopied = copied && activeCopy.current?.phone === phone;

  async function copy() {
    const current = activeCopy.current;
    if (!current || current.phone !== phone || canAct?.() === false) return;
    const attempt = ++current.attempt;
    try {
      await navigator.clipboard.writeText(phone);
      if (activeCopy.current !== current || current.attempt !== attempt || canAct?.() === false) return;
      setCopied(true);
      window.clearTimeout(current.timer);
      const timer = window.setTimeout(() => {
        if (activeCopy.current !== current || current.timer !== timer) return;
        current.timer = undefined;
        setCopied(false);
      }, 1600);
      current.timer = timer;
    } catch {
      /* буфер недоступен — номер на экране, наберут руками */
    }
  }

  return (
    <div className="sbp-pay">
      {amountRub != null && <div className="pay-sbp__amount">{amountRub.toLocaleString("ru-RU")} ₽</div>}

      <div className="pay-sbp__row">
        <div>
          <div className="pay-sbp__label">{appText("Номер (СБП)", "Номер (СБП)")}</div>
          <div className="pay-sbp__value">{phone}</div>
        </div>
        <button type="button" className="btn-soft" onClick={copy}>
          {showCopied ? <IconCheck size={18} /> : <IconCopy size={18} />}
          {showCopied ? appText("Скопировано", "Күсерелде") : appText("Копировать", "Күсереү")}
        </button>
      </div>

      {bank && (
        <div className="pay-sbp__row">
          <div>
            <div className="pay-sbp__label">{appText("Банк получателя", "Алыусы банкы")}</div>
            <div className="pay-sbp__value">{bank}</div>
          </div>
        </div>
      )}

      {name && (
        <div className="pay-sbp__row">
          <div>
            <div className="pay-sbp__label">{appText("Получатель · СБП", "Алыусы · СБП")}</div>
            <div className="pay-sbp__value">{name}</div>
          </div>
        </div>
      )}

      <a className="btn-primary sbp-pay__go" href={sberPayLink(phone)} target="_blank" rel="noreferrer"
        onClick={event => { if (canAct?.() === false) event.preventDefault(); }}>
        {appText("Оплатить в Сбербанке", "Сбербанкта түләү")}
      </a>

      <p className="sbp-pay__note">
        {appText(
          `Другой банк: открой его → Переводы → По номеру телефона (СБП) → ${bank || "банк получателя"} → вставь номер${
            amountRub != null ? ` и сумму ${amountRub} ₽` : ""
          }.`,
          `Башҡа банк: ас → Күсереүҙәр → Телефон номеры буйынса (СБП) → ${bank || "алыусы банкы"} → номерҙы${
            amountRub != null ? ` һәм ${amountRub} ₽ сумманы` : ""
          } индер.`
        )}
      </p>
    </div>
  );
}
