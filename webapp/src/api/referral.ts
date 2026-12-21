// ================================================================
//  Инвайты «позови своего» (зеркало backend/app/routers/referral.py).
//  Реальные эндпоинты: GET /referral/me, POST /referral/redeem {code}.
//  1 бонус = 1 бесплатное поднятие поездки. Оба (позвавший и пришедший) получают бонус.
// ================================================================
import { apiCommand, apiGet } from "./client";

export interface ReferralMe {
  code: string;
  invited: number; // сколько людей пришло по коду
  credits: number; // накоплено бонусов (бесплатных поднятий)
  redeemed: boolean; // уже ввёл чужой код
}

type ReferralOwner = { generation: string; userId: number };
type AllowAttempt = () => Promise<boolean>;

export function fetchReferral(
  signal?: AbortSignal,
  scope?: { owner: ReferralOwner; allowAttempt: AllowAttempt; oneShot?: boolean },
): Promise<ReferralMe> {
  if (scope) {
    return apiCommand<ReferralMe>("/referral/me", scope.owner, {
      method: "GET", signal, allowAttempt: scope.allowAttempt, oneShot: scope.oneShot,
    });
  }
  return apiGet<ReferralMe>("/referral/me", { signal });
}

/** Ввести чужой код. Ошибки: 400 «Код уже введён» / «Код не найден». */
export function redeemReferral(
  code: string,
  owner: ReferralOwner,
  signal: AbortSignal,
  allowAttempt: AllowAttempt,
): Promise<{ ok: boolean; credits: number }> {
  return apiCommand("/referral/redeem", owner, {
    method: "POST", body: JSON.stringify({ code }), signal, allowAttempt, oneShot: true,
  });
}
