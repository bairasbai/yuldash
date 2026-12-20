// ================================================================
//  Жалобы на цену → /admin/price-complaints (RequireAdmin). Есть только в вебе:
//  в приложении список живёт внизу «Пульса такси», откуда и берём PriceComplaintCard.
//  GET /admin/price-complaints?limit= — что людям непонятно или дорого в счёте.
//  Координат и адресов здесь нет: только сумма, причина, слова человека и строки счёта.
// ================================================================
import { useEffect, useState, useSyncExternalStore } from "react";
import { useNavigate } from "react-router-dom";
import { useLang } from "../i18n/lang";
import { ApiError, getSessionGeneration } from "../api/client";
import { fetchPriceComplaints, type PriceComplaint } from "../api/admin";
import { SubHeader } from "./ConsentsScreen";
import { AdminIntro, ListedEmpty, ListedError, ListedLoading } from "../components/adminUi";
import { PriceComplaintCard } from "./AdminTaxiPulseScreen";
import { IconCheck } from "../components/Icons";
import { subscribeSessionChanges } from "../utils/sessionCredentials";

type ComplaintRead = {
  generation: string;
  reloadKey: number;
  rows: PriceComplaint[] | null;
};

export default function AdminPriceComplaintsScreen() {
  const { appText } = useLang();
  const navigate = useNavigate();

  const generation = useSyncExternalStore(subscribeSessionChanges, getSessionGeneration);
  const [reply, setReply] = useState<ComplaintRead | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const current = reply?.generation === generation && reply.reloadKey === reloadKey ? reply : null;

  useEffect(() => {
    if (!generation || generation !== getSessionGeneration()) return;
    const controller = new AbortController();
    const { signal } = controller;
    const finish = (rows: PriceComplaint[] | null) => {
      if (!signal.aborted && generation === getSessionGeneration()) {
        setReply({ generation, reloadKey, rows });
      }
    };
    fetchPriceComplaints(100, signal)
      .then((r) => finish(r.items ?? []))
      .catch((e) => {
        if (e?.name !== "AbortError") finish(e instanceof ApiError && e.status === 404 ? [] : null);
      });
    return () => controller.abort();
  }, [generation, reloadKey]);

  return (
    <>
      <SubHeader title={appText("Жалобы на цену", "Хаҡҡа зарлар")} onBack={() => navigate(-1)} />
      <div className="alist">
        <AdminIntro>
          {appText(
            "Что людям непонятно или дорого в счёте: сумма, причина и их слова. Координат здесь нет.",
            "Кешеләргә иҫәптә нимә аңлайышһыҙ йәки ҡиммәт: сумма, сәбәп һәм уларҙың һүҙҙәре. Координаттар бында юҡ."
          )}
        </AdminIntro>

        {!current && <ListedLoading />}
        {current?.rows === null && (
          <ListedError onRetry={() => {
            if (generation === getSessionGeneration()) setReloadKey((key) => key + 1);
          }} />
        )}

        {current?.rows?.length === 0 && (
          <ListedEmpty
            icon={<IconCheck size={34} />}
            title={appText("Жалоб нет", "Зарҙар юҡ")}
            subtitle={appText(
              "Никто не спорит с ценой. Это хорошая новость — но проверяй иногда: молчат и те, кто просто ушёл.",
              "Хаҡ менән бер кем дә бәхәсләшмәй. Был яҡшы хәбәр — әммә ҡайһы саҡ ҡара: китеп барғандар ҙа өндәшмәй."
            )}
          />
        )}

        {current?.rows?.map((c) => <PriceComplaintCard key={c.id} c={c} detailed />)}
      </div>
    </>
  );
}
