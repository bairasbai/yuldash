import { useEffect, useRef, useState } from "react";
import { getSessionGeneration, ApiError } from "../api/client";
import { fetchTaxiApplication, updateTaxiDocuments, type TaxiApplication, type TaxiDocsInput } from "../api/instant";
import { uploadDoc } from "../api/driver";
import { useLang } from "../i18n/lang";
import { confirmSaved } from "../utils/taxiAdmission";

type SaveDocuments = (id: number, dates: TaxiDocsInput, photo?: File) => Promise<TaxiApplication | null>;

function needsNewFile(error: unknown): error is ApiError {
  return error instanceof ApiError && [400, 403, 404, 409].includes(error.status);
}

export function useTaxiDocumentsMutation(setBusy: (busy: boolean) => void): SaveDocuments {
  const generation = useRef(getSessionGeneration()).current;
  const mounted = useRef(false);
  const writing = useRef(false);
  const pendingPhoto = useRef<{ id: number; file: File; url: string } | null>(null);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  async function saveDocuments(id: number, dates: TaxiDocsInput, photo?: File) {
    const isCurrent = () => mounted.current && getSessionGeneration() === generation;
    if (!isCurrent() || writing.current) return null;
    writing.current = true;
    setBusy(true);
    try {
      const read = () => fetchTaxiApplication(undefined, generation);
      let uploaded = pendingPhoto.current;
      if (photo && uploaded?.file === photo && uploaded.id === id) {
        const latest = await read();
        if (!isCurrent()) return null;
        if (latest.id !== id) throw new ApiError(409, "");
        if (typeof latest.osago_photo_required !== "boolean") throw new Error("Incomplete taxi application");
        if (!latest.osago_photo_required) {
          if (latest.osago_url !== uploaded.url) throw new ApiError(409, "");
          pendingPhoto.current = null;
          return latest;
        }
      } else if (photo) {
        const { url } = await uploadDoc(photo, undefined, generation);
        if (!isCurrent()) return null;
        uploaded = { id, file: photo, url };
        pendingPhoto.current = uploaded;
      }
      const body = photo && uploaded ? { ...dates, osago_url: uploaded.url } : dates;
      const updated = await confirmSaved(
        () => updateTaxiDocuments(body, generation),
        read,
        value => value.id === id && typeof value.osago_photo_required === "boolean" &&
          Object.entries(body).every(([key, expected]) => value[key as keyof TaxiApplication] === expected) &&
          (!photo || !value.osago_photo_required),
        isCurrent,
      );
      if (photo) pendingPhoto.current = null;
      return isCurrent() ? updated : null;
    } catch (error) {
      if (photo && needsNewFile(error)) pendingPhoto.current = null;
      if (isCurrent()) throw error;
      return null;
    } finally {
      writing.current = false;
      if (isCurrent()) setBusy(false);
    }
  }

  return saveDocuments;
}

export function TaxiPolicyPhoto({ app, busy, saveDocuments, onSaved }: {
  app: TaxiApplication;
  busy: boolean;
  saveDocuments: SaveDocuments;
  onSaved: (app: TaxiApplication) => void;
}) {
  const { appText } = useLang();
  const input = useRef<HTMLInputElement>(null);
  const lastFile = useRef<File | null>(null);
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null);

  async function attach(file: File) {
    lastFile.current = file;
    setNote(null);
    try {
      const updated = await saveDocuments(app.id, {}, file);
      if (!updated) return;
      lastFile.current = null;
      onSaved(updated);
      setNote({ ok: true, text: appText("Фото полиса подтверждено", "Полис фотоһы раҫланды") });
    } catch (error) {
      const replace = needsNewFile(error);
      if (replace) lastFile.current = null;
      setNote({
        ok: false,
        text: replace
          ? error.message || appText("Полис изменился. Выбери новое фото ОСАГО.", "Полис үҙгәрҙе. ОСАГО-ның яңы фотоһын һайла.")
          : appText("Не удалось подтвердить сохранение фото. Попробуй ещё раз.", "Фотоның һаҡланыуын раҫлап булманы. Ҡабат ҡара."),
      });
    }
  }

  return (
    <>
      {app.osago_photo_required && (
        <>
          <button type="button" className="btn-primary" disabled={busy} onClick={() => {
            if (lastFile.current) void attach(lastFile.current);
            else input.current?.click();
          }}>
            {busy ? appText("Подожди…", "Көтөп тор…") : lastFile.current
              ? appText("Проверить сохранение", "Һаҡланыуын тикшереү")
              : appText("Прикрепить фото нового ОСАГО", "Яңы ОСАГО фотоһын беркетеү")}
          </button>
          <input ref={input} type="file" accept="image/*" hidden disabled={busy}
            onChange={event => {
              const file = event.currentTarget.files?.[0];
              event.currentTarget.value = "";
              if (file) void attach(file);
            }} />
        </>
      )}
      {note && (
        <div className={"docs-notice" + (note.ok ? "" : " is-error")} role={note.ok ? "status" : "alert"}>
          {note.text}
        </div>
      )}
    </>
  );
}
