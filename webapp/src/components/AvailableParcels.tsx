import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, getSessionGeneration } from "../api/client";
import { acceptParcel, fetchAvailableParcels, type Parcel } from "../api/parcels";
import { useLang } from "../i18n/lang";
import { IconShield } from "./Icons";
import { AvailableParcelCard } from "./parcelUi";
import { ErrorState, LoadingList } from "./States";

type Boot = "loading" | "ready" | "error";

export default function AvailableParcels() {
  const { appText } = useLang();
  const [boot, setBoot] = useState<Boot>("loading");
  const [items, setItems] = useState<Parcel[]>([]);
  const [notice, setNotice] = useState("");
  const [busyIds, setBusyIds] = useState<number[]>([]);
  const pending = useRef(new Set<number>());
  const reads = useRef<AbortController | null>(null);
  const generation = useRef(getSessionGeneration()).current;
  const isCurrent = useCallback((signal: AbortSignal) =>
    !signal.aborted && getSessionGeneration() === generation, [generation]);

  const load = useCallback((signal: AbortSignal) => {
    if (!isCurrent(signal)) return;
    setBoot("loading");
    fetchAvailableParcels({}, signal)
      .then((rows) => {
        if (!isCurrent(signal)) return;
        setItems(rows);
        setBoot("ready");
      })
      .catch((e) => {
        if (!isCurrent(signal) || e?.name === "AbortError") return;
        if (e instanceof ApiError && e.status === 404) {
          setItems([]);
          setBoot("ready");
        } else setBoot("error");
      });
  }, [isCurrent]);

  useEffect(() => {
    const ac = new AbortController();
    reads.current = ac;
    load(ac.signal);
    return () => ac.abort();
  }, [load]);

  function removeOffer(id: number) {
    setItems((prev) => prev.filter((item) => item.id !== id));
  }

  async function onTake(id: number) {
    const signal = reads.current?.signal;
    if (!signal || !isCurrent(signal) || pending.current.has(id)) return;
    pending.current.add(id);
    setBusyIds([...pending.current]);
    setNotice("");
    try {
      await acceptParcel(id);
      if (isCurrent(signal)) removeOffer(id);
    } catch (error) {
      if (!isCurrent(signal)) return;
      const failure = error instanceof ApiError ? error : null;
      if (failure?.status === 404) {
        removeOffer(id);
        setNotice(appText("Посылка больше недоступна.", "Был бандероль инде юҡ."));
        return;
      }
      if (failure?.status === 409 && failure.code !== "command_scope_changed") {
        const available = await fetchAvailableParcels({}, signal).catch(() => null);
        if (!isCurrent(signal)) return;
        if (available && !available.some((item) => item.id === id)) removeOffer(id);
      }
      setNotice(
        failure?.message && (failure.status === 403 || failure.status === 429)
          ? failure.message
          : appText(
              "Не получилось подтвердить, что посылка у тебя. Проверь вкладку «Везу».",
              "Бандеролде һин алдыңмы — раҫлап булманы. «Йөрөтәм» бүлеген тикшер.",
            ),
      );
    } finally {
      pending.current.delete(id);
      if (isCurrent(signal)) setBusyIds([...pending.current]);
    }
  }

  if (boot === "loading") return <LoadingList count={3} />;
  if (boot === "error") return <ErrorState onRetry={() => {
    if (reads.current) load(reads.current.signal);
  }} />;

  return (
    <>
      {notice && <p className="notice" role="status">{notice}</p>}
      {items.length === 0 ? (
        <div className="state" style={{ paddingTop: 28 }}>
          <div className="state__icon"><IconShield size={34} /></div>
          <h2>{appText("Пока нет посылок «по пути»", "Әле «юл ыңғайы» бандеролдәр юҡ")}</h2>
          <p>{appText("Как появятся заявки на твоём маршруте — покажем здесь. Помоги соседу по пути.", "Маршрутыңда заявка сыҡһа — бында күрһәтәбеҙ. Юл ыңғайы күршегә ярҙам ит.")}</p>
        </div>
      ) : (
        <div style={{ marginTop: 4 }}>
          {items.map((p) => (
            <AvailableParcelCard key={p.id} p={p} busy={busyIds.includes(p.id)} onTake={() => onTake(p.id)} />
          ))}
        </div>
      )}
    </>
  );
}
