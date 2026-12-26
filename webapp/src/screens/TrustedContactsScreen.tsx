// ================================================================
//  «Доверенные контакты» — близкие, которым можно показать статус поездки.
//  SMS не обещаем: на проде канал выключен. Тексты — как Android
//  (AccessibilityScreens.kt, TrustedContactsContent).
//  Список, добавление и удаление связаны с текущим подтверждённым аккаунтом.
//  RequireAuth. Все состояния, двуязычно, мягкая деградация.
// ================================================================
import { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getAccountSession, getSessionGeneration, isAccountSession } from "../api/client";
import { useAuth } from "../auth/AuthProvider";
import { subscribeSessionChanges } from "../utils/sessionCredentials";
import {
  addTrustedContact,
  deleteTrustedContact,
  fetchTrustedContacts,
  type TrustedContact,
} from "../api/family";
import { LoadingList, ErrorState } from "../components/States";
import { SubHeader } from "./ConsentsScreen";
import { IconTrash, IconCheck, IconShield, IconUsers } from "../components/Icons";

type Status = "loading" | "error" | "ready";
type ContactForm = { name: string; phone: string; relation: string };
type ContactsView = {
  owner: NonNullable<ReturnType<typeof getAccountSession>>;
  lifetime: AbortController;
  reading: AbortController | null;
  status: Status;
  rows: TrustedContact[];
  removing: Set<number>;
  unconfirmedRows: Set<number>;
  unconfirmedPhones: Set<string>;
  adding: ContactForm | null;
  form: ContactForm;
  needsRead: boolean;
};

const emptyForm: ContactForm = { name: "", phone: "", relation: "" };

function ownContact(value: unknown, userId: number): value is TrustedContact {
  if (!value || typeof value !== "object") return false;
  const row = value as Partial<TrustedContact>;
  return Number.isSafeInteger(row.id) && (row.id ?? 0) > 0 && row.user_id === userId &&
    typeof row.name === "string" && typeof row.phone === "string" &&
    typeof row.relation === "string" && typeof row.notify_by_default === "boolean";
}

