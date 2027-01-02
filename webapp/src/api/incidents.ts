// ================================================================
//  «Центр справедливости»: моё положение + споры (зеркало backend
//  routers/incidents.py). Спор — это две версии одной истории:
//  заявитель рассказал, вторая сторона объясняется, админ решает.
//
//  Телефонов сторон в пользовательской витрине НЕТ (только имя) —
//  их видит лишь админ в своей ручке.
// ================================================================
import { apiGet, apiPost } from "./client";
import type { DetourOwnerAnswerTarget, DetourOwnerCaseAnswer } from "./detourOwnerAnswers";
import type { DetourFollowup } from "./detourDuty";

export const TAXI_PAYMENT_DISPUTE_TYPE = "taxi_payment_dispute";
export const TAXI_PAYMENT_DISPUTE_TITLE = ["Спор об оплате", "Түләү буйынса бәхәс"] as const;
export const TAXI_PAYMENT_DISPUTE_TEXT_NOTICE = [
  "Опиши, что произошло с оплатой. Текст увидит второй участник. Не указывай банковские реквизиты.",
  "Түләү менән нимә булғанын яҙ. Тексты икенсе ҡатнашыусы күрәсәк. Банк реквизиттарын яҙма.",
] as const;

export type TaxiPaymentDisputeSummary = { id: number; status: string };

export async function fetchTaxiPaymentDispute(orderId: number, generation: string | undefined, signal: AbortSignal) {
  const { id, status } = await apiGet<{ id: number | null; status: string | null }>(
    `/instant/orders/${orderId}/payment-dispute`,
    { _generation: generation, signal, cache: "no-store" },
  );
  if (id === null && status === null) return null;
  if (typeof id === "number" && Number.isSafeInteger(id) && id > 0 && typeof status === "string" && status) {
    return { id, status } satisfies TaxiPaymentDisputeSummary;
  }
  throw new Error("Invalid taxi payment dispute summary");
}

/** GET /me/standing — моё положение: надёжность, страйки, пауза. */
export interface Standing {
  standing: string; // good | warned | striked | suspended | banned
  strikes: number;
  warnings: number;
  reliability: number; // 0..100
  suspended_until: string | null;
  suspend_reason: string;
  rating_shield: boolean; // щит рейтинга после несправедливой оценки
  active_incidents: number;
  can_act: boolean; // false = аккаунт на паузе, новые заказы недоступны
}

export function fetchStanding(signal?: AbortSignal): Promise<Standing> {
  return apiGet<Standing>("/me/standing", { signal });
}

export interface DetourReference {
  kind: "pickup" | "dropoff";
  proposal_id: string;
  proposal_version: number;
}

export interface DetourContext {
  kind: "pickup" | "dropoff";
  proposal_version: number;
  agreed_at: string;
  departed_at: string;
  boarded_at: string | null;
  cancelled_at: string | null;
  completed_at: string | null;
  passenger_confirmed_at: string | null;
  driver_reported_emergency: string | null;
}

/** Спор глазами участника (IncidentOut). */
export interface Incident {
  id: number;
  booking_id: number | null;
  type: string;
  severe: boolean;
  status: string; // awaiting_response | under_review | appealed | resolved | closed
  reporter_role: string;
  description: string;
  respondent_statement: string;
  responded_at: string | null;
  resolution: string; // dismissed | warning | strike | suspend | ban | mutual_resolved
  fault: string; // none | reporter | respondent | both | unclear
  resolution_note: string;
  compensation_kop: number;
  appeal_text: string;
  appeal_status: string;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
  my_role: string; // reporter | respondent | admin
  other_name: string; // имя второй стороны, без телефона
  evidence_urls: string[]; // фото заявителя (/secure/evidence)
  respondent_evidence_urls: string[]; // фото обвинённого
  booking_route: string | null;
  child_restraint_revision?: number | null;
  detour_revision?: number;
  detour_context?: DetourContext;
  detour_owner_answer?: DetourOwnerCaseAnswer;
  detour_owner_answer_target?: DetourOwnerAnswerTarget;
  detour_followup?: DetourFollowup;
}

export function fetchMyIncidents(signal?: AbortSignal): Promise<Incident[]> {
  return apiGet<Incident[]>("/incidents/mine", { signal });
}

export function fetchIncident(id: number, signal?: AbortSignal, generation?: string): Promise<Incident> {
  return apiGet<Incident>(`/incidents/${id}`, { signal, _generation: generation });
}

/** Право на защиту: объяснение обвинённого (можно с фото). */
export function respondIncident(
  id: number,
  statement: string,
  evidenceUrls: string[] = [],
  expectedDetourRevision?: number,
  expectedChildRestraintRevision?: number,
  options?: { signal?: AbortSignal; _generation?: string },
): Promise<Incident> {
  return apiPost<Incident>(`/incidents/${id}/respond`, {
    statement,
    evidence_urls: evidenceUrls.length ? evidenceUrls : undefined,
    expected_detour_revision: expectedDetourRevision,
    expected_child_restraint_revision: expectedChildRestraintRevision,
  }, options);
}

/** Не согласен с решением — апелляция (один раз). */
export function appealIncident(id: number, text: string, expectedDetourRevision?: number): Promise<Incident> {
  return apiPost<Incident>(`/incidents/${id}/appeal`, { text, expected_detour_revision: expectedDetourRevision });
}

/** «Мы решили миром» — заявитель закрывает спор сам. */
export function withdrawIncident(id: number): Promise<Incident> {
  return apiPost<Incident>(`/incidents/${id}/withdraw`);
}

/** Открыть спор: по брони попутки, по такси-заказу или по посылке (respondent_id обязателен). */
export function createIncident(body: {
  /** Вторая сторона спора: пока её не назначили, сервер шлёт пусто. */
  respondent_id: number | null;
  type: string;
  description?: string;
  booking_id?: number;
  order_id?: number;
  evidence_urls?: string[];
  detour?: DetourReference;
}, options?: { signal?: AbortSignal; _generation?: string }): Promise<Incident> {
  return apiPost<Incident>("/incidents", body, options);
}
