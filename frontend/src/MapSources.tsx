import { useEffect, useRef, useState } from "react";
import { api, ApiError, NodeDetail, NodeSummary } from "./api";
import { notify } from "./Dialog";
import { Icon } from "./Icons";
import { tr } from "./i18n";

export type Marks = Record<string, boolean>;
const KINDS = ["folder", "page", "map"];

/** Selection tree for "map from existing folders": tick folders (their whole branch comes along) and pages. A mark on a node says true (branch in) or
 *  false (branch cut out); the nearest mark at or above a node decides, like on the server (core/map_sync.py). */
export function SourceTree({ areaId, marks, onChange }: { areaId: string; marks: Marks; onChange: (m: Marks) => void }) {
  const parents = useRef<Record<string, string>>({}); // child id -> parent id, filled as branches load
  const effective = (id: string): boolean => {
    for (let cur: string | undefined = id; cur; cur = parents.current[cur]) if (cur in marks) return marks[cur];
    return false;
  };
  const toggle = (id: string) => {
    const now = effective(id), next: Marks = { ...marks };
    const below = (x: string): boolean => { for (let cur: string | undefined = parents.current[x]; cur; cur = parents.current[cur]) if (cur === id) return true; return false; };
    for (const k of Object.keys(next)) if (below(k)) delete next[k]; // marks inside the branch no longer matter
    delete next[id];
    const inherited = (() => { for (let cur: string | undefined = parents.current[id]; cur; cur = parents.current[cur]) if (cur in next) return next[cur]; return false; })();
    if (!now) { if (!inherited) next[id] = true; }   // ticking: a mark is needed unless the branch above is in anyway
    else if (inherited) next[id] = false;             // unticking inside a ticked branch cuts it out
    onChange(next);
  };
  return <ul className="src-tree" role="tree"><Level parent={areaId} depth={0} parents={parents} effective={effective} toggle={toggle} /></ul>;
}

function Level({ parent, depth, parents, effective, toggle }: { parent: string; depth: number; parents: React.MutableRefObject<Record<string, string>>; effective: (id: string) => boolean; toggle: (id: string) => void }) {
  const [rows, setRows] = useState<NodeSummary[] | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  useEffect(() => {
    api<NodeSummary[]>(`/api/tree?parent=${parent}`).then((r) => {
      const keep = r.filter((x) => KINDS.includes(x.kind));
      keep.forEach((x) => { parents.current[x.id] = parent; });
      setRows(keep);
    }).catch(() => setRows([]));
  }, [parent, parents]);
  if (!rows) return <li className="muted src-loading">{tr("Lade …")}</li>;
  if (!rows.length && depth === 0) return <li className="muted">{tr("Keine Ordner oder Seiten.")}</li>;
  return (
    <>
      {rows.map((r) => (
        <li key={r.id} role="treeitem" aria-expanded={r.kind === "folder" ? !!open[r.id] : undefined}>
          <div className="src-row" style={{ paddingLeft: depth * 16 }}>
            {r.kind === "folder" ? <button type="button" className={`twisty${open[r.id] ? " open" : ""}`} aria-label={open[r.id] ? tr("Zuklappen") : tr("Aufklappen")} onClick={() => setOpen({ ...open, [r.id]: !open[r.id] })}><Icon name="chevron" size={14} /></button> : <span className="twisty-space" />}
            <label><input type="checkbox" checked={effective(r.id)} onChange={() => toggle(r.id)} aria-label={r.title} />
              <Icon name={r.kind === "folder" ? "folder" : r.kind === "map" ? "mindmap" : "fileText"} size={14} /> {r.title}</label>
          </div>
          {r.kind === "folder" && open[r.id] && <ul role="group"><Level parent={r.id} depth={depth + 1} parents={parents} effective={effective} toggle={toggle} /></ul>}
        </li>
      ))}
    </>
  );
}

/** The area (top level node) a node belongs to: where the selection tree starts. */
export async function areaOf(nodeId: string): Promise<string> {
  const n = await api<NodeDetail>(`/api/nodes/${nodeId}`);
  return n.breadcrumb.length ? n.breadcrumb[0].id : n.id;
}