export default function TrustedContactsScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();
  const auth = useAuth();
  const userId = auth.status === "authed" ? auth.user?.id : undefined;
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const session = useRef<ContactsView | null>(null);
  const [status, setStatus] = useState<Status>("loading");
  const [contacts, setContacts] = useState<TrustedContact[]>([]);
  const [hidden, setHidden] = useState<ReadonlySet<number>>(() => new Set());
  const [form, setForm] = useState(emptyForm);
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const [readFailed, setReadFailed] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const ownsScreen = useCallback((view: ContactsView) =>
    session.current === view && !view.lifetime.signal.aborted && isAccountSession(view.owner), []);
  const publishRows = useCallback((view: ContactsView, rows: TrustedContact[]) => {
    view.rows = rows;
    setContacts(rows);
  }, []);

  const load = useCallback(async (view: ContactsView, fromNotice = false) => {
    if (!ownsScreen(view) || view.reading || view.removing.size || view.adding) return;
    const reading = new AbortController();
    view.reading = reading;
    const current = () => ownsScreen(view) && view.reading === reading && !reading.signal.aborted;
    const updateStatus = (next: Status) => {
      view.status = next;
      setStatus(next);
    };
    if (fromNotice) {
      setChecking(true);
      setReadFailed(false);
    } else updateStatus("loading");

    try {
      const rows = await fetchTrustedContacts(reading.signal, { owner: view.owner, allowAttempt: async () => current() });
      if (!current()) return;
      if (!Array.isArray(rows) || rows.some(row => !ownContact(row, view.owner.userId)) ||
          new Set(rows.map(row => row.id)).size !== rows.length) throw new TypeError("Invalid contact list");
      publishRows(view, rows);
      view.unconfirmedRows.clear();
      view.unconfirmedPhones.clear();
      view.needsRead = false;
      setNeedsRead(false);
      setNote(null);
      updateStatus("ready");
    } catch (failure) {
      if (!current()) return;
      if (fromNotice) setReadFailed(true);
      else {
        if (failure instanceof ApiError && failure.status === 404) {
          publishRows(view, []);
          updateStatus("ready");
        } else updateStatus("error");
      }
    } finally {
      if (current()) {
        view.reading = null;
        if (fromNotice) setChecking(false);
      }
    }
  }, [ownsScreen, publishRows]);

  useLayoutEffect(() => {
    setStatus("loading");
    setContacts([]);
    setHidden(new Set());
    setForm(emptyForm);
    setBusy(false);
    setChecking(false);
    setNeedsRead(false);
    setReadFailed(false);
    setError(null);
    setNote(null);
    const owner = getAccountSession();
    if (!owner || owner.userId !== userId || owner.generation !== generation || !isAccountSession(owner)) return;

    const view: ContactsView = {
      owner, lifetime: new AbortController(), reading: null, status: "loading", rows: [],
      removing: new Set(), unconfirmedRows: new Set(), unconfirmedPhones: new Set(),
      adding: null, form: emptyForm, needsRead: false,
    };
    session.current = view;
    void load(view);
    return () => {
      session.current = null;
      view.lifetime.abort();
      view.reading?.abort();
    };
  }, [userId, generation, load]);

  const renderedView = session.current;
  const visibleStatus = renderedView?.owner.userId === userId && renderedView?.owner.generation === generation
    ? status
    : "loading";
  const { name, phone, relation } = form;
  const visibleContacts = contacts.filter(row => !hidden.has(row.id));
  const removingPhone = (view: ContactsView, value: string) =>
    view.rows.some(row => row.phone === value && view.removing.has(row.id));

  function edit(field: keyof ContactForm, value: string) {
    if (!renderedView || !ownsScreen(renderedView) || renderedView.form !== form) return;
    renderedView.form = { ...renderedView.form, [field]: value };
    setForm(renderedView.form);
  }

  function checkList(fromNotice = false) {
    const view = renderedView;
    if (!view || !ownsScreen(view)) return;
    if (fromNotice ? view.needsRead : view.status === "error") void load(view, fromNotice);
  }

  function markUnconfirmed(view: ContactsView, text: string, phone: string, id?: number) {
    if (phone) view.unconfirmedPhones.add(phone);
    if (id !== undefined) view.unconfirmedRows.add(id);
    view.needsRead = true;
    setNeedsRead(true);
    setNote(text);
  }

  async function add() {
    const view = renderedView;
    const payload = { name: name.trim(), phone: phone.trim(), relation: relation.trim() };
    if (!view || !ownsScreen(view) || view.status !== "ready" || view.reading || view.adding || view.form !== form ||
        !payload.name || !payload.phone || view.unconfirmedPhones.has(payload.phone) ||
        removingPhone(view, payload.phone)) return;

    view.adding = payload;
    setBusy(true);
    setError(null);
    if (!view.needsRead) setNote(null);
    const current = () => ownsScreen(view) && view.adding === payload;
    let attempted = false;
    try {
      const created = await addTrustedContact(payload, {
        owner: view.owner,
        signal: view.lifetime.signal,
        allowAttempt: async () => {
          attempted = current() && view.form === form &&
            !view.unconfirmedPhones.has(payload.phone) && !removingPhone(view, payload.phone);
          return attempted;
        },
      });
      if (!current()) return;
      if (!ownContact(created, view.owner.userId) || created.phone !== payload.phone) throw new TypeError("Invalid contact");
      const existing = view.rows.find(row => row.id === created.id);
      if (existing && existing.phone !== created.phone) throw new TypeError("Contact ID belongs to a different phone");
      const rows = existing
        ? view.rows.map(row => row.id === created.id ? created : row)
        : [...view.rows, created];
      publishRows(view, rows);
      if (view.form === form) {
        view.form = emptyForm;
        setForm(emptyForm);
      }
    } catch (failure) {
      if (!current() || !attempted) return;
      if (failure instanceof ApiError && [400, 401, 403, 409, 422, 429].includes(failure.status)) {
        setError(failure.status === 400
          ? appText("Проверь номер телефона.", "Телефон һанын тикшер.")
          : failure.message || appText("Не получилось добавить. Попробуй снова.", "Өҫтәп булманы. Ҡабат ҡара."));
      } else {
        markUnconfirmed(view, appText("Не удалось подтвердить добавление контакта.", "Контакт өҫтәлеүен раҫлап булманы."), payload.phone);
      }
    } finally {
      if (current()) {
        view.adding = null;
        setBusy(false);
      }
    }
  }

  async function remove(row: TrustedContact) {
    const view = renderedView;
    if (!view || !ownsScreen(view) || view.status !== "ready" || view.reading || !view.rows.includes(row) ||
        view.removing.has(row.id) || view.unconfirmedRows.has(row.id) ||
        view.unconfirmedPhones.has(row.phone) || view.adding?.phone === row.phone) return;

    view.removing.add(row.id);
    setHidden(new Set(view.removing));
    if (!view.needsRead) setNote(null);
    const current = () => ownsScreen(view) && view.removing.has(row.id);
    try {
      const result = await deleteTrustedContact(row.id, {
        owner: view.owner,
        signal: view.lifetime.signal,
        allowAttempt: async () => current() && view.rows.includes(row) && !view.unconfirmedRows.has(row.id) &&
          !view.unconfirmedPhones.has(row.phone) && view.adding?.phone !== row.phone,
      });
      if (!current()) return;
      if (result?.ok !== true) throw new TypeError("Invalid deletion response");
      publishRows(view, view.rows.filter(contact => contact.id !== row.id));
    } catch (failure) {
      if (!current()) return;
      if (failure instanceof ApiError && [400, 401, 403, 409, 422, 429].includes(failure.status)) {
        setNote(appText("Не удалось удалить. Попробуй снова.", "Юйып булманы. Ҡабат ҡара."));
      } else {
        markUnconfirmed(view, appText("Не удалось подтвердить удаление контакта.", "Контакттың юйылыуын раҫлап булманы."), row.phone, row.id);
      }
    } finally {
      if (current()) {
        view.removing.delete(row.id);
        setHidden(new Set(view.removing));
      }
    }
  }

  return (
    <>
      <SubHeader
        title={appText("Доверенные контакты", "Ышаныслы контакттар")}
        subtitle={appText("Кому сообщить, если что-то пойдёт не так", "Ниҙер булһа, кемгә хәбәр итергә")}
        onBack={() => navigate(-1)}
      />

      <div className="safe-note safe-note--tight">
        <IconShield size={20} />
        <p>
          <strong>{appText("Близкие видят статус поездки", "Яҡындар сәфәр статусын күрә")}</strong>
          <br />
          {/* Второе предложение — про ЧУЖОЙ номер: человеку, которого вписали, придут сообщения
              от Юлдаша, а он об этом не просил. Сказать надо в момент ввода (аудит 2026-08-08). */}
          {appText(
            "Можно отправить маршрут, время и статус без раскрытия лишних данных. Вписывай номер, только если человек не против: ему придут сообщения от Юлдаша.",
            "Маршрут, ваҡыт һәм статусты артыҡ мәғлүмәтһеҙ ебәрергә була. Номерҙы кеше ҡаршы булмаһа ғына яҙ: уға Юлдаштан хәбәрҙәр килер."
          )}
        </p>
      </div>

      {visibleStatus === "loading" && <LoadingList count={2} />}
      {visibleStatus === "error" && <ErrorState onRetry={() => checkList()} />}

      {visibleStatus === "ready" && (
        <>
          {visibleContacts.length === 0 && hidden.size > 0 ? <LoadingList count={1} /> : visibleContacts.length === 0 ? (
            <div className="state" style={{ paddingBottom: 20 }}>
              <div className="state__icon" aria-hidden><IconUsers size={34} /></div>
              <h2>{appText("Пока нет контактов", "Әлегә контакттар юҡ")}</h2>
              <p>{appText("Добавь близкого — он сможет видеть статус твоей поездки.", "Яҡыныңды өҫтә — ул сәфәреңдең статусын күрә алыр.")}</p>
            </div>
          ) : (
            <div className="list">
              {visibleContacts.map((c) => (
                <div key={c.id} className="list-row">
                  <span className="list-row__icon">{avatarInitial(c.name)}</span>
                  <div className="list-row__main">
                    <div className="list-row__title">{c.name}</div>
                    <div className="list-row__sub">
                      {[c.relation, c.phone].filter(Boolean).join(" · ")}
                    </div>
                  </div>
                  <button
                    type="button"
                    className="icon-btn"
                    onClick={() => remove(c)}
                    disabled={checking || renderedView?.adding?.phone === c.phone ||
                      renderedView?.unconfirmedRows.has(c.id) || renderedView?.unconfirmedPhones.has(c.phone)}
                    aria-label={appText("Удалить", "Юйыу")}
                  >
                    <IconTrash size={20} />
                  </button>
                </div>
              ))}
            </div>
          )}

          {note && <div className="soft-note" role="status">{note}</div>}
          {readFailed && (
            <div className="soft-note" role="status">
              {appText("Не получилось обновить список контактов.", "Контакттар исемлеген яңыртып булманы.")}
            </div>
          )}
          {needsRead && (
            <button type="button" className="btn-soft" onClick={() => checkList(true)}
              disabled={checking || busy || hidden.size > 0}>
              {checking ? appText("Проверяем…", "Тикшерәбеҙ…") : appText("Проверить список", "Исемлекте тикшереү")}
            </button>
          )}

          <h2 className="section-title">{appText("Добавить контакт", "Контакт өҫтәргә")}</h2>
          <div className="form">
            <label className="field">
              <span className="field__label">{appText("Имя", "Исем")}</span>
              <input
                className="field__input"
                value={name}
                onChange={(e) => edit("name", e.target.value)}
                placeholder={appText("Например: Мама", "Мәҫәлән: Әсәй")}
                autoComplete="off"
              />
            </label>
            <label className="field">
              <span className="field__label">{appText("Телефон", "Телефон")}</span>
              <input
                className="field__input"
                value={phone}
                onChange={(e) => edit("phone", e.target.value)}
                placeholder="+7 999 000-00-00"
                inputMode="tel"
                autoComplete="off"
              />
            </label>
            <label className="field">
              <span className="field__label">{appText("Кто это (необязательно)", "Кем ул (мотлаҡ түгел)")}</span>
              <input
                className="field__input"
                value={relation}
                onChange={(e) => edit("relation", e.target.value)}
                placeholder={appText("Сын, жена, друг…", "Ул, ҡатын, дуҫ…")}
                autoComplete="off"
              />
            </label>

            {error && <div className="auth__error">{error}</div>}

            <button
              type="button"
              className="btn-primary submit-btn"
              onClick={add}
              disabled={!name.trim() || !phone.trim() || busy || checking ||
                !!renderedView && (renderedView.unconfirmedPhones.has(phone.trim()) ||
                  removingPhone(renderedView, phone.trim()))}
            >
              {busy ? appText("Добавляем…", "Өҫтәйбеҙ…") : (
                <><IconCheck size={18} /> {appText("Добавить", "Өҫтәргә")}</>
              )}
            </button>
          </div>
        </>
      )}
    </>
  );
}

function avatarInitial(name: string) {
  const c = name.trim()[0];
  return <span aria-hidden>{c ? c.toUpperCase() : "?"}</span>;
}
