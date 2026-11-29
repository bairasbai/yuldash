import { apiCommand } from "./client";

const ROOT = "/admin/rideshare-bank";
const scopePattern = /^[a-f0-9]{64}$/;
const operationPattern = /^[a-f0-9]{32}$/;
const commandPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
type Owner = { userId: number; generation: string };
export type BankSettlementKind = "refunds" | "payouts";
export type BankRevisions = { paid_revision: number; card_revision: number };
export type BankCommand = {
  checkoutId: number; kind: BankSettlementKind; wire: string;
};
export type BankCommandBody = {
  command_id: string; amount_kop: number; switches: BankRevisions | null;
};
export type BankOperation = { id: string; resource: string; state: string; amount_kop: number | null };
export type BankCheckout = {
  id: number;
  detached: boolean;
  blocked_reason: string | null;
  refundable_kop: number;
  payable_kop: number;
  active: BankOperation | null;
  can_reauthorize: boolean;
  can_cancel_unsent: boolean;
};
export type BankPage = {
  test_scope: string; items: BankCheckout[]; before: number | null; switches: BankRevisions | null;
};

const isCount = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
const isRevisions = (value: BankRevisions | null) =>
  value === null || (isCount(value?.paid_revision) && isCount(value?.card_revision));
const isOperation = (value: BankOperation) => value && typeof value.id === "string" && operationPattern.test(value.id) &&
  typeof value.resource === "string" && typeof value.state === "string" &&
  (value.amount_kop === null || isCount(value.amount_kop));

export function parseSettlementKop(input: string, limit: number): number | null {
  const value = input.trim();
  if (!isCount(limit) || !/^[0-9]+(?:[.,][0-9]{1,2})?$/.test(value)) return null;
  const [whole, tail = ""] = value.split(/[.,]/);
  const amount = BigInt(whole) * 100n + BigInt(tail.padEnd(2, "0"));
  return amount > 0n && amount <= BigInt(limit) ? Number(amount) : null;
}

export function decodeBankCommand(command: BankCommand): BankCommandBody {
  if (!isCount(command?.checkoutId) || command.checkoutId === 0 || typeof command.wire !== "string" ||
      (command.kind !== "refunds" && command.kind !== "payouts")) throw new Error("Invalid bank command");
  const body = JSON.parse(command.wire) as BankCommandBody;
  if (typeof body?.command_id !== "string" || !commandPattern.test(body.command_id) || !isCount(body.amount_kop) || body.amount_kop === 0 ||
      !isRevisions(body.switches) || (command.kind === "payouts" && !body.switches)) throw new Error("Invalid bank body");
  return body;
}

export async function getOwnerBankPage(owner: Owner, signal: AbortSignal, scope?: string, before?: number) {
  const page = await apiCommand<BankPage>(ROOT + "/checkouts" + (before === undefined ? "" : "?before=" + before), owner,
    { method: "GET", signal, bankTestScope: scope, oneShot: scope !== undefined });
  if (typeof page.test_scope !== "string" || !scopePattern.test(page.test_scope) || (scope !== undefined && page.test_scope !== scope) ||
      !Array.isArray(page.items) || page.items.length > 25 || !isRevisions(page.switches) ||
      (page.before !== null && (!isCount(page.before) || page.before === 0)) || page.items.some(item =>
        !isCount(item.id) || item.id === 0 || typeof item.detached !== "boolean" ||
        (item.blocked_reason !== null && typeof item.blocked_reason !== "string") ||
        !isCount(item.refundable_kop) || !isCount(item.payable_kop) ||
        (item.active !== null && !isOperation(item.active)) || typeof item.can_reauthorize !== "boolean" ||
        typeof item.can_cancel_unsent !== "boolean")) throw new Error("Invalid test bank page");
  return page;
}

function matches(command: BankCommand, operation: BankOperation, amount: number) {
  if (!isOperation(operation) || operation.resource !== command.kind || operation.amount_kop !== amount) {
    throw new Error("Unexpected bank confirmation");
  }
  return operation;
}

export async function sendOwnerBankCommand(owner: Owner, scope: string, command: BankCommand, signal: AbortSignal) {
  const body = decodeBankCommand(command);
  const operation = await apiCommand<BankOperation>(`${ROOT}/checkouts/${command.checkoutId}/${command.kind}`, owner,
    { method: "POST", signal, body: command.wire, bankTestScope: scope, oneShot: true });
  return matches(command, operation, body.amount_kop);
}

export async function getOwnerBankReceipt(owner: Owner, scope: string, command: BankCommand, signal: AbortSignal) {
  const body = decodeBankCommand(command);
  const result = await apiCommand<{ command_id: string; checkout_id: number; operation: BankOperation }>(
    `${ROOT}/commands/${body.command_id}`, owner, { method: "GET", signal, bankTestScope: scope, oneShot: true });
  if (result.command_id !== body.command_id || result.checkout_id !== command.checkoutId) {
    throw new Error("Unexpected bank receipt identity");
  }
  return matches(command, result.operation, body.amount_kop);
}

export async function changeOwnerBankPayout(owner: Owner, scope: string, checkout: number, id: string,
  revisions: BankRevisions | null, signal: AbortSignal) {
  if (!operationPattern.test(id) || !isCount(checkout) || checkout === 0) throw new Error("Invalid payout");
  const action = revisions ? "reauthorize" : "cancel-unsent";
  const result = await apiCommand<BankOperation>(`${ROOT}/checkouts/${checkout}/payouts/${id}/${action}`, owner,
    { method: "POST", signal, body: revisions ? JSON.stringify(revisions) : undefined, bankTestScope: scope, oneShot: true });
  if (!isOperation(result) || result.id !== id || result.resource !== "payouts") throw new Error("Unexpected payout");
  return result;
}
