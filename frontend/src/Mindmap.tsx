import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { api, ApiError, navigate, NodeDetail } from "./api";
import { notify } from "./Dialog";
import { LinkPicker } from "./LinkPicker";
import { SourceDialog } from "./MapSources";
import { tr } from "./i18n";
import { useDirty } from "./Tabs";
import { PropsButton } from "./NodeProps";
import { CopyLink } from "./CopyLink";

// Maps ("Karten") are mind maps: boxes with title, colour, icon and an optional link, branches left and right, plus "see also" arrows.
// Content format and limits: backend/core/maps.py.
type LinkType = "web" | "page" | "folder" | "file" | "map";
interface MLink { type: LinkType; url?: string; target?: string | null; title?: string }
interface Box { id: string; src?: string; title: string; side?: "l" | "r"; color?: string; icon?: string; collapsed?: boolean; link?: MLink; children: Box[] }
interface Cross { from: string; to: string; label: string }
interface MapContent { root: Box; cross: Cross[]; sync?: { marks: Record<string, boolean> } }

const COLORS = ["blau", "gruen", "orange", "rot", "violett", "grau"] as const;
const COLOR_LABEL: Record<string, string> = { blau: "Blau", gruen: "Grün", orange: "Orange", rot: "Rot", violett: "Violett", grau: "Grau" };
const ICON_PATH: Record<string, string> = {
  server: "M5.5 4h13A1.5 1.5 0 0 1 20 5.5v3a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 8.5v-3A1.5 1.5 0 0 1 5.5 4z M5.5 14h13a1.5 1.5 0 0 1 1.5 1.5v3a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 18.5v-3A1.5 1.5 0 0 1 5.5 14z M7.5 7h.01 M7.5 17h.01",
  storage: "M5 6c0-1.4 3.1-2.6 7-2.6s7 1.2 7 2.6-3.1 2.6-7 2.6S5 7.4 5 6z M5 6v12c0 1.4 3.1 2.6 7 2.6s7-1.2 7-2.6V6 M5 12c0 1.4 3.1 2.6 7 2.6s7-1.2 7-2.6",
  network: "M10 3h4a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1h-4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z M4 16h4a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-3a1 1 0 0 1 1-1z M16 16h4a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1h-4a1 1 0 0 1-1-1v-3a1 1 0 0 1 1-1z M12 8v4 M6 16v-4h12v4",
  cloud: "M7 18a4 4 0 0 1-.6-7.95A5.5 5.5 0 0 1 17 8.8 4.6 4.6 0 0 1 17.5 18z",
  shield: "M12 3l7 3v5.5c0 4.3-2.9 7.6-7 9.5-4.1-1.9-7-5.2-7-9.5V6z M9 12l2.2 2.2L15.5 10",
  vm: "M5 5h14a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z M8 21h8 M12 17v4",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M4 21c0-4 3.6-7 8-7s8 3 8 7",
  mail: "M4 6h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1z M3 7l9 6 9-6",
  phone: "M6 3h3l2 5-2.5 1.5a11 11 0 0 0 6 6L16 13l5 2v3a2 2 0 0 1-2 2A16 16 0 0 1 4 5a2 2 0 0 1 2-2z",
  printer: "M7 8V3h10v5 M7 17H5a1 1 0 0 1-1-1v-6a1 1 0 0 1 1-1h14a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1h-2 M7 14h10v7H7z",
  database: "M12 3l8 4-8 4-8-4z M4 12l8 4 8-4 M4 17l8 4 8-4",
  lock: "M6 11h12a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1v-8a1 1 0 0 1 1-1z M8 11V8a4 4 0 0 1 8 0v3",
};
const ICONS = Object.keys(ICON_PATH);
const LINK_PATH: Record<LinkType, string> = {
  web: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18z M3 12h18 M12 3c3 3.2 3 14.8 0 18 M12 3c-3 3.2-3 14.8 0 18",
  page: "M7 3h7l4 4v14H7z M14 3v4h4 M9.5 12h5 M9.5 15.5h5",
  file: "M7 3h7l4 4v14H7z M14 3v4h4",
  folder: "M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5z",
  map: "M12 14.6a2.6 2.6 0 1 0 0-5.2 2.6 2.6 0 0 0 0 5.2z M4.5 7.8a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6z M19.5 7.8a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6z M4.5 19.8a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6z M19.5 19.8a1.8 1.8 0 1 0 0-3.6 1.8 1.8 0 0 0 0 3.6z M10 10.6 5.8 7.2 M14 10.6l4.2-3.4 M10 13.4l-4.2 3.4 M14 13.4l4.2 3.4",
};
const LINK_LABEL: Record<LinkType, string> = { web: "Weboberfläche", page: "Findus-Seite", folder: "Findus-Ordner", file: "Findus-Datei", map: "andere Karte" };

