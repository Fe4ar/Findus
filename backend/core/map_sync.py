"""Maps built from existing folders ("Karte aus bestehenden Ordnern").

A map may carry `sync: {"marks": {node id: true|false}}`: true marks a folder, page or map whose whole subtree is in, false cuts a subtree
out again (the nearest mark above a node decides; a mark on the area itself selects everything in it). Boxes made from a source node carry
`src` (the node id); their title and link always come from the source, colour, icon, folding and side are kept per box. Boxes without `src`
are the manual ones: they stay, also under a synced box (as long as its source exists). Pages are leaves.

Reading: the stored tree is brought up to date from the database on every read (so a rename, a new folder or a deletion shows at once) and
cut down to what the reader may see. Saving: what the editor submitted (a cut-down view) is merged with the hidden parts of the stored tree,
brought up to date again, and stored. The titles of sources a reader may not read never reach that reader.
"""
import copy
import uuid

from .maps import MAX_DEPTH, MAX_NODES
from .models import Node
from .permissions import READ, can

MAX_SCAN = 20000
SOURCE_KINDS = (Node.FOLDER, Node.PAGE, Node.MAP)


def _uuid(v):
    try:
        return str(uuid.UUID(str(v)))
    except (ValueError, AttributeError):
        return None


def area_of(node):
    """The top level area a map lives in (its selection tree starts there)."""
    cur = node
    while cur.parent_id:
        cur = cur.parent
    return cur


def _load_tree(area):
    """{parent id: [children]} for everything below the area that can be a source (folders, pages, maps), parents linked in memory."""
    by_id, kids, frontier, scanned = {area.pk: area}, {}, [area.pk], 0
    while frontier and scanned < MAX_SCAN:
        rows = list(Node.objects.filter(parent_id__in=frontier, deleted_at=None, hidden=False, kind__in=SOURCE_KINDS).order_by("position", "title"))
        scanned += len(rows)
        frontier = []
        for n in rows:
            n.parent = by_id[n.parent_id]  # linked in memory, so permission checks walk the chain without queries
            by_id[n.pk] = n
            kids.setdefault(n.parent_id, []).append(n)
            if n.kind == Node.FOLDER:
                frontier.append(n.pk)
    return by_id, kids


def build_forest(node, marks):
    """(forest, by_id, notes): the selected subtrees as nested dicts, limited to what a map may hold.
    A node is selected when the nearest mark at or above it says true; a selected node whose parent is not selected starts a subtree."""
    area = area_of(node)
    by_id, kids = _load_tree(area)
    notes, budget = [], [MAX_NODES - 1]
    sel = {area.pk: bool(marks.get(str(area.pk), False))}
    order = []  # depth-first, in tree order

    def visit(n):
        for c in kids.get(n.pk, []):
            sel[c.pk] = marks.get(str(c.pk), sel[n.pk])
            order.append(c)
            visit(c)

    visit(area)

    def make(n, depth):
        if depth > MAX_DEPTH or budget[0] <= 0:
            notes.append("cut")
            return None
        budget[0] -= 1
        d = {"src": str(n.pk), "kind": n.kind, "title": n.title, "children": []}
        for c in kids.get(n.pk, []):
            if c.pk != node.pk and sel[c.pk] and (sub := make(c, depth + 1)):
                d["children"].append(sub)
        return d

    forest = []
    for n in order:
        parent_sel = sel[n.parent_id] and n.parent_id != area.pk  # the area itself is no box: its children start the subtrees
        if sel[n.pk] and not parent_sel and n.pk != node.pk and (sub := make(n, 1)):
            forest.append(sub)
    if "cut" in notes:
        notes = [f"Die Auswahl ist zu groß für eine Karte (höchstens {MAX_NODES} Knoten und {MAX_DEPTH} Ebenen); der Rest wurde weggelassen."]
    return forest, by_id, notes


def _clean_marks(marks, by_id):
    existing = set(str(k) for k in by_id)
    alive = set(str(p) for p in Node.objects.filter(pk__in=[k for k in marks if _uuid(k)], deleted_at=None).values_list("pk", flat=True))
    return {k: bool(v) for k, v in marks.items() if _uuid(k) and (k in existing or k in alive)}


def refresh(node, content):
    """The stored content, synced boxes rebuilt from the database (manual boxes and per-box settings kept). Returns (content, notes, by_id)."""
    sync = (content or {}).get("sync")
    if not sync:
        return content, [], {}
    marks = {k: bool(v) for k, v in (sync.get("marks") or {}).items() if _uuid(k)}
    forest, by_id, notes = build_forest(node, marks)
    old_root = content["root"]
    old = {}

    def index(b):
        if b.get("src"):
            old.setdefault(b["src"], b)
        for c in b.get("children", []):
            index(c)

    index(old_root)

    def build(d):
        o = old.get(d["src"], {})
        box = {"id": o.get("id") or "s" + d["src"].replace("-", "")[:14], "src": d["src"], "title": d["title"][:200], "children": [],
               "link": {"type": d["kind"], "target": d["src"], "title": d["title"][:200]}}
        for k in ("color", "icon", "collapsed", "side"):
            if o.get(k) is not None:
                box[k] = o[k]
        box["children"] = [build(c) for c in d["children"]] + [copy.deepcopy(c) for c in o.get("children", []) if not c.get("src")]
        return box

    root = {k: v for k, v in old_root.items() if k != "children"}
    root["children"] = [build(d) for d in forest] + [copy.deepcopy(c) for c in old_root.get("children", []) if not c.get("src")]
    root, cut = _clamp(root)
    if cut:
        notes.append(f"Einige Knoten wurden weggelassen: höchstens {MAX_NODES} Knoten und {MAX_DEPTH} Ebenen pro Karte.")
    ids = set()

    def collect(b):
        ids.add(b["id"])
        for c in b["children"]:
            collect(c)

    collect(root)
    cross = [c for c in content.get("cross", []) if c["from"] in ids and c["to"] in ids]
    return {"root": root, "cross": cross, "sync": {"marks": _clean_marks(marks, by_id)}}, notes, by_id


