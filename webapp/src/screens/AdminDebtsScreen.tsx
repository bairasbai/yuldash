// ================================================================
//  Долги по комиссии → /admin/debts (RequireAdmin). Есть только в вебе:
//  в приложении этот раздел живёт внутри «Заявок на оплату», откуда и
//  берём карточку DebtCard, чтобы вид был один.
//  GET /admin/debts + confirm / reject / forgive.
//
//  Водитель заявил «оплатил» — админ подтверждает, что деньги пришли.
//  Третья кнопка, «Списать», появилась не для удобства: без неё
//  водитель оставался должен комиссию за поездку, где пассажир ему
//  не заплатил. Технически можно было «подтвердить» несуществующую
//  оплату, но это враньё в отчётах — здесь долг гасится честно и
//  с причиной.
// ================================================================
import { useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { getSessionGeneration } from "../api/client";
import { fetchAdminDebts } from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { AdminIntro, AdminStatCard, ListedEmpty, ListedError, ListedLoading } from "../components/adminUi";
import { DebtCard } from "./AdminPaymentRequestsScreen";
import { kopExactLabel } from "../utils/format";

import { subscribeSessionChanges } from "../utils/sessionCredentials";
import { isAdminDebtList, useAdminDebtActions, useAdminQueueLifetime, useAdminQueueRead } from "../utils/adminPaymentQueue";

export default function AdminDebtsScreen() {
  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  return <AdminDebtsSession key={generation} generation={generation} />;
}

function AdminDebtsSession({ generation }: { generation: string }) {
  const { appText } = useLang();
  const navigate = useNavigate();
  const lifetime = useAdminQueueLifetime(generation);
  const debtsRead = useAdminQueueRead(lifetime, fetchAdminDebts, isAdminDebtList);
  const debtActions = useAdminDebtActions(lifetime);
  const state = debtsRead.state.phase;
  const rows = debtsRead.state.phase === "ready" ? debtsRead.state.data : [];
  const [note, setNote] = useState("");
  const [reviewNote, setReviewNote] = useState("");

  const total = rows.reduce((sum, r) => sum + r.amount_kop, 0);
  const header = <SubHeader title={appText("Долги по комиссии", "Комиссия бурыстары")} onBack={() => navigate(-1)} />;

  if (lifetime.denied) {
    return (
      <>
        {header}
        <div className="alist">
          <p className="dl-hint" role="status">{appText("Доступ к заявкам на оплату закрыт.", "Түләү заявкаларына инеү ябылған.")}</p>
        </div>
      </>
    );
  }

  return (
    <>
      {header}
      <div className="alist">
        <AdminIntro>
          {appText(
            "Водитель перевёл комиссию по СБП и нажал «Я оплатил». Сверь по имени и сумме — подтверди, и такси у него разблокируется.",
            "Йөрөтөүсе комиссияны СБП аша күсереп «Мин түләнем» баҫҡан. Исем һәм сумма буйынса тикшер — раҫла, такси блокан асыла."
          )}
        </AdminIntro>

        {state === "loading" && <ListedLoading />}
        {state === "error" && <ListedError onRetry={debtsRead.reload} />}

        {state === "ready" && rows.length === 0 && (
          <ListedEmpty
            title={appText("Ожидающих оплат нет", "Көтөлгән түләүҙәр юҡ")}
            subtitle={appText(
              "Как только водитель отметит оплату комиссии — она появится здесь.",
              "Йөрөтөүсе комиссия түләүен билдәләү менән — бында күренәсәк."
            )}
          />
        )}

        {state === "ready" && rows.length > 0 && (
          <div className="astat-row">
            <AdminStatCard label={appText("Ждёт подтверждения", "Раҫлауҙы көтә")} value={kopExactLabel(total)} />
            <AdminStatCard label={appText("Водителей", "Йөрөтөүсе")} value={String(rows.length)} />
          </div>
        )}

        {note && <p className="dl-hint" role="status">{note}</p>}
        {reviewNote && <p className="dl-hint" role="status">{reviewNote}</p>}

        {state === "ready" &&
          rows.map((d) => (
            <DebtCard
              key={d.debt_id}
              debt={d}
              busy={false}
              actions={debtActions}
              isCurrent={debtsRead.isCurrent}
              onDone={(msg, needsReview) => {
                if (needsReview) setReviewNote(msg);
                else setNote(msg);
                return debtsRead.reload();
              }}
            />
          ))}

        {state === "ready" && rows.length > 0 && (
          <p className="dl-hint">
            {appText(
              "«Списать» гасит долг честно и с причиной — «подтвердить» несуществующую оплату нельзя: это врёт в отчётах.",
              "«Һүндереү» бурысты сәбәбе менән дөрөҫ яба — булмаған түләүҙе «раҫлау» ярамай: ул отчётта ялған."
            )}
          </p>
        )}
      </div>
    </>
  );
}
