// ================================================================
//  «Недавние адреса» — список, который копится сам.
//  Зеркало Android SavedPlacesScreen.kt + places.py:
//  GET/POST /places/recent, DELETE /places/recent/{id}, DELETE /places/recent.
//
//  Почему это не украшение. Список складывается из каждого заказа,
//  и человек его не выбирал: там оседают адрес больницы, дом бывшего,
//  работа, с которой ушёл. Право убрать оттуда строку — обязательная
//  часть, а не удобство. Кнопка «очистить всё» нужна отдельно: когда
//  телефон отдают в чужие руки, чистить по одной — десять жестов
//  вместо одного.
//
//  В вебе не было ни списка, ни удаления: адреса копились на сервере
//  и удалить их из браузера было нельзя (сверка с Android, 2026-08-30).
// ================================================================
import { useCallback, useEffect, useRef, useState } from "react";
import { useLang } from "../i18n/lang";
import { ApiError } from "../api/client";
import {
  clearRecentPlaces,
  deleteRecentPlace,
  fetchRecentPlaces,
  type RecentPlace,
} from "../api/places";
import { IconPin, IconTrash } from "./Icons";

export default function RecentPlaces() {
  const { appText } = useLang();
  const [rows, setRows] = useState<RecentPlace[]>([]);
  const [busy, setBusy] = useState(false);
  const [ask, setAsk] = useState(false);
  const [deleteFailed, setDeleteFailed] = useState(false);
  const lifetime = useRef<AbortController | null>(null);
  const deleting = useRef(false);

  const load = useCallback((signal?: AbortSignal) => {
    fetchRecentPlaces(signal)
      .then(setRows)
      .catch(() => {
        /* нет ручки / нет сети — блока просто не будет */
      });
  }, []);

  useEffect(() => {
    const ac = new AbortController();
    lifetime.current = ac;
    load(ac.signal);
    return () => ac.abort();
  }, [load]);

  async function remove(id?: number) {
    const signal = lifetime.current?.signal;
    if (!signal || signal.aborted || deleting.current) return;
    deleting.current = true;
    setBusy(true);
    setDeleteFailed(false);
    try {
      if (id === undefined) {
        await clearRecentPlaces();
        if (!signal.aborted) {
          setRows([]);
          setAsk(false);
        }
      } else {
        await deleteRecentPlace(id);
        if (!signal.aborted) setRows((prev) => prev.filter((row) => row.id !== id));
      }
    } catch (error) {
      if (id !== undefined && error instanceof ApiError && error.status === 404 && !signal.aborted) {
        const current = await fetchRecentPlaces(signal).catch(() => undefined);
        if (!signal.aborted && current && !current.some((row) => row.id === id)) {
          setRows(current);
          return;
        }
      }
      if (!signal.aborted) setDeleteFailed(true);
    } finally {
      deleting.current = false;
      if (!signal.aborted) setBusy(false);
    }
  }

  if (rows.length === 0) return null;

  return (
    <>
      <h2 className="section-title">{appText("Недавние адреса", "Һуңғы адрестар")}</h2>
      <p className="taxi-note" style={{ marginTop: 0 }}>
        {appText(
          "Складываются сами из твоих заказов. Любой можно убрать — это твоя история, а не наша.",
          "Заказдарыңдан үҙҙәре йыйыла. Теләһә ҡайһыһын алып ташларға була — был һинең тарихың, беҙҙеке түгел."
        )}
      </p>

      <div className="list">
        {rows.map((r) => (
          <div key={r.id} className="list-row">
            <span className="list-row__icon">
              <IconPin size={18} />
            </span>
            <div className="list-row__main">
              <div className="list-row__title">{r.address}</div>
            </div>
            <button
              type="button"
              className="icon-btn"
              aria-label={appText("Убрать адрес", "Адресты алып ташлау")}
              disabled={busy}
              onClick={() => void remove(r.id)}
            >
              <IconTrash size={18} />
            </button>
          </div>
        ))}
      </div>

      {deleteFailed && (
        <p className="auth__error" role="alert">
          {appText("Не удалось удалить. Повтори.", "Юйып булманы. Ҡабатла.")}
        </p>
      )}

      {!ask ? (
        <button
          type="button"
          className="link-btn link-btn--quiet"
          disabled={busy}
          onClick={() => {
            setDeleteFailed(false);
            setAsk(true);
          }}
        >
          {appText("Очистить все недавние", "Барлыҡ һуңғыларҙы таҙартыу")}
        </button>
      ) : (
        <div className="act-card act-card--warn">
          <div className="act-card__title">
            {appText("Очистить историю адресов?", "Адрестар тарихын таҙартырғамы?")}
          </div>
          <p className="act-card__text">
            {appText(
              "Уберём все недавние точки. Сохранённые адреса (Дом, Работа) останутся.",
              "Барлыҡ һуңғы нөктәләрҙе алып ташлайбыҙ. Һаҡланған адрестар (Өй, Эш) ҡала."
            )}
          </p>
          <div className="act-card__actions">
            <button
              type="button"
              className="btn-danger"
              disabled={busy}
              onClick={() => void remove()}
            >
              {appText("Очистить", "Таҙартыу")}
            </button>
            <button
              type="button"
              className="btn-ghost"
              onClick={() => {
                setDeleteFailed(false);
                setAsk(false);
              }}
              disabled={busy}
            >
              {appText("Оставить", "Ҡалдырыу")}
            </button>
          </div>
        </div>
      )}
    </>
  );
}
