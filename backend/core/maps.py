"""Maps (Node kind "map") are mind maps: a tree of boxes with a title, colour, icon and an optional link (web address or a Findus
page, folder, file or map), plus "see also" cross links between any two boxes. They replace the old network tab (0.9.12).

Content (latest PageRevision.content):
  {"root": Box, "cross": [{"from": id, "to": id, "label": str}]}
  Box = {"id": str, "title": str, "side"?: "l"|"r" (first level only), "color"?: key, "icon"?: key, "collapsed"?: bool,
         "link"?: {"type": "web", "url": "https://…"} | {"type": "page"|"folder"|"file"|"map", "target": <node id>, "title"?: str (shown as a hint)}, "children": [Box]}
"""
from rest_framework.exceptions import ValidationError

COLORS = ("blau", "gruen", "orange", "rot", "violett", "grau")
ICONS = ("server", "storage", "network", "cloud", "shield", "vm", "user", "mail", "phone", "printer", "database", "lock")
NODE_LINKS = ("page", "folder", "file", "map")
MAX_NODES, MAX_DEPTH, MAX_CROSS, MAX_TITLE, MAX_URL = 1500, 30, 300, 200, 2000


def _err(msg):
    raise ValidationError({"content": msg})


def _uuid(value):
    import uuid
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError):
        return None


def _link(raw):
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict):
        _err("Ungültiger Link.")
    kind = raw.get("type")
    if kind == "web":
        url = str(raw.get("url") or "").strip()
        if not url:
            return {"type": "web", "url": ""}  # box with the web type chosen but no address yet
        if len(url) > MAX_URL or not url.lower().startswith(("http://", "https://")) or any(c.isspace() or ord(c) < 32 for c in url):
            _err("Adresse muss mit http:// oder https:// beginnen.")
        return {"type": "web", "url": url}
    if kind in NODE_LINKS:
        target = _uuid(raw.get("target"))
        if raw.get("target") and target is None:
            _err("Ungültiges Linkziel.")
        return {"type": kind, "target": target, "title": str(raw.get("title") or "")[:MAX_TITLE]}
    _err("Unbekannter Linktyp.")


def validate_mindmap(content):
    """Checks and normalizes map content; raises ValidationError. Unknown keys are dropped."""
    if not isinstance(content, dict) or not isinstance(content.get("root"), dict):
        _err("Karte braucht ein Zentrum (root).")
    seen = set()

    def box(raw, depth):
        if not isinstance(raw, dict) or depth > MAX_DEPTH:
            _err("Ungültiger Knoten oder zu tief verschachtelt.")
        bid = str(raw.get("id") or "")
        if not bid or len(bid) > 40 or bid in seen:
            _err("Knoten brauchen eindeutige Kennungen.")
        seen.add(bid)
        if len(seen) > MAX_NODES:
            _err(f"Höchstens {MAX_NODES} Knoten pro Karte.")
        out = {"id": bid, "title": str(raw.get("title") or "")[:MAX_TITLE], "children": []}
        if depth == 1 and raw.get("side") in ("l", "r"):
            out["side"] = raw["side"]
        if raw.get("color") is not None:
            if raw["color"] not in COLORS:
                _err("Unbekannte Farbe.")
            out["color"] = raw["color"]
        if raw.get("icon") is not None:
            if raw["icon"] not in ICONS:
                _err("Unbekanntes Icon.")
            out["icon"] = raw["icon"]
        if raw.get("collapsed"):
            out["collapsed"] = True
        if (link := _link(raw.get("link"))):
            out["link"] = link
        kids = raw.get("children") or []
        if not isinstance(kids, list):
            _err("children muss eine Liste sein.")
        out["children"] = [box(c, depth + 1) for c in kids]
        return out

    root = box(content["root"], 0)
    cross = []
    for c in content.get("cross") or []:
        if not isinstance(c, dict) or str(c.get("from")) not in seen or str(c.get("to")) not in seen or c.get("from") == c.get("to"):
            _err("Ungültige Querverbindung.")
        cross.append({"from": str(c["from"]), "to": str(c["to"]), "label": str(c.get("label") or "")[:60]})
    if len(cross) > MAX_CROSS:
        _err(f"Höchstens {MAX_CROSS} Querverbindungen.")
    return {"root": root, "cross": cross}


def mindmap_text(content):
    """Searchable text of a map: box titles, web addresses and cross link labels."""
    parts = []

    def walk(b):
        if not isinstance(b, dict):
            return
        parts.append(str(b.get("title") or ""))
        link = b.get("link") or {}
        if link.get("type") == "web":
            parts.append(str(link.get("url") or ""))
        for c in b.get("children") or []:
            walk(c)

    walk((content or {}).get("root"))
    parts += [str(c.get("label") or "") for c in (content or {}).get("cross") or [] if isinstance(c, dict)]
    return " ".join(p for p in parts if p)