/** "Neue Karte": a name and, optionally, the folders and pages the map is built from (and kept in line with). */
export function NewMapDialog({ parent, title, onClose, onCreated }: { parent: string; title: string; onClose: () => void; onCreated: (id: string) => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [name, setName] = useState("");
  const [fromFolders, setFromFolders] = useState(false);
  const [area, setArea] = useState<string | null>(null);
  const [marks, setMarks] = useState<Marks>({});
  const [busy, setBusy] = useState(false);
  useEffect(() => ref.current?.showModal(), []);
  useEffect(() => { if (fromFolders && !area) areaOf(parent).then(setArea).catch(() => setArea(parent)); }, [fromFolders, area, parent]);
  const picked = Object.values(marks).some(Boolean);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setBusy(true);
    try {
      const n = await api<NodeDetail>("/api/nodes", { method: "POST", body: { kind: "map", title: name.trim(), parent, ...(fromFolders && picked ? { sync: { marks } } : {}) } });
      onCreated(n.id);
      ref.current?.close();
    } catch (err) {
      notify(err instanceof ApiError ? err.message : tr("Anlegen fehlgeschlagen."));
      setBusy(false);
    }
  }

  return (
    <dialog ref={ref} className="dialog modal new-map" aria-label={tr("Neue Karte")} onClose={onClose}>
      <form onSubmit={submit}>
        <h2>{tr("Neue Karte")}</h2>
        <p className="muted">{tr("In: {folder}", { folder: title })}</p>
        <label>{tr("Name")}<input value={name} onChange={(e) => setName(e.target.value)} autoFocus required /></label>
        <label className="check"><input type="checkbox" checked={fromFolders} onChange={(e) => setFromFolders(e.target.checked)} /> {tr("Bestehende Ordner verwenden")}</label>
        {fromFolders && (
          <>
            <p className="muted">{tr("Haken setzen: ein Ordner bringt seine ganze Struktur mit, Seiten sind die Blätter. Die Karte passt sich an, wenn sich Ordner und Seiten ändern; eigene Knoten kannst du zusätzlich anlegen.")}</p>
            <div className="src-box">{area ? <SourceTree areaId={area} marks={marks} onChange={setMarks} /> : <p className="muted">{tr("Lade …")}</p>}</div>
          </>
        )}
        <div className="actions">
          <button type="button" onClick={() => ref.current?.close()}>{tr("Abbrechen")}</button>
          <button type="submit" className="primary" disabled={busy || !name.trim() || (fromFolders && !picked)}>{tr("Anlegen")}</button>
        </div>
      </form>
    </dialog>
  );
}

/** Change which folders and pages an existing map is built from. */
export function SourceDialog({ mapId, marks, onClose, onApply }: { mapId: string; marks: Marks; onClose: () => void; onApply: (m: Marks) => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const [area, setArea] = useState<string | null>(null);
  const [cur, setCur] = useState<Marks>(marks);
  useEffect(() => ref.current?.showModal(), []);
  useEffect(() => { areaOf(mapId).then(setArea).catch(() => setArea(null)); }, [mapId]);
  return (
    <dialog ref={ref} className="dialog modal new-map" aria-label={tr("Ordnerauswahl ändern")} onClose={onClose}>
      <h2>{tr("Ordnerauswahl ändern")}</h2>
      <p className="muted">{tr("Die Änderung wirkt nach dem Speichern der Karte.")}</p>
      <div className="src-box">{area ? <SourceTree areaId={area} marks={cur} onChange={setCur} /> : <p className="muted">{tr("Lade …")}</p>}</div>
      <div className="actions">
        <button type="button" onClick={() => ref.current?.close()}>{tr("Abbrechen")}</button>
        <button type="button" className="primary" onClick={() => { onApply(cur); ref.current?.close(); }}>{tr("Übernehmen")}</button>
      </div>
    </dialog>
  );
}