const newId = () => Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-3);
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x));
const emptyMap = (title: string): MapContent => ({ root: { id: "r", title, children: [] }, cross: [] });
function fromNode(n: NodeDetail): MapContent {
  const c = n.content as Partial<MapContent> | null | undefined;
  return c && c.root ? { root: c.root, cross: c.cross ?? [], ...(c.sync ? { sync: c.sync } : {}) } : emptyMap(n.title);
}
function walk(b: Box, f: (x: Box, parent: Box | null, depth: number) => void, parent: Box | null = null, depth = 0) {
  f(b, parent, depth);
  b.children.forEach((c) => walk(c, f, b, depth + 1));
}
function findBox(root: Box, id: string | null) {
  let hit: { box: Box; parent: Box | null; depth: number } | null = null;
  if (id) walk(root, (box, parent, depth) => { if (box.id === id) hit = { box, parent, depth }; });
  return hit as { box: Box; parent: Box | null; depth: number } | null;
}

// ---- layout: first-level branches go right or left, every subtree stacks vertically ----
const BOX_H = 34, ROOT_H = 44, GAP = 12, COL = 56;
interface Pos { box: Box; x: number; y: number; w: number; h: number; depth: number; dir: 1 | -1 }
let measureCtx: CanvasRenderingContext2D | null = null;
function textWidth(t: string, root: boolean) {
  measureCtx ??= document.createElement("canvas").getContext("2d");
  if (!measureCtx) return t.length * 8;
  measureCtx.font = `600 ${root ? 16 : 13}px Inter, system-ui, sans-serif`;
  return measureCtx.measureText(t || " ").width;
}
function layout(root: Box) {
  const pos = new Map<string, Pos>();
  const size = (b: Box, depth: number) => ({
    w: textWidth(b.title, depth === 0) + 26 + (b.link ? 24 : 0) + (b.icon ? 24 : 0) + (depth === 0 ? 20 : 0), h: depth === 0 ? ROOT_H : BOX_H,
  });
  const slots = new Map<string, number>();
  const slot = (b: Box, depth: number): number => {
    const own = size(b, depth).h + GAP;
    const s = b.collapsed || !b.children.length ? own : Math.max(own, b.children.reduce((t, c) => t + slot(c, depth + 1), 0));
    slots.set(b.id, s);
    return s;
  };
  const depthW = (b: Box, depth: number): number => size(b, depth).w + COL + (b.collapsed || !b.children.length ? 0 : Math.max(...b.children.map((c) => depthW(c, depth + 1))));
  const place = (b: Box, edge: number, top: number, depth: number, dir: 1 | -1) => {
    const { w, h } = size(b, depth);
    const x = dir > 0 ? edge : edge - w;
    pos.set(b.id, { box: b, x, y: top + slots.get(b.id)! / 2, w, h, depth, dir });
    if (b.collapsed) return;
    let y = top + (slots.get(b.id)! - b.children.reduce((t, c) => t + slots.get(c.id)!, 0)) / 2;
    for (const c of b.children) { place(c, dir > 0 ? x + w + COL : x - COL, y, depth + 1, dir); y += slots.get(c.id)!; }
  };
  const side = (c: Box) => c.side === "l" ? "l" : "r";
  const right = root.children.filter((c) => side(c) === "r"), left = root.children.filter((c) => side(c) === "l");
  const total = (a: Box[]) => a.reduce((t, c) => t + slot(c, 1), 0);
  const hR = total(right), hL = total(left), H = Math.max(hR, hL, 300) + 180;
  const wR = Math.max(0, ...right.map((c) => depthW(c, 1))), wL = Math.max(0, ...left.map((c) => depthW(c, 1)));
  const rs = size(root, 0), cx = wL + 70 + rs.w / 2 + 20, cy = H / 2 - 40;
  pos.set(root.id, { box: root, x: cx - rs.w / 2, y: cy, w: rs.w, h: rs.h, depth: 0, dir: 1 });
  let y = cy - hR / 2; right.forEach((c) => { place(c, cx + rs.w / 2 + COL, y, 1, 1); y += slots.get(c.id)!; });
  y = cy - hL / 2; left.forEach((c) => { place(c, cx - rs.w / 2 - COL, y, 1, -1); y += slots.get(c.id)!; });
  return { pos, W: cx + rs.w / 2 + wR + 90, H };
}

// ---- drag and drop logic (pure) ----
type Drop = { kind: "into" | "before" | "after"; id: string } | { kind: "side"; side: "l" | "r" };

/** What a drop at (x, y) would do. Boxes of the dragged subtree are barred (no cycles); free canvas left or right of the centre moves a branch to that side. */
function findDrop(pos: Map<string, Pos>, root: Box, barred: Set<string>, x: number, y: number): Drop | null {
  for (const p of pos.values()) {
    if (x < p.x - 6 || x > p.x + p.w + 6 || y < p.y - p.h / 2 - 6 || y > p.y + p.h / 2 + 6) continue;
    if (barred.has(p.box.id)) return null; // over the box itself or its own branch: nothing to drop on
    if (p.depth === 0) return { kind: "into", id: p.box.id };
    const rel = (y - (p.y - p.h / 2)) / p.h;
    return { kind: rel < 0.28 ? "before" : rel > 0.72 ? "after" : "into", id: p.box.id };
  }
  const r = pos.get(root.id)!;
  if (!pos.size) return null;
  return { kind: "side", side: x < r.x + r.w / 2 ? "l" : "r" };
}

