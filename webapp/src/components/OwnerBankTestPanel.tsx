import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, isAccountSession } from "../api/client";
import {
  changeOwnerBankPayout, decodeBankCommand, getOwnerBankPage, getOwnerBankReceipt,
  parseSettlementKop, sendOwnerBankCommand, type BankCheckout, type BankCommand, type BankOperation, type BankPage,
} from "../api/ownerBankTest";
import { useAuth } from "../auth/AuthProvider";
import { useLang } from "../i18n/lang";
import { kopExactLabel } from "../utils/format";
import { bankPendingOwner, bankPendingOwnerActive, clearBankPending, keepBankPending, readBankPending } from "../utils/ownerBankPending";

type Selection = { row: BankCheckout; action: "refunds" | "payouts" | "reauthorize" | "cancel"; amount?: number };

export function OwnerBankTestPanel({ generation }: { generation: string }) {
  const { user } = useAuth();
  const { appText } = useLang();
  const [page, setPage] = useState<BankPage>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [pending, setPending] = useState<BankCommand | null>(null);
  const [outcome, setOutcome] = useState<BankOperation | null>(null);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [refundInput, setRefundInput] = useState("");
  const [editing, setEditing] = useState<number | null>(null);
  const request = useRef<AbortController | null>(null);
  const owner = user ? { userId: user.id, generation } : null;

  type Task = (actor: NonNullable<typeof owner>, signal: AbortSignal, active: () => boolean) => Promise<void>;

  async function run(task: Task) {
    if (!owner || !isAccountSession(owner) || request.current) return;
    const controller = new AbortController();
    const active = () => !controller.signal.aborted && isAccountSession(owner);
    request.current = controller;
    setLoading(true);
    setError("");
    try {
      await task(owner, controller.signal, active);
    } catch (failure) {
      if (!active()) return;
      if (failure instanceof ApiError && failure.code === "bank_test_scope_changed") {
        setPage(undefined);
        setPending(null);
        setSelection(null);
        setOutcome(null);
        setError(appText("Тестовый магазин изменился. Обнови список.", "Һынау магазины үҙгәргән. Исемлекте яңырт."));
      } else {
        setError(appText("Не удалось проверить состояние. Повтори чтение.", "Торошто тикшереп булманы. Ҡабатлап ҡара."));
      }
    } finally {
      if (request.current === controller) request.current = null;
      if (active()) setLoading(false);
    }
  }

  async function recover(actor: NonNullable<typeof owner>, scope: string, signal: AbortSignal,
    active: () => boolean, changedTerms = false) {
    const authority = bankPendingOwner(actor, scope);
    if (!authority) throw new Error("Owner session changed");
    const command = await readBankPending(authority);
    if (!active() || !bankPendingOwnerActive(authority)) return;
    setPending(command);
    if (!command) return;
    try {
      const result = await getOwnerBankReceipt(actor, scope, command, signal);
      if (!active() || !bankPendingOwnerActive(authority)) return;
      const next = await getOwnerBankPage(actor, signal, scope);
      if (!active() || !bankPendingOwnerActive(authority)) return;
      await clearBankPending(authority, command);
      if (!active() || !bankPendingOwnerActive(authority)) return;
      setPage(next);
      setPending(null);
      setOutcome(result);
    } catch (failure) {
      if (!(failure instanceof ApiError && failure.status === 404)) throw failure;
      if (changedTerms && active() && bankPendingOwnerActive(authority)) {
        const next = await getOwnerBankPage(actor, signal, scope);
        if (!active() || !bankPendingOwnerActive(authority)) return;
        await clearBankPending(authority, command);
        if (!active() || !bankPendingOwnerActive(authority)) return;
        setPage(next);
        setPending(null);
        setError(appText("Условия изменились. Проверь новую сумму и подтверди заново.",
          "Шарттар үҙгәргән. Яңы сумманы тикшер һәм ҡабат раҫла."));
      }
    }
  }

  function refresh() {
    setSelection(null);
    void run(async (actor, signal, active) => {
      const next = await getOwnerBankPage(actor, signal);
      if (!active()) return;
      if (page?.test_scope !== next.test_scope) {
        setOutcome(null);
        setPending(null);
        setEditing(null);
        setRefundInput("");
      }
      setPage(next);
      await recover(actor, next.test_scope, signal, active);
    });
  }

  useEffect(() => {
    if (!owner || !isAccountSession(owner)) return;
    refresh();
    return () => { request.current?.abort(); request.current = null; };
  }, [user?.id, generation]);

  function more() {
    if (!page || page.before === null) return;
    void run(async (actor, signal, active) => {
      const next = await getOwnerBankPage(actor, signal, page.test_scope, page.before ?? undefined);
      if (active()) setPage({ ...next, items: [...page.items, ...next.items.filter(item => !page.items.some(old => old.id === item.id))] });
    });
  }

  async function execute(actor: NonNullable<typeof owner>, scope: string, command: BankCommand,
    signal: AbortSignal, active: () => boolean) {
    const authority = bankPendingOwner(actor, scope);
    if (!authority || !active()) return;
    try {
      const accepted = await sendOwnerBankCommand(actor, scope, command, signal);
      if (!active()) return;
      const next = await getOwnerBankPage(actor, signal, scope);
      if (!active() || !bankPendingOwnerActive(authority)) return;
      await clearBankPending(authority, command);
      if (active() && bankPendingOwnerActive(authority)) {
        setPage(next);
        setPending(null);
        setOutcome(accepted);
      }
    } catch (failure) {
      if (failure instanceof ApiError && failure.code === "bank_test_scope_changed") throw failure;
      if (!active()) return;
      const changedTerms = failure instanceof ApiError && failure.code === "bank_switch_revision_conflict";
      await recover(actor, scope, signal, active, changedTerms);
    }
  }

  function confirm() {
    if (!page || !selection || pending || loading) return;
    const { row, action, amount } = selection;
    setSelection(null);
    setOutcome(null);
    void run(async (actor, signal, active) => {
      if (action === "refunds" || action === "payouts") {
        if (amount === undefined || (action === "payouts" && !page.switches)) return;
        const command: BankCommand = {
          checkoutId: row.id, kind: action,
          wire: JSON.stringify({ command_id: crypto.randomUUID(), amount_kop: amount,
            switches: action === "payouts" ? page.switches : null }),
        };
        const authority = bankPendingOwner(actor, page.test_scope);
        if (!authority) return;
        const kept = await keepBankPending(authority, command);
        if (!active() || !bankPendingOwnerActive(authority)) return;
        if (!kept) {
          await recover(actor, page.test_scope, signal, active);
          return;
        }
        setPending(command);
        setEditing(null);
        setRefundInput("");
        await execute(actor, page.test_scope, command, signal, active);
        return;
      }
      if (!row.active || (action === "reauthorize" && !page.switches)) return;
      await changeOwnerBankPayout(actor, page.test_scope, row.id, row.active.id,
        action === "reauthorize" ? page.switches : null, signal);
      const next = await getOwnerBankPage(actor, signal, page.test_scope);
      if (active()) setPage(next);
    });
  }

  function retry() {
    if (!page || !pending) return;
    const command = pending;
    void run(async (actor, signal, active) => {
      try {
        await getOwnerBankReceipt(actor, page.test_scope, command, signal);
      } catch (failure) {
        if (!(failure instanceof ApiError && failure.status === 404)) throw failure;
        if (active()) await execute(actor, page.test_scope, command, signal, active);
        return;
      }
      if (active()) await recover(actor, page.test_scope, signal, active);
    });
  }

  const stateLabel = (value: string) => {
    if (value === "queued") return appText("В очереди", "Сиратта");
    if (value === "pending") return appText("Ждём подтверждения банка", "Банк раҫлауын көтәбеҙ");
    if (value === "succeeded") return appText("Подтверждено банком", "Банк раҫланы");
    if (value === "canceled" || value === "rejected") return appText("Операция отменена", "Операция кире алынды");
    return appText("Проверяем исход", "Һөҙөмтәне тикшерәбеҙ");
  };

  const busy = loading || !!pending || !!selection;
  return <section className="acard" aria-label={appText("Тестовые расчёты попутки", "Попутканың һынау иҫәпләшеүҙәре")}>
    <h3 className="acard__title">{appText("Тестовые возвраты и выплаты", "Һынау кире ҡайтарыуҙары һәм түләүҙәре")}</h3>
    {loading && <p role="status">{appText("Проверяем сделки…", "Килешеүҙәрҙе тикшерәбеҙ…")}</p>}
    {error && <p role="alert">{error}</p>}
    <button type="button" className="btn-ghost" disabled={loading} onClick={refresh}>{appText("Обновить сделки", "Килешеүҙәрҙе яңыртырға")}</button>
    {page && !page.switches && <p>{appText("Новые выплаты на паузе. Возвраты доступны.", "Яңы түләүҙәр туҡтатылған. Кире ҡайтарыу мөмкин.")}</p>}
    {pending && <div>
      <p role="status">{appText("Исход команды пока неизвестен.", "Команда һөҙөмтәһе әлегә билдәһеҙ.")} {kopExactLabel(decodeBankCommand(pending).amount_kop)}</p>
      <button type="button" className="btn-ghost" disabled={loading} onClick={retry}>{appText("Повторить ту же команду", "Шул уҡ команданы ҡабатларға")}</button>
    </div>}
    {outcome && <p role="status">{stateLabel(outcome.state)}</p>}
    {page && page.items.length === 0 && <p>{appText("Тестовых сделок пока нет.", "Һынау килешеүҙәре әлегә юҡ.")}</p>}
    {page?.items.map((row) => {
      const amount = editing === row.id ? parseSettlementKop(refundInput, row.refundable_kop) : null;
      return <article key={row.id} className="act-card">
        <h4 className="act-card__title">{appText("Сделка", "Килешеү")} №{row.id}</h4>
        {row.detached && <p>{appText("Связь с бронью удалена.", "Бронь менән бәйләнеш бөтөрөлгән.")}</p>}
        {row.blocked_reason === "bank_deal_support_required" && <Link to="/admin/support" className="btn-ghost">
          {appText("Открыть поддержку", "Ярҙәм бүлеген асырға")}
        </Link>}
        {row.blocked_reason === "bank_deal_status_unknown" && <p>{appText("Нужно сверить срок сделки.", "Килешеү ваҡытын тикшерергә кәрәк.")}</p>}
        {row.active && <p>{stateLabel(row.active.state)}</p>}
        {row.refundable_kop > 0 && <>
          <p>{appText("Доступно к возврату", "Кире ҡайтарырға мөмкин")} · {kopExactLabel(row.refundable_kop)}</p>
          <button type="button" className="btn-ghost" disabled={busy} onClick={() =>
            setSelection({ row, action: "refunds", amount: row.refundable_kop })}>{appText("Вернуть всю сумму", "Бөтә сумманы ҡайтарырға")}</button>
          {editing !== row.id ? <button type="button" className="btn-ghost" disabled={busy}
            onClick={() => { setEditing(row.id); setRefundInput(""); }}>{appText("Вернуть часть", "Бер өлөшөн ҡайтарырға")}</button> :
            <div>
              <label>{appText("Сумма в рублях", "Һумдарҙа сумма")}
                <input inputMode="decimal" value={refundInput} onChange={(event) => setRefundInput(event.currentTarget.value)} disabled={busy} />
              </label>
              <button type="button" className="btn-ghost" disabled={busy || amount === null} onClick={() => {
                if (amount !== null) setSelection({ row, action: "refunds", amount });
              }}>{appText("Проверить сумму", "Сумманы тикшерергә")}</button>
            </div>}
        </>}
        {row.payable_kop > 0 && page?.switches && <button type="button" className="btn-ghost" disabled={busy}
          onClick={() => setSelection({ row, action: "payouts", amount: row.payable_kop })}>
          {appText("Выплатить остаток", "Ҡалдыҡты түләргә")} · {kopExactLabel(row.payable_kop)}
        </button>}
        {row.can_reauthorize && <button type="button" className="btn-ghost" disabled={busy}
          onClick={() => setSelection({ row, action: "reauthorize", amount: row.active?.amount_kop ?? undefined })}>
          {appText("Подтвердить выплату заново", "Түләүҙе ҡабат раҫларға")}
        </button>}
        {row.can_cancel_unsent && <button type="button" className="btn-ghost" disabled={busy}
          onClick={() => setSelection({ row, action: "cancel", amount: row.active?.amount_kop ?? undefined })}>
          {appText("Отменить неотправленную выплату", "Ебәрелмәгән түләүҙе кире алырға")}
        </button>}
      </article>;
    })}
    {page && page.before !== null && <button type="button" className="btn-ghost" disabled={loading} onClick={more}>
      {appText("Показать ещё сделки", "Тағы килешеүҙәр күрһәтергә")}
    </button>}
    {selection && <div className="act-card" role="group" aria-label={appText("Подтверждение команды", "Команданы раҫлау")}>
      <p>{selection.action === "refunds" ? appText("Тестовый возврат", "Һынау ҡайтарыуы") :
        selection.action === "cancel" ? appText("Отмена тестовой выплаты", "Һынау түләүен кире алыу") :
          appText("Тестовая выплата", "Һынау түләүе")}
        {selection.amount !== undefined && ` · ${kopExactLabel(selection.amount)}`}
      </p>
      <button type="button" className="btn-primary" disabled={loading} onClick={confirm}>{appText("Подтвердить команду", "Команданы раҫларға")}</button>
      <button type="button" className="btn-ghost" onClick={() => setSelection(null)}>{appText("Назад", "Артҡа")}</button>
    </div>}
  </section>;
}
