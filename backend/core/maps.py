"""Maps (Node kind "map") are mind maps: a tree of boxes with a title, colour, icon and an optional link (web address or a Findus
page, folder, file or map), plus "see also" cross links between any two boxes. They replace the old network tab (0.9.12).

Content (latest PageRevision.content):
  {"root": Box, "cross": [{"from": id, "to": id, "label": str}]}
  Box = {"id": str, "title": str, "side"?: "l"|"r" (first level only), "color"?: key, "icon"?: key, "collapsed"?: bool,
         "link"?: {"type": "web", "url": "https://…"} | {"type": "page"|"folder"|"file"|"map", "target": <node id>, "title"?: str (shown as a hint)}, "children": [Box]}
"""
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.response import Response

COLORS = ("blau", "gruen", "orange", "rot", "violett", "grau")
ICONS = ("server", "storage", "network", "cloud", "shield", "vm", "user", "mail", "phone", "printer", "database", "lock")
NODE_LINKS = ("page", "folder", "file", "map")
MAX_NODES, MAX_DEPTH, MAX_CROSS, MAX_TITLE, MAX_URL, MAX_MARKS = 1500, 30, 300, 200, 2000, 2000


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
        if raw.get("src"):
            if not _uuid(raw["src"]):
                _err("Ungültige Quelle.")
            out["src"] = _uuid(raw["src"])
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
    result = {"root": root, "cross": cross}
    sync = content.get("sync")
    if sync:
        marks = (sync.get("marks") if isinstance(sync, dict) else None) or {}
        if not isinstance(marks, dict) or len(marks) > MAX_MARKS or any(not _uuid(k) for k in marks):
            _err("Ungültige Ordnerauswahl.")
        result["sync"] = {"marks": {_uuid(k): bool(v) for k, v in marks.items()}}
    return result


def mindmap_text(content):
    """Searchable text of a map: box titles, web addresses and cross link labels."""
    parts = []

    def walk(b):
        if not isinstance(b, dict):
            return
        if not b.get("src"):  # titles of synced boxes come from other nodes, whose readers differ: not searchable here
            parts.append(str(b.get("title") or ""))
        link = b.get("link") or {}
        if link.get("type") == "web" and not b.get("src"):
            parts.append(str(link.get("url") or ""))
        for c in b.get("children") or []:
            walk(c)

    walk((content or {}).get("root"))
    parts += [str(c.get("label") or "") for c in (content or {}).get("cross") or [] if isinstance(c, dict)]
    return " ".join(p for p in parts if p)


# ---- export / import views ----
import json as _json
from datetime import datetime, timezone as _tz

from django.db import transaction
from django.http import HttpResponse
from rest_framework.decorators import api_view, throttle_classes

from . import audit
from .export import safe
from .models import Node, PageRevision
from .permissions import PUBLISH, READ, WRITE, can, can_download
from .search import revision_text
from .throttle import ExpensiveThrottle


@api_view(["GET"])
@throttle_classes([ExpensiveThrottle])
def export_map(request, node_id):
    """The map as a .json file (format findus-map, version 1): everything the editor stores, including colours, icons, links, cross links and folding."""
    from .views import node_or_404
    node = node_or_404(request.user, node_id)
    if node.kind != Node.MAP:
        raise NotFound()
    if not can_download(request.user):
        raise PermissionDenied("Export ist für dein Konto nicht freigegeben.")
    from . import map_sync
    rev = node.revisions.first()
    content = (rev.content if rev else None) or {"root": {"id": "r", "title": node.title, "children": []}, "cross": []}
    if content.get("sync"):  # the file is a snapshot: what this user may see now, without the link to the folders
        fresh, _n, by_id = map_sync.refresh(node, content)
        content = map_sync.prune(request.user, fresh, by_id)
    content = map_sync.strip_sync(content)
    body = {"format": "findus-map", "version": 1, "title": node.title, "exported_at": datetime.now(_tz.utc).isoformat(timespec="seconds"),
            "root": content.get("root"), "cross": content.get("cross") or []}
    resp = HttpResponse(_json.dumps(body, ensure_ascii=False, indent=1), content_type="application/json; charset=utf-8")
    resp["Content-Disposition"] = f'attachment; filename="{safe(node.title)}.findus-map.json"'
    return resp


@api_view(["POST"])
@throttle_classes([ExpensiveThrottle])
def import_map(request, node_id):
    """Multipart "file" -> a new map in the folder: Findus .json, FreeMind/Freeplane .mm, XMind .xmind or MindManager .mmap."""
    from .map_import import MAX_FILE, Report, parse_file
    from .views import node_detail, node_or_404
    parent = node_or_404(request.user, node_id, WRITE)
    if parent.kind not in Node.CONTAINERS or parent.space != Node.WIKI:
        raise ValidationError({"file": "Ziel muss ein Bereich oder Ordner sein."})
    f = request.FILES.get("file")
    if f is None:
        raise ValidationError({"file": "Datei fehlt."})
    if f.size > MAX_FILE:
        raise ValidationError({"file": "Die Datei ist zu groß (höchstens 5 MB)."})
    rep = Report()

    def resolve(target):
        n = Node.objects.filter(pk=target, deleted_at=None).first()
        return n is not None and can(request.user, READ, n)

    content, title = parse_file(f.name, f.read(), rep, resolve)
    stem = f.name.rsplit(".", 1)[0].removesuffix(".findus-map")
    title = (title or stem or "Karte").strip()[:255]
    last = Node.objects.filter(parent=parent, space=parent.space, deleted_at=None).order_by("-position").first()
    with transaction.atomic():
        node = Node.objects.create(parent=parent, kind=Node.MAP, space=parent.space, title=title, position=(last.position + 1) if last else 0,
                                   status=Node.PUBLISHED if can(request.user, PUBLISH, parent) else Node.DRAFT, created_by=request.user, updated_by=request.user)
        rev = PageRevision.objects.create(node=node, content=content, user=request.user, comment=f"Import: {f.name}"[:255])
        node.search_text = revision_text(Node.MAP, rev.content, "")
        node.version += 1
        node.save()
    audit.log(request, "create", node, kind="map", imported=f.name[:120])
    count = 0
    stack = [content["root"]]
    while stack:
        b = stack.pop(); count += 1; stack += b["children"]
    return Response({"node": node_detail(request.user, node), "nodes": count, "notes": rep.messages()}, status=201)