/** Moves box `id` as the drop says (mutates the cloned content). Keeps ids, so cross links stay; refuses to move the centre or into its own subtree. */
function applyDrop(c: MapContent, id: string, d: Drop) {
  const h = findBox(c.root, id);
  if (!h?.parent) return;
  const inside = new Set<string>(); walk(h.box, (b) => inside.add(b.id));
  if ("id" in d && inside.has(d.id)) return;
  const detach = () => { h.parent!.children = h.parent!.children.filter((b) => b.id !== id); };
  if (d.kind === "side") {
    detach(); h.box.side = d.side; c.root.children.push(h.box);
    return;
  }
  const t = findBox(c.root, d.id);
  if (!t) return;
  if (d.kind === "into") {
    detach(); t.box.collapsed = false;
    if (t.depth === 0) h.box.side = h.box.side ?? "r"; else delete h.box.side;
    t.box.children.push(h.box);
    return;
  }
  if (!t.parent) return;
  detach();
  const sibs = t.parent.children, i = sibs.findIndex((b) => b.id === d.id);
  if (t.depth === 1) h.box.side = t.box.side === "l" ? "l" : "r"; else delete h.box.side;
  sibs.splice(d.kind === "before" ? i : i + 1, 0, h.box);
}

function Ico({ d, x, y, s = 0.67, cls }: { d: string; x: number; y: number; s?: number; cls?: string }) {
  return <path d={d} className={cls} transform={`translate(${x},${y}) scale(${s})`} fill="none" strokeWidth={1.7 / s} strokeLinecap="round" strokeLinejoin="round" />;
}

