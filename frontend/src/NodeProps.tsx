import { useEffect, useRef, useState } from "react";
import { api, ApiError, NodeDetail } from "./api";
import { notify } from "./Dialog";
import { tr } from "./i18n";

// "Eigenschaften bearbeiten" in the action bar of a page, file or map: title, description, tags and (with publish right) status.
// The info box with created / last changed lives in the "Versionen" tab (Meta in NodeView.tsx).
export function PropsButton({ node, onSaved }: { node: NodeDetail; onSaved: (n: NodeDetail) => void }) {
  const [open, setOpen] = useState(false);
  if (!node.permissions.write) return null;
  return (
    <>
      <button onClick={() => setOpen(true)}>{tr("Eigenschaften bearbeiten")}</button>
      {open && <PropsDialog node={node} onSaved={onSaved} onClose={() => setOpen(false)} />}
    </>
  );
}

function PropsDialog({ node, onSaved, onClose }: { node: NodeDetail; onSaved: (n: NodeDetail) => void; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [title, setTitle] = useState(node.title);
  const [description, setDescription] = useState(node.description);
  const [tags, setTags] = useState(node.tags.join(", "));
  const [status, setStatus] = useState(node.status);
  const [busy, setBusy] = useState(false);
  useEffect(() => ref.current?.showModal(), []);
  const hasStatus = (node.kind === "page" || node.kind === "file") && node.permissions.publish;

  return (
    <dialog ref={ref} className="dialog modal props-dialog" aria-label={tr("Eigenschaften")} onClose={onClose}>
      <h2>{tr("Eigenschaften")}</h2>
      <form onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        try {
          const body: Record<string, unknown> = { title, description, tags: tags.split(",") };
          if (hasStatus && status !== node.status) body.status = status;
          onSaved(await api<NodeDetail>(`/api/nodes/${node.id}`, { method: "PATCH", body }));
          ref.current?.close();
        } catch (err) {
          notify(err instanceof ApiError ? err.message : tr("Speichern fehlgeschlagen."));
          setBusy(false);
        }
      }}>
        <label>{tr("Titel")}<input value={title} onChange={(e) => setTitle(e.target.value)} required /></label>
        <label>{tr("Beschreibung")}<textarea rows={3} value={description} onChange={(e) => setDescription(e.target.value)} /></label>
        <label>{tr("Tags (mit Komma getrennt)")}<input value={tags} onChange={(e) => setTags(e.target.value)} /></label>
        {hasStatus && (
          <label>{tr("Status")}
            <select value={status} onChange={(e) => setStatus(e.target.value as typeof status)}>
              <option value="draft">{tr("Entwurf")}</option>
              <option value="published">{tr("Veröffentlicht")}</option>
            </select>
          </label>
        )}
        <div className="actions">
          <button type="button" onClick={() => ref.current?.close()}>{tr("Abbrechen")}</button>
          <button type="submit" className="primary" disabled={busy}>{tr("Speichern")}</button>
        </div>
      </form>
    </dialog>
  );
}
