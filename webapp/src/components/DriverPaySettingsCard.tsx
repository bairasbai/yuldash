import { useEffect, useRef, useState } from "react";
import { isAccountSession } from "../api/client";
import {
  DRIVER_PAY_METHODS, getDriverPaySettings, setDriverPaySettings,
  type DriverPayMethod, type DriverPaySettings,
} from "../api/driverPaySettings";
import { useLang } from "../i18n/lang";
import { payMethodLabel } from "../utils/format";

type Status = "loading" | "load-error" | "save-unknown" | "ready" | "review" | "saved";

export function DriverPaySettingsCard({ userId, generation, recipientRevision = 0 }: {
  userId: number;
  generation: string;
  recipientRevision?: number;
}) {
  const { appText, lang } = useLang();
  const [settings, setSettings] = useState<DriverPaySettings>();
  const [draft, setDraft] = useState<DriverPayMethod[]>([]);
  const [draftCard, setDraftCard] = useState(false);
  const [status, setStatus] = useState<Status>("loading");
  const [saving, setSaving] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [lastRead, setLastRead] = useState("");
  const pending = useRef<AbortController | null>(null);
  const snapshot = useRef<DriverPaySettings>();
  const lastLoadedRecipientRevision = useRef(recipientRevision);
  const read = `${refresh}:${recipientRevision}`;
  const checking = lastRead !== read;
  const version = settings?.card_recipient_version;
  const canEnableCard = settings?.card_test_mode === true && settings.card_switch_on === true &&
    typeof version === "string" && /^[a-f0-9]{32}$/.test(version) && settings.card_blockers?.length === 0;
  const acceptsCard = settings?.card_test_mode === true && settings.accepts_card === true;

  useEffect(() => () => { pending.current?.abort(); }, [userId, generation]);

  useEffect(() => {
    if (!checking || saving || pending.current) return;
    const controller = new AbortController();
    const owner = { userId, generation };
    const active = () => !controller.signal.aborted && isAccountSession(owner);
    getDriverPaySettings(owner, controller.signal).then((value) => {
      if (!active()) return;
      const before = snapshot.current;
      if (before && lastLoadedRecipientRevision.current !== recipientRevision) {
        setDraft((previous) => DRIVER_PAY_METHODS.filter((method) => {
          const chosen = previous.includes(method);
          return chosen !== before.methods.includes(method) ? chosen : value.methods.includes(method);
        }));
      } else {
        setDraft(value.methods);
      }
      lastLoadedRecipientRevision.current = recipientRevision;
      snapshot.current = value;
      setSettings(value);
      setDraftCard(value.card_test_mode === true && value.accepts_card === true);
      setStatus("ready");
    }).catch(() => {
      if (active()) setStatus((previous) => previous === "save-unknown" ? previous : "load-error");
    }).finally(() => {
      if (active()) setLastRead(read);
    });
    return () => controller.abort();
  }, [userId, generation, checking, recipientRevision, read, saving]);

  async function save() {
    if (!settings || checking || pending.current || (status !== "ready" && status !== "review" && status !== "saved")) return;
    const changedCard = draftCard !== acceptsCard;
    if (changedCard && draftCard && !canEnableCard) return;
    const cardConsent = changedCard ? {
      accepts_card: draftCard,
      expected_recipient_version: draftCard && typeof version === "string" ? version : undefined,
    } : undefined;
    const owner = { userId, generation };
    const controller = new AbortController();
    const active = () => !controller.signal.aborted && isAccountSession(owner);
    const chosen = DRIVER_PAY_METHODS.filter((method) => draft.includes(method));
    pending.current = controller;
    setSaving(true);
    try {
      let value: DriverPaySettings;
      try {
        value = await setDriverPaySettings(owner, chosen, settings.updated_at, controller.signal, cardConsent);
      } catch {
        if (!active()) return;
        value = await getDriverPaySettings(owner, controller.signal);
      }
      if (!active()) return;
      const acceptedCard = value.card_test_mode === true && value.accepts_card === true;
      snapshot.current = value;
      setSettings(value);
      setDraft(value.methods);
      setDraftCard(acceptedCard);
      const matches = chosen.length === value.methods.length && chosen.every((method) => value.methods.includes(method)) &&
        (!changedCard || acceptedCard === draftCard);
      setStatus(matches ? "saved" : "review");
    } catch {
      if (!active()) return;
      snapshot.current = undefined;
      setSettings(undefined);
      setStatus("save-unknown");
    } finally {
      if (pending.current === controller) pending.current = null;
      if (active()) setSaving(false);
    }
  }

  const error = status === "load-error" || status === "save-unknown";
  const changed = settings && (
    draft.length !== settings.methods.length || draft.some((method) => !settings.methods.includes(method)) ||
    draftCard !== acceptsCard
  );

  return (
    <section className="act-card" aria-label={appText("Способы оплаты попутки", "Попуткала түләү ысулдары")}>
      <h3 className="act-card__title">{appText("Как ты принимаешь оплату", "Түләүҙе нисек ҡабул итәһең")}</h3>
      {status === "loading" && <p role="status">{appText("Загружаем…", "Йөкләйбеҙ…")}</p>}
      {error && (
        <>
          <p role="alert">{status === "save-unknown"
            ? appText("Сохранение не подтвердилось. Проверь текущие настройки.", "Һаҡлау раҫланманы. Әлеге көйләүҙәрҙе тикшер.")
            : appText("Не удалось загрузить настройки.", "Көйләүҙәрҙе йөкләп булманы.")}</p>
          <button type="button" className="btn-ghost" disabled={checking} onClick={() => { setRefresh((value) => value + 1); }}>
            {appText("Проверить настройки", "Көйләүҙәрҙе тикшерергә")}
          </button>
        </>
      )}
      {settings && !error && (
        <>
          <p className="act-card__text">{appText(
            "Пассажир платит тебе напрямую. Если оставить оба пункта пустыми, можно договориться.",
            "Юлсы туранан-тура һиңә түләй. Ике пунктты ла буш ҡалдырһаң, килешергә була.",
          )}</p>
          <fieldset disabled={saving || checking} style={{ border: 0, padding: 0, margin: 0 }}>
            {DRIVER_PAY_METHODS.map((method) => (
              <label key={method} className="info-row">
                <input type="checkbox" className="checkbox" checked={draft.includes(method)} onChange={(event) => {
                  const checked = event.currentTarget.checked;
                  setDraft((previous) => checked ? [...previous, method] : previous.filter((item) => item !== method));
                  if (status === "saved") setStatus("ready");
                }} />
                <span>{payMethodLabel(method, lang !== "ba")}</span>
              </label>
            ))}
            {(canEnableCard || acceptsCard) && <label className="info-row">
              <input type="checkbox" className="checkbox" checked={draftCard} onChange={(event) => {
                setDraftCard(event.currentTarget.checked);
                if (status === "saved") setStatus("ready");
              }} />
              <span>{appText("Принимать тестовую оплату картой", "Карта менән һынау түләүен ҡабул итергә")}</span>
            </label>}
          </fieldset>
          {status === "review" && (
            <p role="status">{appText("Проверь текущий выбор и сохрани снова.", "Әлеге һайлауҙы тикшер һәм ҡабат һаҡла.")}</p>
          )}
          {!!settings.card_blockers?.length && <div>
            <p className="act-card__text">{appText("Оплата картой пока недоступна.", "Карта менән түләү әлегә мөмкин түгел.")}</p>
            {settings.card_blockers.map((item) => <p className="act-card__text" key={item.code}>{appText(item.ru, item.ba)}</p>)}
          </div>}
          {status === "saved" && <p role="status">{appText("Способы оплаты сохранены.", "Түләү ысулдары һаҡланды.")}</p>}
          <button type="button" className="btn-primary" disabled={!changed || saving || checking} onClick={() => void save()}>
            {saving ? appText("Сохраняем…", "Һаҡлайбыҙ…") : appText("Сохранить", "Һаҡларға")}
          </button>
        </>
      )}
    </section>
  );
}