def _clamp(root):
    """Cut the tree to the map limits (depth, box count); True when something was dropped."""
    count, cut = [0], [False]

    def walk(b, depth):
        count[0] += 1
        kids = []
        for c in b["children"]:
            if depth + 1 > MAX_DEPTH or count[0] >= MAX_NODES:
                cut[0] = True
                continue
            kids.append(walk(c, depth + 1))
        b["children"] = kids
        return b

    return walk(root, 0), cut[0]


def _readable_src(user, src, by_id):
    n = by_id.get(uuid.UUID(src)) if by_id else None
    if n is None:
        n = Node.objects.filter(pk=src, deleted_at=None).select_related("parent").first()
    return n is not None and can(user, READ, n)


def prune(user, content, by_id=None):
    """The content as the user may see it: synced boxes (and everything below them) whose source the user cannot read are gone."""
    if not content or not (content.get("sync") or any(True for _ in _srcs(content["root"]))):
        return content
    cache = {}

    def ok(src):
        if src not in cache:
            cache[src] = _readable_src(user, src, by_id)
        return cache[src]

    def walk(b):
        out = dict(b)
        out["children"] = [walk(c) for c in b["children"] if not c.get("src") or ok(c["src"])]
        return out

    root = walk(content["root"])
    ids = set()

    def collect(b):
        ids.add(b["id"])
        for c in b["children"]:
            collect(c)

    collect(root)
    return {**content, "root": root, "cross": [c for c in content.get("cross", []) if c["from"] in ids and c["to"] in ids]}


def _srcs(b):
    if b.get("src"):
        yield b["src"]
    for c in b.get("children", []):
        yield from _srcs(c)


def merge_hidden(user, stored, submitted):
    """Parts of the stored tree the editor could not see (unreadable sources and what hangs below them) go back into the submitted tree."""
    if not stored or not stored.get("root"):
        return submitted
    cache = {}

    def ok(src):
        if src not in cache:
            cache[src] = _readable_src(user, src, None)
        return cache[src]

    hidden = []  # (parent id, box)

    def find(b):
        for c in b["children"]:
            if c.get("src") and not ok(c["src"]):
                hidden.append((b["id"], c))
            else:
                find(c)

    find(stored["root"])
    if not hidden:
        return submitted
    out = copy.deepcopy(submitted)
    index = {}

    def reg(b):
        index[b["id"]] = b
        for c in b["children"]:
            reg(c)

    reg(out["root"])
    have = set(index)
    for parent_id, box in hidden:
        if parent_id in index and box["id"] not in have:
            index[parent_id]["children"].append(copy.deepcopy(box))
    ids = set()

    def collect(b):
        ids.add(b["id"])
        for c in b["children"]:
            collect(c)

    collect(out["root"])
    kept = [c for c in submitted.get("cross", [])]
    # cross links the editor could not see (an end in the hidden part) stay as stored
    for c in stored.get("cross", []):
        if (c["from"] in ids and c["to"] in ids) and c not in kept and (c["from"] not in have or c["to"] not in have):
            kept.append(c)
    out["cross"] = kept
    return out


def check_marks(user, node, new_marks, stored_marks=None):
    """Marks the user sets must name readable folders, pages or maps of the map's own area; marks on things the user cannot read stay as stored."""
    from rest_framework.exceptions import ValidationError
    area = area_of(node)
    out = {}
    for k, v in (new_marks or {}).items():
        if not _uuid(k):
            raise ValidationError({"content": "Ungültige Auswahl."})
        n = Node.objects.filter(pk=k, deleted_at=None).select_related("parent").first()
        if n is None or (n.kind not in SOURCE_KINDS + (Node.AREA,)):
            continue  # gone meanwhile: dropped
        if area_of(n).pk != area.pk:
            raise ValidationError({"content": "Die Auswahl muss im selben Bereich wie die Karte liegen."})
        if not can(user, READ, n):
            continue
        out[k] = bool(v)
    for k, v in (stored_marks or {}).items():
        if k in out:
            continue
        n = Node.objects.filter(pk=k, deleted_at=None).select_related("parent").first()
        if n is not None and not can(user, READ, n):
            out[k] = bool(v)  # the editor never saw it, so the editor did not remove it
    return out


def strip_sync(content):
    """A static copy: no sources, no sync (what a file export carries, and what "als normale Karte festhalten" stores)."""
    c = copy.deepcopy(content)

    def walk(b):
        b.pop("src", None)
        for k in b["children"]:
            walk(k)

    walk(c["root"])
    c.pop("sync", None)
    return c
