"""Import maps from Findus JSON (own export) and from mind map programs: FreeMind/Freeplane (.mm), XMind (.xmind) and MindManager (.mmap).

Every reader turns its file into the same small tree, `to_content` normalizes it (limits, sides, colours) and `validate_mindmap`
has the last word. Safety: size limits, no external XML entities or DTDs (defusedxml), ZIP members are size- and ratio-checked before
they are read, only http(s) links survive. What cannot be taken over (file links, attachments, mail links, unknown icons) is counted in the report.
"""
import colorsys
import io
import json
import re
import zipfile

from defusedxml import ElementTree as DET
from defusedxml.common import DefusedXmlException
from rest_framework.exceptions import ValidationError

from .maps import MAX_DEPTH, MAX_NODES, MAX_TITLE, MAX_URL, validate_mindmap

MAX_FILE = 5 * 1024 * 1024  # upload size
MAX_UNZIPPED = 20 * 1024 * 1024  # what one ZIP member may expand to
MAX_RATIO = 200  # compressed -> uncompressed; real documents stay far below, bombs far above
FORMAT, VERSION = "findus-map", 1
WEB_RE = re.compile(r"^https?://[^\s\x00-\x1f]+$", re.I)


def _err(msg):
    raise ValidationError({"file": msg})


class Report:
    def __init__(self):
        self.counts = {}
        self.notes = []

    def add(self, key, n=1):
        self.counts[key] = self.counts.get(key, 0) + n

    def messages(self):
        text = {"file_links": "Datei-Links ignoriert", "mail_links": "E-Mail-Links ignoriert", "other_links": "Links in anderen Formaten ignoriert",
                "attachments": "Anhänge und Bilder ignoriert", "icons": "Icons ohne Entsprechung ignoriert", "cut": "Knoten wegen der Grenzen (1500 Knoten, 30 Ebenen) weggelassen",
                "missing_links": "interne Findus-Links entfernt, weil das Ziel hier nicht existiert oder nicht lesbar ist"}
        return [f"{n} {text.get(k, k)}" for k, n in self.counts.items() if n] + self.notes


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _children(el, name):
    return [c for c in el if _local(c.tag) == name]


def _child(el, name):
    return next(iter(_children(el, name)), None)


