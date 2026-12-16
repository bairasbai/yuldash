import { type Dispatch, type SetStateAction, useState } from "react";
import { fetchAdminIncidents, type AdminIncident } from "../api/admin";
import type { DetourDutyAction, DetourDutyQueue, DetourDutyUpdate } from "../api/detourDuty";
import { useLang } from "../i18n/lang";
import { DETOUR_TYPE } from "../utils/detourIncident";
import type { DetourDutyDraft } from "./AdminDetourDuty";
import { detourDutyActive } from "./DetourDutyStatus";
import { IconClock, IconShield, IconUsers } from "./Icons";
import { NearbyChip } from "./adminUi";

const QUEUES = [
  { key: "unassigned", icon: IconUsers, ru: "Без ответственного", ba: "Яуаплы кеше юҡ" },
  { key: "due", icon: IconClock, ru: "Просрочена сверка", ba: "Тикшереү ваҡыты үткән" },
  { key: "handoff_to_me", icon: IconShield, ru: "Переданы мне", ba: "Миңә тапшырылған" },
] as const;

export function AdminDetourQueues({ queue, busy, select }: {
  queue?: DetourDutyQueue; busy: boolean; select: (value?: DetourDutyQueue) => void;
}) {
  const { appText } = useLang();
  return (
    <div className="afilter-row" role="group" aria-label={appText("Очереди заездов", "Өҫтәмә инеү сираттары")}>
      {QUEUES.map(({ key, icon: Icon, ru, ba }) => (
        <NearbyChip key={key} icon={<Icon size={15} />} label={appText(ru, ba)} active={queue === key}
          disabled={busy} onClick={() => select(queue === key ? undefined : key)} />
      ))}
    </div>
  );
}

export function loadIncidents(filter: string, queue?: DetourDutyQueue, signal?: AbortSignal): Promise<AdminIncident[]> {
  return fetchAdminIncidents(filter, signal, queue).then((list) => queue
    ? list.filter((i) => i.type === DETOUR_TYPE && detourDutyActive(i.status) && i.detour_followup_admin)
    : list);
}

function dutyActionVisible(update: DetourDutyUpdate, action: DetourDutyAction): boolean {
  if (!detourDutyActive(update.status)) return false;
  const { detour_followup: followup, detour_followup_admin: admin } = update;
  if (action.action === "schedule") {
    return followup.delay_reason === action.delay_reason && followup.next_review_at !== null &&
      Date.parse(followup.next_review_at) === Date.parse(action.next_review_at);
  }
  if (action.action === "offer_handoff") return admin.offered_to_id === action.reserve_id;
  return admin.can_update;
}

export function useAdminDetourDuty(filter: string, setRows: Dispatch<SetStateAction<AdminIncident[]>>) {
  const { appText } = useLang();
  const [queue, setQueue] = useState<DetourDutyQueue>();
  const [drafts, setDrafts] = useState<Record<number, DetourDutyDraft | undefined>>({});
  const [status, setStatus] = useState("");

  function select(next?: DetourDutyQueue) {
    setQueue(next);
    setStatus("");
  }

  function setDraft(id: number, draft?: DetourDutyDraft) {
    setDrafts((previous) => {
      const next = { ...previous };
      if (draft) next[id] = draft;
      else delete next[id];
      return next;
    });
  }

  function actionLabel(action: DetourDutyAction["action"]) {
    if (action === "claim") return appText("Разбор принят.", "Тикшереү ҡабул ителде.");
    if (action === "schedule") return appText("Время сверки сохранено.", "Тикшереү ваҡыты һаҡланды.");
    if (action === "offer_handoff") return appText("Ожидает принятия передачи", "Тапшырыуҙы ҡабул итеүҙе көтә");
    return appText("Передача принята.", "Тапшырыу ҡабул ителде.");
  }

  function saved(update: DetourDutyUpdate, action: DetourDutyAction["action"]) {
    const leavesQueue = (queue === "unassigned" && update.detour_followup.assigned) ||
      (queue === "handoff_to_me" && !update.detour_followup_admin.can_accept) ||
      (queue === "due" && action === "schedule");
    setRows((previous) => leavesQueue
      ? previous.filter((row) => row.id !== update.id)
      : previous.map((row) => row.id === update.id ? { ...row, ...update } : row));
    setStatus(actionLabel(action));
  }

  async function verified(update: DetourDutyUpdate, signal: AbortSignal, action?: DetourDutyAction) {
    const owner = update.detour_followup.responsible_name || appText("Дежурный", "Дежур кеше");
    if (action && dutyActionVisible(update, action)) {
      setStatus(actionLabel(action.action));
    } else if (!detourDutyActive(update.status)) {
      setStatus(appText(`Разбор #${update.id} закрыт.`, `#${update.id} тикшереүе ябылған.`));
    } else if (update.detour_followup.assigned) {
      setStatus(appText(`Разбор #${update.id} обновлён. Ответственный — ${owner}.`,
                        `#${update.id} тикшереүе яңыртылды. Яуаплы кеше — ${owner}.`));
    } else {
      setStatus(appText(`У разбора #${update.id} нет ответственного.`, `#${update.id} тикшереүе өсөн яуаплы кеше юҡ.`));
    }
    const list = await loadIncidents(filter, queue, signal);
    if (!signal.aborted) setRows(list);
  }

  return { queue, select, drafts, setDraft, status, saved, verified };
}
