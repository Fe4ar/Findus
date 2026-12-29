import { useEffect, useMemo, useState } from "react";
import { api, formatDate, Kind } from "./api";
import { Icon } from "./Icons";
import { tr } from "./i18n";

interface FullHit {
  id: string;
  kind: Kind;
  title: string;
  path: string;
  snippet: string;
  group?: string;
  created_at: string;
  updated_at: string;
  author: string;
  tags: string[];
}

interface FullResult {
  hits: FullHit[];
  total: number;
  has_more: boolean;
}

const KIND_LABEL: Record<string, string> = { folder: "Ordner", page: "Seite", file: "Datei", map: "Karte" };
const KIND_ICON: Record<string, "folder" | "fileText" | "mindmap"> = { folder: "folder", page: "fileText", file: "fileText", map: "mindmap" };
const PAGE_SIZE = 20;

function Snippet({ text }: { text: string }) {
  return <>{text.split(/(\x02[^\x03]*\x03)/).map((part, i) => (part.startsWith("\x02") ? <mark key={i}>{part.slice(1, -1)}</mark> : part))}</>;
}

/** The full search page (/suche): a large search field, a results list with the key filters visible and the rest
 * tucked under "Erweiterte Filter", and pagination over every match (not just the top 30 the quick search shows). */