def _clean_title(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()[:MAX_TITLE]


def _link(href, rep):
    href = str(href or "").strip()
    if not href or href.startswith("#"):
        return None
    if WEB_RE.match(href) and len(href) <= MAX_URL:
        return href
    if href.lower().startswith("mailto:"):
        rep.add("mail_links")
    elif re.match(r"^(file:|[a-z]:[\\/]|\\\\|/|\.\.?/)", href, re.I) or not re.match(r"^[a-z][a-z0-9+.-]*:", href, re.I):
        rep.add("file_links")
    else:
        rep.add("other_links")
    return None


def _color(hexcolor):
    """Nearest of Findus' six colours by hue; None (default) for black, white and greys."""
    m = re.match(r"^#?([0-9a-f]{6})$", str(hexcolor or "").strip(), re.I)
    if not m:
        return None
    r, g, b = (int(m.group(1)[i:i + 2], 16) / 255 for i in (0, 2, 4))
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    if v < 0.18 or (s < 0.12 and v > 0.7):
        return None
    if s < 0.18:
        return "grau"
    deg = h * 360
    return "rot" if deg < 20 or deg >= 340 else "orange" if deg < 70 else "gruen" if deg < 170 else "blau" if deg < 260 else "violett"


ICON_WORDS = (("mail", "mail"), ("phone", "phone"), ("telephone", "phone"), ("lock", "lock"), ("password", "lock"), ("key", "lock"), ("printer", "printer"),
              ("server", "server"), ("database", "database"), ("cloud", "cloud"), ("shield", "shield"), ("user", "user"), ("people", "user"), ("network", "network"))


def _icon(names, rep):
    for n in names:
        low = str(n or "").lower()
        for word, icon in ICON_WORDS:
            if word in low:
                return icon
    if any(names):
        rep.add("icons")
    return None


def _node(title="", url=None, color=None, icon=None, collapsed=False, side=None, ext=None):
    return {"title": _clean_title(title), "url": url, "color": color, "icon": icon, "collapsed": collapsed, "side": side, "ext": ext, "children": []}


class _Budget:
    """Counts nodes while a reader builds its tree; past the limits it stops descending and the report says so."""
    def __init__(self, rep):
        self.n, self.rep = 0, rep

    def take(self, depth):
        if depth > MAX_DEPTH or self.n >= MAX_NODES:
            self.rep.add("cut")
            return False
        self.n += 1
        return True


def _parse_xml(data):
    try:
        return DET.fromstring(data, forbid_dtd=True)
    except (DefusedXmlException, DET.ParseError, ValueError) as e:
        _err("Die XML-Datei ist ungültig oder nicht erlaubt (DTD/Entities)." if isinstance(e, DefusedXmlException) else "Die XML-Datei ist ungültig.")


# ---- FreeMind / Freeplane (.mm) ----
def parse_freemind(data, rep):
    root = _parse_xml(data)
    top = _child(root, "node")
    if top is None:
        _err("Keine Karte in der .mm-Datei gefunden.")
    budget, cross = _Budget(rep), []

    def text(el):
        if el.get("TEXT") is not None:
            return el.get("TEXT")
        rich = next((c for c in _children(el, "richcontent") if c.get("TYPE", "NODE") == "NODE"), None)
        return " ".join("".join(rich.itertext()).split()) if rich is not None else ""

    def conv(el, depth):
        node = _node(text(el), _link(el.get("LINK"), rep), _color(el.get("COLOR")), _icon([i.get("BUILTIN") for i in _children(el, "icon")], rep),
                     el.get("FOLDED") == "true", {"left": "l", "right": "r"}.get((el.get("POSITION") or "").lower()), el.get("ID"))
        rep.add("attachments", sum(1 for h in _children(el, "hook") if "object" in (h.get("NAME") or "").lower() or "attach" in (h.get("NAME") or "").lower()))
        for a in _children(el, "arrowlink"):
            if el.get("ID") and a.get("DESTINATION"):
                cross.append((el.get("ID"), a.get("DESTINATION"), ""))
        for c in _children(el, "node"):
            if budget.take(depth + 1):
                node["children"].append(conv(c, depth + 1))
        return node

    budget.take(0)
    return conv(top, 0), cross


# ---- XMind (.xmind: ZIP with content.json or, in old versions, content.xml) ----
def parse_xmind(zf, rep):
    names = zf.namelist()
    budget, cross = _Budget(rep), []
    if "content.json" in names:
        try:
            sheets = json.loads(_read(zf, "content.json").decode("utf-8", "replace"))
            sheet = sheets[0]
            top = sheet["rootTopic"]
        except (ValueError, KeyError, IndexError, TypeError):
            _err("Die XMind-Datei ist beschädigt.")

        def conv(t, depth):
            node = _node(t.get("title"), _link(t.get("href"), rep), None, _icon([m.get("markerId") for m in (t.get("markers") or []) if isinstance(m, dict)], rep),
                         t.get("branch") == "folded", None, t.get("id"))
            rep.add("attachments", 1 if t.get("image") else 0)
            kids = ((t.get("children") or {}).get("attached") or []) if isinstance(t.get("children"), dict) else []
            for k in kids:
                if isinstance(k, dict) and budget.take(depth + 1):
                    node["children"].append(conv(k, depth + 1))
            return node

        budget.take(0)
        tree = conv(top, 0)
        for r in sheet.get("relationships") or []:
            if isinstance(r, dict) and r.get("end1Id") and r.get("end2Id"):
                cross.append((r["end1Id"], r["end2Id"], str(r.get("title") or "")))
        return tree, cross
    if "content.xml" in names:
        root = _parse_xml(_read(zf, "content.xml"))
        sheet = _child(root, "sheet")
        top = _child(sheet, "topic") if sheet is not None else None
        if top is None:
            _err("Keine Karte in der XMind-Datei gefunden.")
        xl = "{http://www.w3.org/1999/xlink}href"

        def conv(t, depth):
            title = _child(t, "title")
            markers = [m.get("marker-id") for m in _children(_child(t, "marker-refs") or t, "marker-ref")]
            node = _node("".join(title.itertext()) if title is not None else "", _link(t.get(xl), rep), None, _icon(markers, rep), t.get("branch") == "folded", None, t.get("id"))
            ch = _child(t, "children")
            for topics in _children(ch, "topics") if ch is not None else []:
                if topics.get("type", "attached") != "attached":
                    continue
                for k in _children(topics, "topic"):
                    if budget.take(depth + 1):
                        node["children"].append(conv(k, depth + 1))
            return node

        budget.take(0)
        tree = conv(top, 0)
        rels = _child(sheet, "relationships")
        for r in _children(rels, "relationship") if rels is not None else []:
            if r.get("end1") and r.get("end2"):
                title = _child(r, "title")
                cross.append((r.get("end1"), r.get("end2"), "".join(title.itertext()) if title is not None else ""))
        return tree, cross
    _err("Die XMind-Datei enthält weder content.json noch content.xml.")


# ---- MindManager (.mmap: ZIP with Document.xml) ----
def parse_mindmanager(zf, rep):
    if "Document.xml" not in zf.namelist():
        _err("Die MindManager-Datei enthält kein Document.xml.")
    root = _parse_xml(_read(zf, "Document.xml"))
    one = next((e for e in root.iter() if _local(e.tag) == "OneTopic"), None)
    top = _child(one, "Topic") if one is not None else None
    if top is None:
        _err("Keine Karte in der MindManager-Datei gefunden.")
    budget = _Budget(rep)
    known = {}

    def conv(t, depth):
        txt = _child(t, "Text")
        title = (txt.get("PlainText") or "".join(txt.itertext())) if txt is not None else ""
        hl = _child(t, "Hyperlink")
        url = _link((hl.get("Url") or hl.get("Absolute") or hl.get("url")) if hl is not None else None, rep)
        node = _node(title, url, None, None, False, None, t.get("OId"))
        rep.add("attachments", len(_children(t, "Image")) + len(_children(t, "Attachment")))
        if node["ext"]:
            known[node["ext"]] = node
        subs = _child(t, "SubTopics")
        for k in _children(subs, "Topic") if subs is not None else []:
            if budget.take(depth + 1):
                node["children"].append(conv(k, depth + 1))
        return node

    budget.take(0)
    tree = conv(top, 0)
    cross = []  # best effort: a relationship names two topics by their OId somewhere below it
    for rel in (e for e in root.iter() if _local(e.tag) == "Relationship"):
        refs = []
        for e in rel.iter():
            for v in e.attrib.values():
                if v in known and v not in refs:
                    refs.append(v)
        if len(refs) >= 2:
            cross.append((refs[0], refs[1], ""))
    return tree, cross


def _read(zf, name):
    info = zf.getinfo(name)
    if info.file_size > MAX_UNZIPPED or (info.compress_size and info.file_size / info.compress_size > MAX_RATIO and info.file_size > 1_000_000):
        _err("Die Datei enthält ein zu großes oder verdächtig stark gepacktes Element.")
    with zf.open(info) as fh:
        data = fh.read(MAX_UNZIPPED + 1)
    if len(data) > MAX_UNZIPPED:
        _err("Die Datei enthält ein zu großes Element.")
    return data


# ---- common ----
def to_content(tree, cross, rep):
    """Intermediate tree -> map content (new ids, balanced sides, mapped colours)."""
    ids, counter = {}, [0]

    def conv(n, depth):
        counter[0] += 1
        box = {"id": f"n{counter[0]}", "title": n["title"] or ("Karte" if depth == 0 else "–"), "children": []}
        if n["ext"]:
            ids[n["ext"]] = box["id"]
        if n["url"]:
            box["link"] = {"type": "web", "url": n["url"]}
        if n["color"]:
            box["color"] = n["color"]
        if n["icon"]:
            box["icon"] = n["icon"]
        if n["collapsed"] and n["children"]:
            box["collapsed"] = True
        box["children"] = [conv(c, depth + 1) for c in n["children"]]
        if depth == 0:
            kids, hints = box["children"], [c["side"] for c in n["children"]]
            half = (len(kids) + 1) // 2
            for i, (k, h) in enumerate(zip(kids, hints)):
                k["side"] = h or ("r" if i < half else "l")
        return box

    root = conv(tree, 0)
    out = []
    for a, b, label in cross:
        if a in ids and b in ids and a != b:
            out.append({"from": ids[a], "to": ids[b], "label": _clean_title(label)[:60] or "siehe auch"})
    return {"root": root, "cross": out[:300]}


def from_findus_json(data, rep, resolve):
    """Own export. `resolve(node id)` says whether an internal link target exists and may be read here; others lose their link."""
    try:
        d = json.loads(data.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        _err("Keine gültige JSON-Datei.")
    if not isinstance(d, dict) or d.get("format") != FORMAT:
        _err("Das ist keine Findus-Karte (format fehlt).")
    if not isinstance(d.get("version"), int) or d["version"] > VERSION:
        _err("Die Datei stammt aus einer neueren Findus-Version.")
    content = validate_mindmap({"root": d.get("root"), "cross": d.get("cross")})  # a foreign "sync" or "src" is not read at all (ids are other instances' ids)
    from .map_sync import strip_sync
    content = strip_sync(content)

    def walk(b):
        link = b.get("link")
        if link and link["type"] != "web" and not (link.get("target") and resolve(link["target"])):
            b.pop("link")
            rep.add("missing_links")
        for c in b["children"]:
            walk(c)

    walk(content["root"])
    return content, str(d.get("title") or "")


def parse_file(name, data, rep, resolve):
    """(content, suggested title) from an uploaded file; format by extension, ZIPs by their members."""
    if len(data) > MAX_FILE:
        _err("Die Datei ist zu groß (höchstens 5 MB).")
    low = (name or "").lower()
    if low.endswith(".json"):
        return from_findus_json(data, rep, resolve)
    if low.endswith(".mm"):
        tree, cross = parse_freemind(data, rep)
    elif low.endswith((".xmind", ".mmap")):
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile:
            _err("Keine gültige ZIP-Datei (.xmind/.mmap).")
        if len(zf.namelist()) > 2000:
            _err("Die Datei enthält zu viele Elemente.")
        tree, cross = parse_mindmanager(zf, rep) if low.endswith(".mmap") else parse_xmind(zf, rep)
    else:
        _err("Unbekanntes Dateiformat. Erlaubt: .json (Findus), .mm (FreeMind/Freeplane), .xmind, .mmap (MindManager).")
    return validate_mindmap(to_content(tree, cross, rep)), tree["title"]
