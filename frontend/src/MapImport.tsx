import { useEffect, useRef, useState } from "react";
import { api, ApiError, NodeDetail } from "./api";
import { tr } from "./i18n";

interface Result { node: NodeDetail; nodes: number; notes: string[] }

/** "Karte importieren": a Findus .json export or a file of FreeMind/Freeplane (.mm), XMind (.xmind) or MindManager (.mmap) becomes a new map in the folder. */
export function MapImportDialog({ parent, title, onClose, onDone }: { parent: string; title: string; onClose: () => void; onDone: (newId: string) => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<Result | null>(null);
  useEffect(() => ref.current?.showModal(), []);

  async function upload(file: File | undefined) {
    if (!file) return;
    setBusy(true); setError("");
    try {
      const body = new FormData();
      body.append("file", file);
      setResult(await api<Result>(`/api/nodes/${parent}/import-map`, { method: "POST", body }));
    } catch (e) {
      const f = e instanceof ApiError ? e.body?.file : null; // the API answers {"file": "text"} (or a list of texts)
      setError(e instanceof ApiError ? String(Array.isArray(f) ? f[0] : f ?? e.message) : tr("Import fehlgeschlagen."));
    }
    setBusy(false);
  }

  return (
    <dialog ref={ref} className="dialog modal" aria-label={tr("Karte importieren")} onClose={onClose}>
      <h2>{tr("Karte importieren")}</h2>
      {!result ? (
        <>
          <p className="muted">{tr("Ziel: {folder}. Findus-Export (.json) oder eine Datei aus FreeMind/Freeplane (.mm), XMind (.xmind) oder MindManager (.mmap), höchstens 5 MB.", { folder: title })}</p>
          <input type="file" accept=".json,.mm,.xmind,.mmap" disabled={busy} aria-label={tr("Datei wählen")} onChange={(e) => void upload(e.target.files?.[0])} />
          {busy && <p className="muted">{tr("Importiere …")}</p>}
          {error && <p className="error" role="alert">{String(error)}</p>}
          <div className="actions"><button type="button" onClick={() => ref.current?.close()}>{tr("Abbrechen")}</button></div>
        </>
      ) : (
        <>
          <p>{tr("„{title}“ wurde importiert ({n} Knoten).", { title: result.node.title, n: String(result.nodes) })}</p>
          {result.notes.length > 0 && (<><p className="muted">{tr("Nicht übernommen:")}</p><ul>{result.notes.map((n) => <li key={n}>{n}</li>)}</ul></>)}
          <div className="actions">
            <button type="button" onClick={() => ref.current?.close()}>{tr("Schließen")}</button>
            <button type="button" className="primary" onClick={() => { onDone(result.node.id); ref.current?.close(); }}>{tr("Karte öffnen")}</button>
          </div>
        </>
      )}
    </dialog>
  );
}