export function SearchPage({ path, onSelect, teams = [], hasPrivate = false }: {
  path: string; onSelect: (id: string) => void; teams?: { id: number; name: string }[]; hasPrivate?: boolean;
}) {
  const initialQ = useMemo(() => new URLSearchParams(path.split("?")[1] || "").get("q") ?? "", [path]);
  const [q, setQ] = useState(initialQ);
  const [kinds, setKinds] = useState<string[]>([]);
  const [scopes, setScopes] = useState<string[]>([]);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [createdFrom, setCreatedFrom] = useState("");
  const [createdTo, setCreatedTo] = useState("");
  const [updatedFrom, setUpdatedFrom] = useState("");
  const [updatedTo, setUpdatedTo] = useState("");
  const [author, setAuthor] = useState("");
  const [tags, setTags] = useState("");
  const [ext, setExt] = useState("");
  const [sort, setSort] = useState<"relevance" | "date" | "title">("relevance");
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<FullResult | null>(null);
  const [loading, setLoading] = useState(false);

  // A new "/suche?q=…" from the quick search (or a tab switch) takes over the query; everything else keeps the filters as set.
  useEffect(() => setQ(initialQ), [initialQ]);
  // Any filter change starts back at page 1.
  useEffect(() => setPage(0), [q, kinds, scopes, createdFrom, createdTo, updatedFrom, updatedTo, author, tags, ext, sort]);

  const params = useMemo(() => {
    const p = new URLSearchParams();
    p.set("q", q);
    kinds.forEach((k) => p.append("kind", k));
    scopes.forEach((s) => p.append("scope", s));
    if (createdFrom) p.set("created_from", createdFrom);
    if (createdTo) p.set("created_to", createdTo);
    if (updatedFrom) p.set("updated_from", updatedFrom);
    if (updatedTo) p.set("updated_to", updatedTo);
    if (author.trim()) p.set("author", author.trim());
    tags.split(",").map((t) => t.trim()).filter(Boolean).forEach((t) => p.append("tag", t));
    if (ext.trim()) p.set("ext", ext.trim());
    p.set("sort", sort);
    p.set("page", String(page));
    p.set("page_size", String(PAGE_SIZE));
    return p;
  }, [q, kinds, scopes, createdFrom, createdTo, updatedFrom, updatedTo, author, tags, ext, sort, page]);

  useEffect(() => {
    if (!q.trim()) { setResult(null); return; }
    let stale = false;
    setLoading(true);
    const t = setTimeout(() => {
      api<FullResult>(`/api/search/full?${params.toString()}`).then((r) => { if (!stale) setResult(r); })
        .finally(() => { if (!stale) setLoading(false); });
    }, 250);
    return () => { stale = true; clearTimeout(t); };
  }, [params]); // eslint-disable-line react-hooks/exhaustive-deps

  const toggleKind = (k: string) => setKinds((cur) => (cur.includes(k) ? cur.filter((x) => x !== k) : [...cur, k]));
  const toggleScope = (id: string) => setScopes((cur) => (id === "all" ? [] : cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]));
  const scopeChips = [{ id: "all", label: tr("Alles") }, ...(hasPrivate ? [{ id: "private", label: tr("Privat") }] : []), ...teams.map((t) => ({ id: `team:${t.id}`, label: t.name }))];

  const totalPages = result ? Math.max(1, Math.ceil(result.total / PAGE_SIZE)) : 1;

  return (
    <div className="search-page">
      <h1>{tr("Suche")}</h1>
      <div className="search-page-box">
        <Icon name="search" size={20} />
        <input type="search" className="search-page-input" autoFocus value={q} placeholder={tr("Suchbegriff …")}
          aria-label={tr("Volltextsuche")} onChange={(e) => setQ(e.target.value)} />
      </div>
      <div className="search-page-filters">
        <span className="search-scopes" role="group" aria-label={tr("Typ")}>
          {(["page", "folder", "map", "file"] as const).map((k) => (
            <button key={k} type="button" className={`chip${kinds.includes(k) ? " on" : ""}`} aria-pressed={kinds.includes(k)}
              onClick={() => toggleKind(k)}>{tr(KIND_LABEL[k])}</button>
          ))}
        </span>
        {scopeChips.length > 2 && (
          <span className="search-scopes" role="group" aria-label={tr("Bereich")}>
            {scopeChips.map((c) => (
              <button key={c.id} type="button" className={`chip${(c.id === "all" ? !scopes.length : scopes.includes(c.id)) ? " on" : ""}`}
                aria-pressed={c.id === "all" ? !scopes.length : scopes.includes(c.id)} onClick={() => toggleScope(c.id)}>{c.label}</button>
            ))}
          </span>
        )}
        <label className="search-sort">
          {tr("Sortierung")}
          <select value={sort} onChange={(e) => setSort(e.target.value as typeof sort)}>
            <option value="relevance">{tr("Relevanz")}</option>
            <option value="date">{tr("Datum")}</option>
            <option value="title">{tr("Titel")}</option>
          </select>
        </label>
      </div>
      <details className="search-advanced" open={advancedOpen} onToggle={(e) => setAdvancedOpen(e.currentTarget.open)}>
        <summary>{tr("Erweiterte Filter")}</summary>
        <div className="search-advanced-grid">
          <label>{tr("Erstellt von")}<input type="date" value={createdFrom} onChange={(e) => setCreatedFrom(e.target.value)} /></label>
          <label>{tr("Erstellt bis")}<input type="date" value={createdTo} onChange={(e) => setCreatedTo(e.target.value)} /></label>
          <label>{tr("Geändert von")}<input type="date" value={updatedFrom} onChange={(e) => setUpdatedFrom(e.target.value)} /></label>
          <label>{tr("Geändert bis")}<input type="date" value={updatedTo} onChange={(e) => setUpdatedTo(e.target.value)} /></label>
          <label>{tr("Ersteller/Autor")}<input type="text" value={author} onChange={(e) => setAuthor(e.target.value)} placeholder={tr("Benutzername")} /></label>
          <label>{tr("Tags")}<input type="text" value={tags} onChange={(e) => setTags(e.target.value)} placeholder={tr("mit Komma getrennt")} /></label>
          <label>{tr("Dateityp")}<input type="text" value={ext} onChange={(e) => setExt(e.target.value)} placeholder="pdf" /></label>
        </div>
      </details>

      {!q.trim() && <p className="muted">{tr("Suchbegriff eingeben.")}</p>}
      {q.trim() && (
        <>
          <p className="muted search-page-count">
            {loading ? tr("Suche läuft …") : result ? tr("{n} Treffer{more}", { n: result.total, more: result.has_more ? "+" : "" }) : ""}
          </p>
          <ul className="search-page-results">
            {result?.hits.length === 0 && <li className="muted">{tr("Keine Treffer.")}</li>}
            {result?.hits.map((h) => (
              <li key={h.id} className="search-page-hit" onClick={() => onSelect(h.id)}>
                <span className="search-page-hit-icon"><Icon name={KIND_ICON[h.kind] ?? "fileText"} /></span>
                <div className="search-page-hit-body">
                  <div className="search-page-hit-top">
                    <strong>{h.title}</strong>
                    <span className="badge">{tr(KIND_LABEL[h.kind] ?? h.kind)}</span>
                  </div>
                  {h.path && <div className="muted search-page-hit-path">{h.path}</div>}
                  {h.snippet && <div className="snippet"><Snippet text={h.snippet} /></div>}
                  <div className="muted search-page-hit-meta">
                    {tr("Geändert {date}", { date: formatDate(h.updated_at) })}
                    {h.author && ` · ${tr("von {author}", { author: h.author })}`}
                    {h.tags.length > 0 && ` · ${h.tags.join(", ")}`}
                  </div>
                </div>
              </li>
            ))}
          </ul>
          {result && result.total > PAGE_SIZE && (
            <div className="search-page-pager">
              <button type="button" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>{tr("Zurück")}</button>
              <span className="muted">{tr("Seite {page} von {total}", { page: page + 1, total: totalPages })}</span>
              <button type="button" disabled={page + 1 >= totalPages} onClick={() => setPage((p) => p + 1)}>{tr("Weiter")}</button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
