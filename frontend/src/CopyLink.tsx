import { notify } from "./Dialog";
import { tr } from "./i18n";

// "Link kopieren": a direct address built from the object id (rename and move do not break it). It grants nothing: whoever opens it
// needs the usual rights, otherwise they get the "Keine Berechtigung" page (NoAccess).
export const nodeLink = (id: string) => `${location.origin}/n/${id}`;

// Straight into the clipboard, no window: the Clipboard API where it exists (HTTPS), else a hidden textarea and execCommand (plain HTTP).
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch { /* fall back */ }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.cssText = "position:fixed;top:0;left:0;opacity:0;pointer-events:none";
  document.body.appendChild(ta);
  const active = document.activeElement as HTMLElement | null;
  ta.select();
  try { return document.execCommand("copy"); } catch { return false; }
  finally { ta.remove(); active?.focus?.(); }
}

export function CopyLink({ id }: { id: string }) {
  async function copy() {
    if (await copyText(nodeLink(id))) notify(tr("Link kopiert"), false);
    else notify(tr("Kopieren nicht möglich"));
  }
  return <button type="button" onClick={copy}>{tr("Link kopieren")}</button>;
}

/** Shown for every node that cannot be opened (no right or it does not exist): the same page, nothing about the object. */
export function NoAccess({ onHome }: { onHome: () => void }) {
  return (
    <section className="no-access" role="alert">
      <h1>{tr("Keine Berechtigung")}</h1>
      <p>{tr("Für diesen Inhalt hast du keine Berechtigung. Bitte den Administrator um Berechtigung, oder den Ersteller bzw. Besitzer, das Dokument intern für dich freizugeben.")}</p>
      <p><a className="button primary" href="/" onClick={(e) => { e.preventDefault(); onHome(); }}>{tr("Zur Übersicht")}</a></p>
    </section>
  );
}
