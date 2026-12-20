// ================================================================
//  «Что-то не так с ценой?» — жалоба на цену.
//  Зеркало Android (InstantOrderScreen.kt, TaxiPriceComplaintButton)
//  + backend instant.py: POST /instant/price-complaint.
//
//  Зачем это вообще. Человек, которому цена показалась несправедливой,
//  либо уходит молча, либо ругается с водителем — и то и другое мы
//  не видим. Кнопка превращает это в данные: на какой сумме люди
//  отваливаются и какую строку счёта не понимают.
//
//  Заказ необязателен: жалуются чаще на ОЦЕНКУ до поездки, чем на
//  завершённую. Координат в жалобе нет и быть не должно — уходят
//  только строки счёта, как их видел человек.
//
//  В вебе кнопки не было: жалоба уходила в никуда, то есть никуда
//  и не уходила (сверка с Android, 2026-08-30).
// ================================================================
import { useRef, useState } from "react";
import { useLang } from "../i18n/lang";
import { sendPriceComplaint } from "../api/instant";
import { useSheetExit } from "./useSheetExit";

/**
 * Причины закрытым списком. Свободный текст в поле причины никто не прочитает,
 * а «дорого для такого расстояния» — это уже данные, по которым меняют тариф.
 */
const REASONS: { code: string; ru: string; ba: string }[] = [
  { code: "expensive_for_distance", ru: "Дорого для такого расстояния", ba: "Был ара өсөн ҡиммәт" },
  { code: "was_cheaper", ru: "Было дешевле минуту назад", ba: "Бер минут элек арзаныраҡ ине" },
  { code: "line_unclear", ru: "Не понимаю строку в счёте", ba: "Иҫәптәге юлды аңламайым" },
  { code: "other", ru: "Другое", ba: "Башҡа" },
];

export default function PriceComplaint({
  price,
  breakdown,
  orderId,
  kind = "taxi",
}: {
  /** Сумма, которую человек видел на экране. Именно она, а не пересчитанная нами. */
  price: number;
  /** Строки счёта глазами человека: поездка, подача, опции, погода. */
  breakdown?: Record<string, number | string>;
  orderId?: number | null;
  kind?: "taxi" | "courier";
}) {
  const { appText } = useLang();
  const [open, setOpen] = useState(false);
  const [comment, setComment] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);

  const [sendFailed, setSendFailed] = useState(false);
  const sending = useRef(false);

  async function send(reason: string): Promise<boolean> {
    if (sending.current) return false;
    sending.current = true;
    setBusy(true);
    setSendFailed(false);
    try {
      const result = await sendPriceComplaint({
        order_id: orderId ?? null,
        kind,
        price,
        reason,
        comment,
        breakdown: breakdown ?? {},
      }).catch(() => null);
      if (result?.ok === true) {
        setSent(true);
        return true;
      }
      setSendFailed(true);
      return false;
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  return (
    <>
      {/* Отправили — благодарим и убираем кнопку. Второй раз жаловаться на ту же цену незачем. */}
      {sent ? (
        <div className="act-card act-card--mint">
          <p className="act-card__text" style={{ margin: 0 }}>
            {appText("Спасибо. Посмотрим и ответим", "Рәхмәт. Ҡарап сығып яуап бирербеҙ")}
          </p>
        </div>
      ) : (
        // Под открытой шторкой кнопка остаётся на месте: шторка уйдёт — фокус вернётся на неё (useSheetExit).
        <button type="button" className="link-btn link-btn--quiet" onClick={() => setOpen(true)}>
          {appText("Что-то не так с ценой?", "Хаҡ менән нимәлер дөрөҫ түгелме?")}
        </button>
      )}
      {open && (
        <PriceComplaintSheet
          busy={busy}
          error={sendFailed ? appText(
            "Не удалось подтвердить отправку жалобы. Попробуй ещё раз.",
            "Ялыуҙың ебәрелеүен раҫлап булманы. Тағы бер тапҡыр һынап ҡара.",
          ) : undefined}
          comment={comment}
          onComment={setComment}
          onSend={send}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

/**
 * Нижняя шторка с причинами жалобы. Причина, «Закрыть» и тап по затемнению уводят её вниз
 * (useSheetExit); `onClose` убирает шторку со страницы, когда она ушла. Отправка во время ухода
 * не идёт: причины заперты.
 */
export function PriceComplaintSheet({
  busy,
  error,
  comment,
  onComment,
  onSend,
  onClose,
}: {
  busy: boolean;
  error?: string;
  comment: string;
  onComment: (value: string) => void;
  /** Возвращает true только после подтверждённого сохранения. */
  onSend: (reason: string) => Promise<boolean>;
  /** Шторка уже уехала — убери её со страницы. */
  onClose: () => void;
}) {
  const { appText } = useLang();
  const sheetRef = useRef<HTMLDivElement>(null);
  const exit = useSheetExit(onClose, sheetRef, { canClose: () => !busy });

  function pick(reason: string) {
    if (exit.leaving || busy) return;
    void onSend(reason).then(saved => { if (saved) exit.close(); });
  }

  return exit.portal(
    <div className={exit.backdropClass} onClick={() => { if (!busy) exit.close(); }}>
      <div
        ref={sheetRef}
        className="sheet"
        {...exit.dialogProps}
        aria-labelledby={exit.titleId}
        onClick={(e) => e.stopPropagation()}
        onAnimationEnd={exit.onAnimationEnd}
      >
        <h2 className="sheet__title" id={exit.titleId}>
          {appText("Что не так с ценой?", "Хаҡта нимә дөрөҫ түгел?")}
        </h2>
        {REASONS.map((r) => (
          <button
            key={r.code}
            type="button"
            className="btn-soft"
            style={{ width: "100%", marginBottom: 8 }}
            disabled={busy || exit.leaving}
            onClick={() => pick(r.code)}
          >
            {appText(r.ru, r.ba)}
          </button>
        ))}
        <label className="field">
          <input
            className="field__input"
            value={comment}
            disabled={busy}
            onChange={(e) => onComment(e.target.value.slice(0, 300))}
            placeholder={appText("Можно словами (необязательно)", "Һүҙ менән дә була (мотлаҡ түгел)")}
            maxLength={300}
          />
        </label>
        {error && <p role="alert" className="auth__error">{error}</p>}
        <button type="button" className="btn-ghost sheet__dismiss" onClick={exit.close} disabled={busy}>
          {appText("Закрыть", "Ябыу")}
        </button>
      </div>
    </div>
  );
}
