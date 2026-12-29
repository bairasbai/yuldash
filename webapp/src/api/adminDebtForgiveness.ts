import type { AdminQueueWriteOptions } from "./admin";
import { apiGet, apiPost } from "./client";

export type DebtForgivenessGroup = {
  debt_id: number;
  amount_kop: number;
  debts: { debt_id: number; amount_kop: number; week: string }[];
};

type DebtForgivenessReceipt = { ok: boolean; status: string; debt_ids: number[]; forgiven_kop: number };

function groupPath(debtId: number) {
  return `/admin/debts/${debtId}/forgive-group`;
}

export async function fetchDebtForgivenessGroup(debtId: number, signal: AbortSignal): Promise<DebtForgivenessGroup> {
  const group = await apiGet<DebtForgivenessGroup | null>(groupPath(debtId), { signal, cache: "no-store" });
  if (group?.debt_id !== debtId || !Number.isSafeInteger(group.amount_kop) || !Array.isArray(group.debts)
    || !group.debts.every(row => row && Number.isSafeInteger(row.debt_id) && row.debt_id > 0
      && Number.isSafeInteger(row.amount_kop) && row.amount_kop >= 0 && typeof row.week === "string")) {
    throw new Error("Invalid debt forgiveness group");
  }
  const ids = new Set(group.debts.map(row => row.debt_id));
  if (!ids.has(debtId) || ids.size !== group.debts.length || group.debts.some(row => row.debt_id > debtId)
    || group.debts.reduce((sum, row) => sum + row.amount_kop, 0) !== group.amount_kop) {
    throw new Error("Invalid debt forgiveness group");
  }
  return group;
}

export async function forgiveDebtGroup(group: DebtForgivenessGroup, reason: string, options: AdminQueueWriteOptions): Promise<void> {
  const debtIds = group.debts.map(row => row.debt_id);
  const receipt = await apiPost<DebtForgivenessReceipt | null>(groupPath(group.debt_id), {
    debt_ids: debtIds, amount_kop: group.amount_kop, reason,
  }, { ...options, oneShot: true });
  const confirmedIds = Array.isArray(receipt?.debt_ids) ? new Set(receipt.debt_ids) : null;
  if (receipt?.ok !== true || receipt.status !== "paid" || "already" in receipt || receipt.forgiven_kop !== group.amount_kop
    || !confirmedIds || receipt.debt_ids.length !== debtIds.length || !debtIds.every(id => confirmedIds.has(id))) {
    throw new Error("Debt receipt does not confirm the group");
  }
}