export function MindmapView({ node, onSaved, canExport = true }: { node: NodeDetail; onSaved: (n: NodeDetail) => void; canExport?: boolean }) {
  const canWrite = node.permissions.write;
  const [content, setContent] = useState<MapContent>(() => fromNode(node));
  const [editing, setEditing] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [sel, setSel] = useState<string | null>(null);
  const [fit, setFit] = useState(true);
  const [saving, setSaving] = useState(false);
  const [picker, setPicker] = useState(false);
  const [sources, setSources] = useState(false);
  const [tip, setTip] = useState<{ x: number; y: number; text: string } | null>(null);
  const [drag, setDrag] = useState<{ id: string; x: number; y: number; dx: number; dy: number } | null>(null);
  const [drop, setDrop] = useState<Drop | null>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const [query, setQuery] = useState(""); // search state lives only here: it is never saved
  const [cur, setCur] = useState(0);
  const justDragged = useRef(false);
  const wrap = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(900);
  useDirty(editing && dirty);

  useEffect(() => { if (!editing) { setContent(fromNode(node)); setDirty(false); } }, [node.id, node.version]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(el.clientWidth));
    ro.observe(el);
    setWidth(el.clientWidth);
    return () => ro.disconnect();
  }, []);

  // ---- search: titles and link targets of all boxes, folded ones included ----
  const q = query.trim().toLowerCase();
  const matches = useMemo(() => {
    const out: string[] = [];
    if (q) walk(content.root, (b) => { if ([b.title, b.link?.type === "web" ? b.link.url : b.link?.title].join("\n").toLowerCase().includes(q)) out.push(b.id); });
    return out;
  }, [content, q]);
  // with hits: fold everything, then open only the branches that lead from the centre to a hit (a display state, content stays untouched)
  const view = useMemo(() => {
    if (!matches.length) return content;
    const c = clone(content), hit = new Set(matches), open = new Set<string>();
    const mark = (b: Box): boolean => { let has = false; for (const k of b.children) if (mark(k)) has = true; if (has) open.add(b.id); return has || hit.has(b.id); };
    mark(c.root);
    walk(c.root, (b) => { b.collapsed = b.children.length > 0 && !open.has(b.id); });
    return c;
  }, [content, matches]);
  useEffect(() => setCur(0), [q]);
  const { pos, W, H } = useMemo(() => layout(view.root), [view]);
  useEffect(() => { // bring the current hit into view
    const p = matches.length ? pos.get(matches[Math.min(cur, matches.length - 1)]) : null, cv = wrap.current;
    if (p && cv) cv.scrollTo({ left: Math.max(0, (p.x + p.w / 2) * zoom - cv.clientWidth / 2), top: Math.max(0, p.y * zoom - cv.clientHeight / 2), behavior: "smooth" });
  }, [cur, matches, pos]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { // "/" and Ctrl+F jump into the map search
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null, typing = !!t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable);
      if ((e.key === "f" && (e.ctrlKey || e.metaKey)) || (e.key === "/" && !typing && !e.ctrlKey && !e.metaKey)) { e.preventDefault(); searchRef.current?.focus(); searchRef.current?.select(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const step = (d: number) => matches.length && setCur((c) => (c + d + matches.length) % matches.length);
  const zoom = fit ? Math.max(0.75, Math.min(1, (width - 24) / W)) : 1;
  const selected = findBox(content.root, sel);

  function change(f: (c: MapContent) => void) {
    setContent((prev) => { const c = clone(prev); f(c); return c; });
    setDirty(true);
  }
  const edit = (id: string, f: (b: Box) => void) => change((c) => { const h = findBox(c.root, id); if (h) f(h.box); });

  function addChild(parentId: string) {
    const id = newId();
    change((c) => {
      const h = findBox(c.root, parentId);
      if (!h) return;
      h.box.collapsed = false;
      const child: Box = { id, title: tr("Neuer Knoten"), children: [] };
      if (h.depth === 0) child.side = c.root.children.filter((x) => x.side === "r").length <= c.root.children.filter((x) => x.side === "l").length ? "r" : "l";
      h.box.children.push(child);
    });
    setSel(id);
  }
  function remove(id: string) {
    change((c) => {
      const h = findBox(c.root, id);
      if (!h?.parent) return;
      h.parent.children = h.parent.children.filter((b) => b.id !== id);
      const ids = new Set<string>(); walk(c.root, (b) => ids.add(b.id));
      c.cross = c.cross.filter((x) => ids.has(x.from) && ids.has(x.to));
    });
    setSel(null);
  }
  function move(id: string, delta: number) {
    change((c) => {
      const h = findBox(c.root, id);
      if (!h?.parent) return;
      const a = h.parent.children, i = a.findIndex((b) => b.id === id), j = i + delta;
      if (j >= 0 && j < a.length) [a[i], a[j]] = [a[j], a[i]];
    });
  }
  function moveUnder(id: string, destId: string) {
    change((c) => { applyDrop(c, id, { kind: "into", id: destId }); });
  }

  // ---- drag and drop (mouse, pen and touch share pointer events) ----
  const svgPoint = (clientX: number, clientY: number) => {
    const r = svgRef.current!.getBoundingClientRect();
    return { x: (clientX - r.left) / zoom, y: (clientY - r.top) / zoom };
  };
  // next to a box made from a folder there is no "order" (the folders decide it): such a drop makes the box a manual child of the parent instead
  function syncDrop(d: Drop | null): Drop | null {
    if (!d || d.kind === "side" || d.kind === "into") return d;
    const t = findBox(content.root, d.id);
    return t?.box.src && t.parent ? { kind: "into", id: t.parent.id } : d;
  }
  function startDrag(e: ReactPointerEvent, b: Box, p: Pos) {
    if (!editing || e.button > 0 || p.depth === 0 || b.src) return; // the centre and boxes made from folders stay where the folders put them
    const start = svgPoint(e.clientX, e.clientY);
    const sx = e.clientX, sy = e.clientY;
    let moving = false;
    const posNow = pos; // layout at the start; the dragged box keeps its place until the drop
    const barred = new Set<string>(); walk(b, (x) => barred.add(x.id));
    const onMove = (ev: PointerEvent) => {
      if (!moving && Math.hypot(ev.clientX - sx, ev.clientY - sy) < 6) return;
      if (!moving) { moving = true; setSel(b.id); setTip(null); }
      ev.preventDefault();
      const pt = svgPoint(ev.clientX, ev.clientY);
      setDrag({ id: b.id, x: pt.x, y: pt.y, dx: start.x - p.x, dy: start.y - (p.y - p.h / 2) });
      setDrop(syncDrop(findDrop(posNow, content.root, barred, pt.x, pt.y)));
      const cv = wrap.current;
      if (cv) { // scroll the canvas when the pointer nears its edge
        const r = cv.getBoundingClientRect();
        cv.scrollLeft += ev.clientX > r.right - 36 ? 18 : ev.clientX < r.left + 36 ? -18 : 0;
        cv.scrollTop += ev.clientY > r.bottom - 36 ? 18 : ev.clientY < r.top + 36 ? -18 : 0;
      }
    };
    const end = (ev: PointerEvent) => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      if (moving) {
        justDragged.current = true; setTimeout(() => { justDragged.current = false; }, 0);
        if (ev.type === "pointerup") {
          const pt = svgPoint(ev.clientX, ev.clientY);
          const d = syncDrop(findDrop(posNow, content.root, barred, pt.x, pt.y));
          if (d) change((c) => { applyDrop(c, b.id, d); });
        }
      }
      setDrag(null); setDrop(null);
    };
    window.addEventListener("pointermove", onMove, { passive: false });
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
  }

  // folding is a view setting: while only looking it changes nothing that needs saving
  function toggleCollapse(id: string) {
    if (matches.length) return; // while a search folds the map for display, folding by hand would be confusing
    if (editing) return edit(id, (x) => { x.collapsed = !x.collapsed; });
    setContent((prev) => { const c = clone(prev); const h = findBox(c.root, id); if (h) h.box.collapsed = !h.box.collapsed; return c; });
  }

  // all branches open or closed at once (the centre stays open); while looking only the display changes, in edit mode it is part of what gets saved
  function setAllCollapsed(collapsed: boolean) {
    if (matches.length) return; // a running search owns the folding
    const apply = (c: MapContent) => walk(c.root, (b, _p, depth) => { if (depth > 0 && b.children.length) b.collapsed = collapsed || undefined; });
    if (editing) change((c) => apply(c));
    else setContent((prev) => { const c = clone(prev); apply(c); return c; });
  }

  function open(b: Box) {
    const l = b.link;
    if (editing) { setSel(b.id); return; }
    if (!l || (l.type === "web" ? !l.url : !l.target)) {
      if (b.children.length) toggleCollapse(b.id);
      return;
    }
    if (l.type === "web") window.open(l.url, "_blank", "noopener,noreferrer");
    else navigate(`/n/${l.target}`);
  }

  async function save() {
    setSaving(true);
    try {
      const n = await api<NodeDetail>(`/api/pages/${node.id}/content`, { method: "PUT", body: { content, base_version: node.version } });
      setEditing(false); setDirty(false); setSel(null);
      onSaved(n);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) { notify(tr("Die Karte wurde inzwischen von jemand anderem geändert. Bitte neu laden und die Änderung wiederholen.")); }
      else notify(e instanceof ApiError ? e.message : tr("Speichern fehlgeschlagen."));
    }
    setSaving(false);
  }
  function discard() { setContent(fromNode(node)); setEditing(false); setDirty(false); setSel(null); }

  const linkText = (b: Box) => !b.link ? "" : b.link.type === "web" ? b.link.url || "" : `${tr(LINK_LABEL[b.link.type])}${b.link.title ? ` „${b.link.title}“` : ""}`;
  const curve = (a: Pos, b: Pos) => {
    const dir = b.x > a.x ? 1 : -1;
    const x1 = dir > 0 ? a.x + a.w : a.x, x2 = dir > 0 ? b.x : b.x + b.w, mx = (x1 + x2) / 2;
    return `M${x1},${a.y} C${mx},${a.y} ${mx},${b.y} ${x2},${b.y}`;
  };

  const links: JSX.Element[] = [], boxes: JSX.Element[] = [];
  walk(view.root, (b, parent) => {
    const p = pos.get(b.id);
    if (!p) return;
    // hidden below a collapsed box
    let hidden = false;
    for (let a = parent; a; a = findBox(view.root, a.id)?.parent ?? null) if (a.collapsed) hidden = true;
    if (hidden) return;
    if (parent && pos.get(parent.id)) links.push(<path key={`l${b.id}`} className="mm-link" d={curve(pos.get(parent.id)!, p)} />);
    const isSel = sel === b.id;
    const ix = b.icon ? 24 : 0;
    boxes.push(
      <g key={b.id} className={`mm-node${matches.includes(b.id) ? (matches[cur] === b.id ? " hit hit-cur" : " hit") : ""}${drag?.id === b.id ? " dragging" : ""}${p.depth === 0 ? " root" : ""}${p.depth === 1 ? " l1" : ""}${isSel ? " sel" : ""}${b.link ? " has-link" : ""}`} data-c={b.color ?? ""}
        transform={`translate(${p.x},${p.y - p.h / 2})`} onClick={(e) => { e.stopPropagation(); if (justDragged.current) return; open(b); }}
        onPointerDown={(e) => startDrag(e, b, p)}
        onMouseMove={(e) => { const r = wrap.current!.getBoundingClientRect(); setTip({ x: e.clientX - r.left + wrap.current!.scrollLeft + 14, y: e.clientY - r.top + wrap.current!.scrollTop + 16, text: editing ? tr("Klick wählt den Knoten zum Bearbeiten") : linkText(b) || (b.children.length ? tr("Klick klappt Unterknoten ein oder aus") : "") }); }}
        onMouseLeave={() => setTip(null)}>
        <rect className="mm-box" width={p.w} height={p.h} rx={p.depth === 0 ? 10 : 8} />
        {b.icon && ICON_PATH[b.icon] && <Ico d={ICON_PATH[b.icon]} x={11} y={p.h / 2 - 8} cls="mm-ico" />}
        <text x={13 + ix + (p.depth === 0 ? 10 : 0)} y={p.h / 2}>{b.title}</text>
        {b.link && <Ico d={LINK_PATH[b.link.type]} x={p.w - 22} y={p.h / 2 - 8} cls={`mm-ico link-${b.link.type}`} />}
      </g>,
    );
    if (b.children.length && p.depth > 0) {
      const fx = p.dir > 0 ? p.x + p.w + 10 : p.x - 10;
      boxes.push(
        <g key={`f${b.id}`} className="mm-fold" transform={`translate(${fx},${p.y})`} onClick={(e) => { e.stopPropagation(); toggleCollapse(b.id); }}>
          <circle r={7} /><text>{b.collapsed ? "+" : "−"}</text>
        </g>,
      );
    }
    if (editing && isSel) {
      const ax = p.depth === 0 ? p.x + p.w + 16 : p.dir > 0 ? p.x + p.w + (b.children.length ? 30 : 16) : p.x - (b.children.length ? 30 : 16);
      boxes.push(
        <g key={`a${b.id}`} className="mm-add" transform={`translate(${ax},${p.y})`} onClick={(e) => { e.stopPropagation(); addChild(b.id); }}>
          <circle r={10} /><text>+</text><title>{tr("Unterknoten hinzufügen")}</title>
        </g>,
      );
    }
  });
  const arrows = content.cross.map((c, i) => {
    const a = pos.get(c.from), b = pos.get(c.to);
    if (!a || !b) return null;
    const ax = a.x + a.w / 2, ay = a.y + a.h / 2, bx = b.x + b.w / 2, by = b.y + b.h / 2 + 2, low = Math.max(ay, by) + 70 + Math.abs(ax - bx) * 0.18;
    return (
      <g key={`x${i}`}>
        <path className="mm-cross" d={`M${ax},${ay} C${ax},${low} ${bx},${low} ${bx},${by}`} markerEnd="url(#mm-arrow)" />
        {c.label && <text className="mm-cross-label" x={(ax + bx) / 2} y={low * 0.5 + Math.max(ay, by) * 0.5 + 8}>{c.label}</text>}
      </g>
    );
  });

  // drop target highlight: a ring around the box (becomes its child), a line above or below it (becomes its sibling), or a half of the canvas (side of the centre)
  const dt = drop && drop.kind !== "side" ? pos.get(drop.id) : null;
  const rootPos = pos.get(content.root.id)!;
  const dropMarker = !drag || !drop ? null : drop.kind === "side" ? (
    <rect className="mm-drop-side" x={drop.side === "r" ? rootPos.x + rootPos.w / 2 : 0} y={0} width={drop.side === "r" ? W - rootPos.x - rootPos.w / 2 : rootPos.x + rootPos.w / 2} height={H} />
  ) : !dt ? null : drop.kind === "into" ? (
    <rect className="mm-drop-into" x={dt.x - 4} y={dt.y - dt.h / 2 - 4} width={dt.w + 8} height={dt.h + 8} rx={11} />
  ) : (
    <rect className="mm-drop-line" x={dt.x} y={(drop.kind === "before" ? dt.y - dt.h / 2 - GAP / 2 : dt.y + dt.h / 2 + GAP / 2) - 2} width={dt.w} height={4} rx={2} />
  );
  const dragged = drag ? pos.get(drag.id) : null;
  const ghost = drag && dragged ? (
    <g className="mm-ghost" data-c={dragged.box.color ?? ""} transform={`translate(${drag.x - drag.dx},${drag.y - drag.dy})`} pointerEvents="none">
      <rect className="mm-box" width={dragged.w} height={dragged.h} rx={8} /><text x={13} y={dragged.h / 2}>{dragged.box.title}</text>
    </g>
  ) : null;

  const allBoxes: Box[] = []; walk(content.root, (b) => allBoxes.push(b));
  const desc = (id: string) => { const ids = new Set<string>(); const h = findBox(content.root, id); if (h) walk(h.box, (b) => ids.add(b.id)); return ids; };

  return (
    <section className="mm">
      <header className="page-head">
        <h1>{node.title}</h1>
        <div className="page-actions">
          {!editing && <CopyLink id={node.id} />}
          {!editing && <PropsButton node={node} onSaved={onSaved} />}
          {!editing && canWrite && <button className="primary" onClick={() => setEditing(true)}>{tr("Bearbeiten")}</button>}
          {editing && <><button onClick={discard} disabled={saving}>{tr("Verwerfen")}</button><button className="primary" onClick={save} disabled={saving || !dirty}>{saving ? tr("Speichere …") : tr("Speichern")}</button></>}
          <span className="mm-search">
            <input ref={searchRef} type="search" value={query} placeholder={tr("In der Karte suchen …")} aria-label={tr("In der Karte suchen")}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") { setQuery(""); e.currentTarget.blur(); }
                else if (e.key === "Enter" || e.key === "ArrowDown") { e.preventDefault(); step(e.shiftKey ? -1 : 1); }
                else if (e.key === "ArrowUp") { e.preventDefault(); step(-1); }
              }} />
            {q && <span className="mm-count" aria-live="polite">{matches.length ? `${Math.min(cur, matches.length - 1) + 1}/${matches.length}` : "0/0"}</span>}
            {q && <button type="button" aria-label={tr("Vorheriger Treffer")} title={tr("Vorheriger Treffer")} disabled={!matches.length} onClick={() => step(-1)}>↑</button>}
            {q && <button type="button" aria-label={tr("Nächster Treffer")} title={tr("Nächster Treffer")} disabled={!matches.length} onClick={() => step(1)}>↓</button>}
            {q && <button type="button" aria-label={tr("Suche leeren")} title={tr("Suche leeren")} onClick={() => setQuery("")}>✕</button>}
          </span>
          <span className="mm-fold-all" role="group" aria-label={tr("Äste auf- und zuklappen")}>
            <button type="button" disabled={!!matches.length} onClick={() => setAllCollapsed(false)}>{tr("Alle aufklappen")}</button>
            <button type="button" disabled={!!matches.length} onClick={() => setAllCollapsed(true)}>{tr("Alle zuklappen")}</button>
          </span>
          {!editing && canExport && <a className="button" href={`/api/nodes/${node.id}/export-map`} download>{tr("Exportieren (.json)")}</a>}
          <button onClick={() => setFit(!fit)} title={tr("Zwischen Einpassen und 100 % wechseln")}>{fit ? "100 %" : tr("Einpassen")}</button>
        </div>
      </header>
      {node.sync_notes?.map((n) => <p key={n} className="mm-notice" role="status">{n}</p>)}
      <div className="mm-stage">
        <div className="mm-col">
        <div className={`mm-canvas${editing ? " editing" : ""}${drag ? " is-dragging" : ""}`} ref={wrap} onClick={() => editing && setSel(null)}>
          <svg ref={svgRef} width={W * zoom} height={H * zoom} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={node.title}>
            <defs><marker id="mm-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" /></marker></defs>
            <g>{links}</g><g>{arrows}</g><g>{boxes}</g>{dropMarker}{ghost}
          </svg>
          {tip && tip.text && <div className="mm-tip" style={{ left: tip.x, top: tip.y }}>{tip.text}</div>}
        </div>
          <ul className="mm-legend" aria-label={tr("Legende")}>
            {(["web", "page", "folder", "map"] as LinkType[]).map((t) => <li key={t}><svg viewBox="0 0 24 24" className={`link-${t}`}><path d={LINK_PATH[t]} /></svg>{tr(t === "web" ? "Weboberfläche (neuer Tab)" : LINK_LABEL[t])}</li>)}
            <li><svg viewBox="0 0 24 24" className="cross"><path d="M3 18C9 18 15 6 21 6" /></svg>{tr("siehe auch")}</li>
          </ul>
        </div>
        {editing && (
          <aside className="mm-panel" aria-label={tr("Knoten bearbeiten")}>
            {!selected ? (
              <>
                <h3>{tr("Karte bearbeiten")}</h3>
                <p className="muted">{tr("Knoten anklicken, um Titel, Farbe und Link zu setzen. Das orange + am Knoten legt einen Unterknoten an.")}</p>
                <button className="primary" onClick={() => addChild(content.root.id)}>{tr("＋ Ast am Zentrum")}</button>
                {content.sync && (
                  <>
                    <p className="sub">{tr("Aus Ordnern erzeugt")}</p>
                    <p className="muted">{tr("Die Karte folgt den gewählten Ordnern und Seiten. Eigene Knoten bleiben erhalten.")}</p>
                    <div className="mm-btns">
                      <button onClick={() => setSources(true)}>{tr("Ordnerauswahl ändern …")}</button>
                      <button onClick={() => change((c) => { delete c.sync; })}>{tr("Als normale Karte festhalten")}</button>
                    </div>
                  </>
                )}
              </>
            ) : (
              <>
                <h3>{tr("Knoten bearbeiten")}</h3>
                <label>{tr("Titel")}<input value={selected.box.title} maxLength={200} disabled={!!selected.box.src} onChange={(e) => edit(selected.box.id, (b) => { b.title = e.target.value; })} autoFocus={!selected.box.src} /></label>
                {selected.box.src && <p className="muted">{tr("Titel und Link kommen aus Findus (Ordner oder Seite). Farbe und Icon kannst du setzen, Unterknoten hinzufügen und die Seite wechseln.")}</p>}
                <p className="sub">{tr("Farbe")}</p>
                <div className="mm-swatches">
                  <button aria-label={tr("Standard")} aria-pressed={!selected.box.color} className="std" onClick={() => edit(selected.box.id, (b) => { delete b.color; })} />
                  {COLORS.map((c) => <button key={c} data-c={c} aria-label={tr(COLOR_LABEL[c])} title={tr(COLOR_LABEL[c])} aria-pressed={selected.box.color === c} onClick={() => edit(selected.box.id, (b) => { b.color = c; })} />)}
                </div>
                <p className="sub">{tr("Icon")}</p>
                <div className="mm-icons">
                  <button aria-label={tr("Kein Icon")} aria-pressed={!selected.box.icon} onClick={() => edit(selected.box.id, (b) => { delete b.icon; })}>∅</button>
                  {ICONS.map((i) => <button key={i} aria-label={i} title={i} aria-pressed={selected.box.icon === i} onClick={() => edit(selected.box.id, (b) => { b.icon = i; })}><svg viewBox="0 0 24 24"><path d={ICON_PATH[i]} /></svg></button>)}
                </div>
                {!selected.box.src && <p className="sub">{tr("Klick auf den Knoten öffnet …")}</p>}
                {!selected.box.src && <div className="mm-kinds">
                  <button aria-pressed={!selected.box.link} onClick={() => edit(selected.box.id, (b) => { delete b.link; })}>{tr("nichts")}</button>
                  <button aria-pressed={selected.box.link?.type === "web"} onClick={() => edit(selected.box.id, (b) => { b.link = { type: "web", url: b.link?.type === "web" ? b.link.url : "https://" }; })}><svg viewBox="0 0 24 24"><path d={LINK_PATH.web} /></svg>{tr("Weboberfläche")}</button>
                  <button aria-pressed={!!selected.box.link && selected.box.link.type !== "web"} onClick={() => setPicker(true)}><svg viewBox="0 0 24 24"><path d={LINK_PATH.page} /></svg>{tr("Findus-Seite, Ordner, Karte …")}</button>
                </div>}
                {!selected.box.src && selected.box.link?.type === "web" && (
                  <label>{tr("Adresse (URL)")}<input value={selected.box.link.url ?? ""} placeholder="https://server.example.lan" inputMode="url" onChange={(e) => edit(selected.box.id, (b) => { b.link = { type: "web", url: e.target.value }; })}
                    aria-invalid={!!selected.box.link.url && !/^https?:\/\/\S+$/i.test(selected.box.link.url)} /></label>
                )}
                {!selected.box.src && selected.box.link && selected.box.link.type !== "web" && (
                  <p className="mm-target"><svg viewBox="0 0 24 24" className={`link-${selected.box.link.type}`}><path d={LINK_PATH[selected.box.link.type]} /></svg>{tr(LINK_LABEL[selected.box.link.type])}: <strong>{selected.box.link.title || selected.box.link.target}</strong>{" "}
                    <button className="link" onClick={() => setPicker(true)}>{tr("ändern")}</button></p>
                )}
                <div className="mm-btns">
                  <button onClick={() => addChild(selected.box.id)}>{tr("＋ Unterknoten")}</button>
                  {selected.parent && <button onClick={() => addChild(selected.parent!.id)}>{tr("＋ Geschwister")}</button>}
                </div>
                {selected.parent && (
                  <div className="mm-btns">
                    {!selected.box.src && <button onClick={() => move(selected.box.id, -1)}>↑ {tr("Hoch")}</button>}
                    {!selected.box.src && <button onClick={() => move(selected.box.id, 1)}>↓ {tr("Runter")}</button>}
                    {selected.depth === 1 && <button onClick={() => edit(selected.box.id, (b) => { b.side = b.side === "l" ? "r" : "l"; })}>⇄ {tr("Seite wechseln")}</button>}
                  </div>
                )}
                {selected.parent && !selected.box.src && (
                  <label>{tr("Verschieben unter …")}
                    <select value="" onChange={(e) => e.target.value && moveUnder(selected.box.id, e.target.value)}>
                      <option value="">{tr("– wählen –")}</option>
                      {allBoxes.filter((b) => b.id !== selected.box.id && !desc(selected.box.id).has(b.id) && b.id !== selected.parent!.id).map((b) => <option key={b.id} value={b.id}>{b.title || "–"}</option>)}
                    </select>
                  </label>
                )}
                <p className="sub">{tr("Querverbindung („siehe auch“)")}</p>
                <ul className="mm-cross-list">
                  {content.cross.filter((c) => c.from === selected.box.id).map((c) => (
                    <li key={c.to}>→ {allBoxes.find((b) => b.id === c.to)?.title ?? "?"}<button aria-label={tr("Verbindung entfernen")} onClick={() => change((m) => { m.cross = m.cross.filter((x) => !(x.from === c.from && x.to === c.to)); })}>✕</button></li>
                  ))}
                </ul>
                <label>{tr("Neue Verbindung zu …")}
                  <select value="" onChange={(e) => e.target.value && change((m) => { m.cross.push({ from: selected.box.id, to: e.target.value, label: "siehe auch" }); })}>
                    <option value="">{tr("– Knoten wählen –")}</option>
                    {allBoxes.filter((b) => b.id !== selected.box.id && !content.cross.some((c) => c.from === selected.box.id && c.to === b.id)).map((b) => <option key={b.id} value={b.id}>{b.title || "–"}</option>)}
                  </select>
                </label>
                {selected.parent && !selected.box.src && <button className="danger" onClick={() => remove(selected.box.id)}>{tr("Knoten löschen")}</button>}
              </>
            )}
          </aside>
        )}
      </div>
      {sources && content.sync && <SourceDialog mapId={node.id} marks={content.sync.marks} onClose={() => setSources(false)} onApply={(m) => change((c) => { c.sync = { marks: m }; })} />}
      {picker && selected && (
        <LinkPicker prev={selected.box.link?.target ? `/n/${selected.box.link.target}` : undefined} findusOnly
          onCancel={() => setPicker(false)}
          onDone={(href, title, kind) => {
            setPicker(false);
            const id = href.match(/^\/n\/([0-9a-f-]{36})/)?.[1];
            if (id && (kind === "page" || kind === "folder" || kind === "file" || kind === "map")) edit(selected.box.id, (b) => { b.link = { type: kind, target: id, title }; });
          }} />
      )}
    </section>
  );
}
