// ================================================================
//  Material 3 AlertDialog — как в приложении: карточка 28 по центру над затемнением,
//  заголовок 24 Bold, текст 14 muted, кнопки-текст справа внизу. Подтверждение красное
//  или зелёное — по смыслу действия, «отмена» всегда зелёная. Янтарное — «Позвать помощь»
//  (Android RoadsideHelp.kt: CanonWarn — не тревога, но и не обычное действие).
// ================================================================
import { useCallback, useEffect, useRef, type CSSProperties, type ReactNode } from "react";

export type AlertTone = "danger" | "green" | "warn";

export default function AlertDialog({
  title,
  text,
  descriptionId,
  modal = false,
  panelClassName,
  panelStyle,
  children,
  confirm,
  dismiss,
  onClose,
}: {
  title: string;
  text?: string;
  descriptionId?: string;
  /** Keep keyboard focus and background actions inside a native modal until it closes. */
  modal?: boolean;
  panelClassName?: string;
  panelStyle?: CSSProperties;
  children?: ReactNode;
  confirm?: { label: string; tone?: AlertTone; onClick: () => void; disabled?: boolean; busy?: boolean };
  dismiss?: { label: string; onClick: () => void; disabled?: boolean; tone?: "green" | "muted" };
  /** Тап по затемнению и Esc. */
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const dismissDisabled = confirm?.busy === true || dismiss?.disabled === true;
  const requestClose = useCallback(() => {
    if (!dismissDisabled) onClose();
  }, [dismissDisabled, onClose]);
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const opener = document.activeElement;
    dialog.showModal();
    return () => {
      dialog.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, [modal]);
  useEffect(() => {
    if (modal) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") requestClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [modal, requestClose]);

  const semantics = { role: "alertdialog", "aria-modal": true, "aria-label": title,
    "aria-describedby": text ? descriptionId : undefined } as const;
  const panel = (
      <div className={panelClassName ? `adlg ${panelClassName}` : "adlg"} style={panelStyle} {...(modal ? {} : semantics)} onClick={(e) => e.stopPropagation()}>
        <h2 className="adlg__title">{title}</h2>
        {text && <p className="adlg__text" id={descriptionId}>{text}</p>}
        {children}
        {(confirm || dismiss) && (
          <div className="adlg__actions">
            {dismiss && (
              <button type="button" className={"adlg__btn adlg__btn--" + (dismiss.tone ?? "green")} onClick={dismiss.onClick} disabled={dismissDisabled}>
                {dismiss.label}
              </button>
            )}
            {confirm && (
              <button
                type="button"
                className={"adlg__btn adlg__btn--" + (confirm.tone ?? "green")}
                onClick={confirm.onClick}
                disabled={confirm.disabled || confirm.busy}
              >
                {confirm.busy ? <span className="spinner spinner--sm" aria-hidden /> : confirm.label}
              </button>
            )}
          </div>
        )}
      </div>
  );

  return modal ? (
    <dialog ref={dialogRef} className="adlg-backdrop adlg-backdrop--native" {...semantics}
      onCancel={event => { event.preventDefault(); requestClose(); }} onClick={requestClose}>
      {panel}
    </dialog>
  ) : <div className="adlg-backdrop" onClick={requestClose} role="presentation">{panel}</div>;
}
