import pytest
from django.contrib.auth.models import Group, User
from rest_framework.test import APIClient

from .models import Node


@pytest.fixture(autouse=True)
def legacy_groups(db):
    """Migration 0015 removes the empty IT-Team/Leser groups; many tests still use them as plain groups, so recreate them."""
    from .models import NodePermission
    for name, flags in {"IT-Team": (True, True, True, False), "Leser": (True, False, False, False)}.items():
        g, _ = Group.objects.get_or_create(name=name)
        r, w, p, m = flags
        NodePermission.objects.get_or_create(node=None, group=g, defaults=dict(can_read=r, can_write=w, can_publish=p, can_manage=m))


@pytest.fixture
def user(db):
    u = User.objects.create_user("tester", password="x-test-pass-1")
    u.groups.add(Group.objects.get(name="IT-Team"))  # existing accounts were migrated into IT-Team
    # Aufgaben and Netzwerk need a team an admin released them for; this team has everything on.
    from .models import Team, TeamMember
    TeamMember.objects.create(team=Team.objects.create(name="Fixture", disabled_features=[]), user=u)
    return u


@pytest.fixture
def client(user):
    c = APIClient()
    c.force_login(user)  # session login also covers the plain Django download view
    return c


def create(client, kind, title, parent=None):
    r = client.post("/api/nodes", {"kind": kind, "title": title, "parent": str(parent) if parent else None},
                    format="json")
    assert r.status_code == 201, r.content
    return r.json()["id"]


def test_anonymous_sees_nothing(client, db):
    area = create(client, "area", "IT")
    page = create(client, "page", "Seite", area)
    anon = APIClient()
    assert [n["title"] for n in anon.get("/api/tree").json()] == ["FAQ für Anwender"]  # only the public area
    assert anon.get(f"/api/nodes/{page}").status_code == 404
    assert anon.get(f"/api/nodes/{page}/history").status_code == 404
    assert anon.put(f"/api/pages/{page}/content", {"html": "x", "base_version": 1}, format="json").status_code == 404


def test_tree_and_breadcrumb(client):
    area = create(client, "area", "IT")
    folder = create(client, "folder", "Server", area)
    page = create(client, "page", "Proxmox", folder)
    assert [n["title"] for n in client.get("/api/tree").json()] == ["FAQ für Anwender", "IT"]  # FAQ from migration 0005
    assert client.get(f"/api/tree?parent={area}").json()[0]["has_children"] is True
    crumbs = client.get(f"/api/nodes/{page}").json()["breadcrumb"]
    assert [c["title"] for c in crumbs] == ["IT", "Server"]


def test_parent_rules(client):
    area = create(client, "area", "IT")
    page = create(client, "page", "P", area)
    assert client.post("/api/nodes", {"kind": "folder", "title": "x"}, format="json").status_code == 400
    assert client.post("/api/nodes", {"kind": "page", "title": "x", "parent": page}, format="json").status_code == 400
    assert client.post("/api/nodes", {"kind": "area", "title": "x", "parent": area}, format="json").status_code == 400


def test_move_and_no_cycle(client):
    area = create(client, "area", "IT")
    a = create(client, "folder", "A", area)
    b = create(client, "folder", "B", a)
    assert client.patch(f"/api/nodes/{a}", {"parent": b}, format="json").status_code == 400
    assert client.patch(f"/api/nodes/{b}", {"parent": area}, format="json").status_code == 200
    assert Node.objects.get(pk=b).parent_id.hex == area.replace("-", "")


def test_soft_delete_hides_subtree(client):
    area = create(client, "area", "IT")
    folder = create(client, "folder", "F", area)
    page = create(client, "page", "P", folder)
    assert client.delete(f"/api/nodes/{folder}").status_code == 204
    assert client.get(f"/api/tree?parent={area}").json() == []
    assert client.get(f"/api/nodes/{page}").status_code == 404
    assert Node.objects.get(pk=page).deleted_at is not None


def test_page_save_conflict_and_sanitize(client):
    page = create(client, "page", "P", create(client, "area", "IT"))
    r = client.put(f"/api/pages/{page}/content",
                   {"html": "<p>ok<script>alert(1)</script></p><img src=x onerror=alert(1)>", "base_version": 1},
                   format="json")
    assert r.status_code == 200
    assert "script" not in r.json()["content_html"] and "onerror" not in r.json()["content_html"]
    assert r.json()["version"] == 2
    stale = client.put(f"/api/pages/{page}/content", {"html": "<p>alt</p>", "base_version": 1}, format="json")
    assert stale.status_code == 409
    assert stale.json()["current"]["content_html"].startswith("<p>ok")


def test_sanitize_keeps_drawio_block_only(client):
    page = create(client, "page", "P", create(client, "area", "IT"))
    html = '<div data-drawio="0d6c1a52-0000-4000-8000-000000000001" onclick="x()" style="a"></div>'
    r = client.put(f"/api/pages/{page}/content", {"html": html, "base_version": 1}, format="json")
    assert r.json()["content_html"] == '<div data-drawio="0d6c1a52-0000-4000-8000-000000000001"></div>'


def test_restore_creates_new_revision(client):
    page = create(client, "page", "P", create(client, "area", "IT"))
    client.put(f"/api/pages/{page}/content", {"html": "<p>eins</p>", "base_version": 1}, format="json")
    client.put(f"/api/pages/{page}/content", {"html": "<p>zwei</p>", "base_version": 2}, format="json")
    hist = client.get(f"/api/nodes/{page}/history").json()
    assert len(hist) == 2
    first = hist[-1]["id"]
    r = client.post(f"/api/nodes/{page}/history/{first}/restore")
    assert r.json()["content_html"] == "<p>eins</p>"
    assert len(client.get(f"/api/nodes/{page}/history").json()) == 3


# --- files & OnlyOffice ---------------------------------------------------------------------------------------

import jwt
from django.core.files.uploadedfile import SimpleUploadedFile


@pytest.fixture(autouse=True)
def media_tmp(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.ONLYOFFICE_JWT_SECRET = "test-secret"


def upload(client, parent, name, data=b"hello", ctype="application/octet-stream"):
    r = client.post("/api/files", {"parent": parent, "file": SimpleUploadedFile(name, data, ctype)}, format="multipart")
    assert r.status_code == 201, r.content
    return r.json()


def test_upload_download_requires_login(client):
    area = create(client, "area", "IT")
    node = upload(client, area, "notes.txt", b"geheim")
    v = node["versions"][0]
    assert v["size"] == 6 and v["mime"] == "text/plain"
    r = client.get(v["url"])
    assert r.status_code == 200 and b"".join(r.streaming_content) == b"geheim"
    assert r["Content-Security-Policy"] == "sandbox"
    assert APIClient().get(v["url"]).status_code == 404


def test_html_is_never_inline(client):
    node = upload(client, create(client, "area", "IT"), "evil.html", b"<script>alert(1)</script>", "text/html")
    r = client.get(node["versions"][0]["url"])
    assert r["Content-Disposition"].startswith("attachment")


def test_file_versions_and_restore(client):
    node = upload(client, create(client, "area", "IT"), "a.txt", b"v1")
    r = client.post(f"/api/files/{node['id']}/versions", {"file": SimpleUploadedFile("a.txt", b"v2")}, format="multipart")
    versions = r.json()["versions"]
    assert len(versions) == 2
    r = client.post(f"/api/files/{node['id']}/versions/{versions[-1]['id']}/restore")
    newest = r.json()["versions"][0]
    assert newest["source"] == "restore" and len(r.json()["versions"]) == 3
    assert b"".join(client.get(newest["url"]).streaming_content) == b"v1"


def test_onlyoffice_config_signed(client):
    node = upload(client, create(client, "area", "IT"), "brief.docx", b"PK")
    cfg = client.get(f"/api/files/{node['id']}/onlyoffice-config?mode=edit").json()["config"]
    assert cfg["documentType"] == "word" and cfg["editorConfig"]["mode"] == "edit"
    assert cfg["document"]["url"].startswith("http://web:8000/internal/oo-download/")
    assert client.get(f"/api/files/{node['id']}/onlyoffice-config").json()["api_js"].startswith("/office/")
    payload = jwt.decode(cfg["token"], "test-secret", algorithms=["HS256"])
    assert payload["document"]["key"] == cfg["document"]["key"]
    assert APIClient().get(f"/api/files/{node['id']}/onlyoffice-config").status_code == 404


def test_onlyoffice_callback_rejects_bad_jwt(client):
    node = upload(client, create(client, "area", "IT"), "brief.docx", b"PK")
    cfg = client.get(f"/api/files/{node['id']}/onlyoffice-config?mode=edit").json()["config"]
    path = cfg["editorConfig"]["callbackUrl"].replace("http://web:8000", "")
    forged = jwt.encode({"status": 2, "url": "http://onlyoffice/x"}, "wrong", algorithm="HS256")
    assert client.post(path, {"token": forged}, format="json").status_code == 403
    assert client.post(path, {}, format="json").status_code == 403
    ok = jwt.encode({"status": 1}, "test-secret", algorithm="HS256")
    assert client.post(path, {"token": ok}, format="json").json() == {"error": 0}
    evil = jwt.encode({"status": 2, "url": "http://evil.example/x"}, "test-secret", algorithm="HS256")
    assert client.post(path, {"token": evil}, format="json").status_code == 400


def test_services_dashboard(client, monkeypatch):
    from . import services
    monkeypatch.setattr(services, "SERVICES_FILE", services.settings.BASE_DIR / "services.example.json")
    monkeypatch.setattr(services, "is_up", lambda url: "192.0.2.10" in url)
    services._cache.clear()
    assert APIClient().get("/api/services").status_code == 404
    items = client.get("/api/services").json()
    assert items and all({"group", "name", "icon", "url", "online"} <= set(s) for s in items)
    assert next(s for s in items if "192.0.2.10" in s["url"])["online"] is True
    assert not any(k in str(items).lower() for k in ("password", "passwort", "token"))


def test_tcp_check_and_shared_cache(monkeypatch):
    import socket
    from . import services
    services._cache.clear()
    calls = []
    monkeypatch.setattr(socket, "create_connection", lambda addr, timeout: calls.append(addr) or socket.socket())
    assert services.check_all(["tcp://10.0.0.1:22"]) == {"tcp://10.0.0.1:22": True}
    services.check_all(["tcp://10.0.0.1:22", "tcp://10.0.0.1:22"])
    assert calls == [("10.0.0.1", 22)]  # second call served from cache


def _zip(parts):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, xml in parts.items():
            z.writestr(name, xml)
    return buf.getvalue()


def _pdf(text):
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, o)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)


def test_search_pages_files_and_visibility(client):
    from django.core.files.uploadedfile import SimpleUploadedFile
    area = create(client, "area", "IT")
    folder = create(client, "folder", "Alt", area)
    page = create(client, "page", "Router", area)
    client.put(f"/api/pages/{page}/content", {"html": "<p>Die Firewallregeln</p><p>schützen das Netzwerk.</p>",
                                               "base_version": 1}, format="json")
    files = {
        "plan.docx": _zip({"word/document.xml": "<w:p><w:t>Notstromaggregat</w:t><w:t>Wartung</w:t></w:p>"}),
        "liste.xlsx": _zip({"xl/sharedStrings.xml": "<sst><si><t>Seriennummer</t></si><si><t>Zugangspunkt</t></si></sst>"}),
        "handbuch.pdf": _pdf("Druckerwartung Quartal"),
        "netz.drawio": b'<mxfile><diagram><mxCell value="Switch &lt;b&gt;10.99.1.6&lt;/b&gt;"/></diagram></mxfile>',
        "kaputt.pdf": b"not a pdf",
    }
    for name, data in files.items():
        r = client.post("/api/files", {"parent": area, "file": SimpleUploadedFile(name, data)}, format="multipart")
        assert r.status_code == 201, r.content
    hidden = create(client, "page", "Firewallregeln alt", folder)

    def titles(q):
        return [h["title"] for h in client.get("/api/search", {"q": q}).json()]

    hits = client.get("/api/search", {"q": "firewallregel netzw"}).json()
    assert [h["title"] for h in hits] == ["Router"]  # German stemming plus prefix, all words required
    assert "\x02Firewallregeln\x03" in hits[0]["snippet"] and hits[0]["path"] == "IT"
    assert titles("notstrom") == ["plan.docx"]
    assert titles("zugangspunkt") == ["liste.xlsx"]
    assert titles("druckerwartung") == ["handbuch.pdf"]
    assert titles("10.99.1.6") == ["netz.drawio"]
    assert set(titles("firewallregeln")) == {"Router", "Firewallregeln alt"}  # title-only match counts
    assert client.delete(f"/api/nodes/{folder}").status_code == 204
    assert titles("firewallregeln") == ["Router"]  # deleted parent hides the child
    assert hidden not in [h["id"] for h in client.get("/api/search", {"q": "alt"}).json()]
    assert APIClient().get("/api/search", {"q": "router"}).json() == []
    for q in ["", "&|!():*'", "' | 'x"]:
        assert client.get("/api/search", {"q": q}).status_code == 200


def test_new_file_version_replaces_search_text(client):
    from django.core.files.uploadedfile import SimpleUploadedFile
    area = create(client, "area", "IT")
    node = client.post("/api/files", {"parent": area, "file": SimpleUploadedFile("a.txt", b"Kaffeemaschine")},
                       format="multipart").json()["id"]
    client.post(f"/api/files/{node}/versions", {"file": SimpleUploadedFile("a.txt", b"Teekocher")}, format="multipart")
    assert client.get("/api/search", {"q": "kaffeemaschine"}).json() == []
    assert len(client.get("/api/search", {"q": "teekocher"}).json()) == 1


def test_onlyoffice_callback_via_alias_and_office_path(client, settings, monkeypatch):
    import io
    from . import files
    settings.WIKI_HOSTS = ["192.0.2.4", "findus.example.org"]
    fetched = []
    monkeypatch.setattr(files.urllib.request, "urlopen", lambda url, timeout: fetched.append(url) or io.BytesIO(b"PK new"))
    node = upload(client, create(client, "area", "IT"), "brief.docx", b"PK")
    cfg = client.get(f"/api/files/{node['id']}/onlyoffice-config?mode=edit").json()["config"]
    path = cfg["editorConfig"]["callbackUrl"].replace("http://web:8000", "")
    saved = jwt.encode({"status": 2, "url": "https://findus.example.org/office/cache/files/k/output.docx?md5=x"}, "test-secret",
                       algorithm="HS256")
    assert client.post(path, {"token": saved}, format="json").json() == {"error": 0}
    assert fetched == ["http://onlyoffice/cache/files/k/output.docx?md5=x"]
    assert len(client.get(f"/api/nodes/{node['id']}").json()["versions"]) == 2


def test_alias_host_allowed(client, settings):
    settings.ALLOWED_HOSTS = ["192.0.2.4", "findus.example.org"]
    assert client.get("/api/health", HTTP_HOST="findus.example.org").status_code == 200
    assert client.get("/api/health", HTTP_HOST="evil.example").status_code == 400


def test_export_markdown_zip_and_permissions(client, monkeypatch):
    import io, zipfile
    area = create(client, "area", "Handbücher")
    folder = create(client, "folder", "Netz/Plan", area)
    img = upload(client, area, "bild.png", b"PNG", "image/png")
    plan = upload(client, folder, "Netz.drawio", b"<mxfile/>", "application/xml")
    page = create(client, "page", "Proxmox", folder)
    html = (f'<h2>Zweck</h2><p>Hypervisor <strong>PVE1</strong></p><img src="/media-dl/{img["versions"][0]["id"]}">'
            f'<div data-drawio="{plan["id"]}"></div>')
    client.put(f"/api/pages/{page}/content", {"html": html, "base_version": 1}, format="json")
    gone = create(client, "page", "Alt", folder)
    client.delete(f"/api/nodes/{gone}")
    r = client.get(f"/api/nodes/{area}/export?type=md")
    assert r.status_code == 200 and r["Content-Type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    assert "Handbücher/bild.png" in names and "Handbücher/Netz_Plan/Netz.drawio" in names
    md = z.read("Handbücher/Netz_Plan/Proxmox.md").decode()
    assert md.startswith("# Proxmox") and "## Zweck" in md and "**PVE1**" in md
    assert "../../_medien/" in md and "Schaubild: Netz.drawio" in md
    assert not any("Alt" in n for n in names)  # deleted pages stay out
    assert sum(n.startswith("_medien/") for n in names) == 2
    assert APIClient().get(f"/api/nodes/{area}/export?type=md").status_code == 404
    assert client.get(f"/api/nodes/{plan['id']}/export").status_code == 400
    monkeypatch.setattr("core.export.can", lambda user, action, node: node.title != "Netz/Plan")
    names = set(zipfile.ZipFile(io.BytesIO(client.get(f"/api/nodes/{area}/export?type=md").content)).namelist())
    assert "Handbücher/bild.png" in names and not any("Proxmox" in n for n in names)  # unreadable subtree skipped


def test_export_pdf_via_onlyoffice(client, monkeypatch, settings):
    import io, json
    from . import export
    area = create(client, "area", "IT")
    page = create(client, "page", "Seite", area)
    client.put(f"/api/pages/{page}/content", {"html": "<p>Hallo</p>", "base_version": 1}, format="json")
    calls = []

    def fake_urlopen(req, timeout):
        if hasattr(req, "data"):  # the ConvertService request
            body = json.loads(req.data)
            calls.append(body)
            token = body["url"].rsplit("/", 1)[1]
            html = client.get(f"/internal/export-html/{token}").getvalue().decode()  # what OnlyOffice would fetch
            assert "<h1>IT</h1>" in html and "Hallo" in html
            return io.BytesIO(json.dumps({"endConvert": True, "fileUrl": "http://onlyoffice/cache/files/x/out.pdf"}).encode())
        calls.append(req)
        return io.BytesIO(b"%PDF-1.7 test")

    monkeypatch.setattr(export.urllib.request, "urlopen", fake_urlopen)
    r = client.get(f"/api/nodes/{area}/export?type=pdf")
    assert r.status_code == 200 and r.content == b"%PDF-1.7 test" and r["Content-Type"] == "application/pdf"
    assert calls[0]["filetype"] == "html" and calls[0]["outputtype"] == "pdf" and calls[1] == "http://onlyoffice/cache/files/x/out.pdf"
    assert not list((settings.MEDIA_ROOT / export.TMP_DIR).iterdir())  # temporary HTML removed
    assert client.get("/internal/export-html/forged").status_code == 404


# --- Rechte, Gruppen, öffentlicher Bereich, Audit-Log ----------------------------------------------------------

def _member(name, group=None):
    u = User.objects.create_user(name, password="x-test-pass-1")
    if group:
        u.groups.add(Group.objects.get(name=group))
    c = APIClient()
    c.force_login(u)
    return u, c


def _grant(client, node, group, **flags):
    rows = [{"group": Group.objects.get(name=group).id, **flags}]
    r = client.put(f"/api/nodes/{node}/permissions", {"rows": rows}, format="json")
    assert r.status_code == 200, r.content


@pytest.fixture
def admin(db):
    u = User.objects.create_superuser("chef", password="x-test-pass-1")
    c = APIClient()
    c.force_login(u)
    return c


def test_migration_groups_and_public_faq(db):
    from .models import NodePermission
    flags = {p.group.name: (p.can_read, p.can_write, p.can_publish, p.can_manage)
             for p in NodePermission.objects.filter(node=None).select_related("group")}
    assert flags == {"Admin": (True, True, True, True), "IT-Team": (True, True, True, False),
                     "Leser": (True, False, False, False)}
    faq = Node.objects.get(parent=None, title="FAQ für Anwender")
    assert faq.is_public and faq.children.get().status == "published"


def test_inheritance_is_union_over_ancestors(admin, db):
    Group.objects.create(name="Technik")
    area = create(admin, "area", "IT")
    folder = create(admin, "folder", "Server", area)
    page = create(admin, "page", "Proxmox", folder)
    other = create(admin, "page", "Andere", create(admin, "area", "Personal"))
    _, c = _member("tom", "Technik")
    assert c.get(f"/api/nodes/{page}").status_code == 404  # no rights at all: invisible
    _grant(admin, area, "Technik", can_read=True)
    _grant(admin, folder, "Technik", can_read=True, can_write=True)
    assert c.get(f"/api/nodes/{page}").json()["permissions"] == {"read": True, "write": True, "publish": False, "manage": False}
    assert c.get(f"/api/nodes/{area}").json()["permissions"]["write"] is False
    assert c.patch(f"/api/nodes/{area}", {"title": "x"}, format="json").status_code == 403  # readable, not writable
    assert c.get(f"/api/nodes/{other}").status_code == 404
    assert [n["title"] for n in c.get("/api/tree").json()] == ["FAQ für Anwender", "IT"]  # public areas are open to everyone
    # Writer without publish right: new pages start as drafts and cannot be published by them.
    new = c.post("/api/nodes", {"kind": "page", "title": "Neu", "parent": folder}, format="json").json()
    assert new["status"] == "draft"
    assert c.patch(f"/api/nodes/{new['id']}", {"status": "published"}, format="json").status_code == 403
    assert c.get(f"/api/nodes/{folder}/permissions").status_code == 403  # no manage right
    inherited = {g["name"]: g for g in admin.get(f"/api/nodes/{folder}/permissions").json()["groups"]}
    assert inherited["Technik"]["inherited"]["can_read"] and inherited["Technik"]["own"]["can_write"]
    # Global rights of IT-Team no longer reach nodes (only node=None questions); areas carry their own rows.
    assert inherited["IT-Team"]["inherited"] == {"can_read": False, "can_write": False, "can_publish": False, "can_manage": False}


def test_group_roles(admin, db):
    area = create(admin, "area", "IT")
    page = create(admin, "page", "Proxmox", area)
    draft = create(admin, "page", "Entwurf", area)
    admin.patch(f"/api/nodes/{draft}", {"status": "draft"}, format="json")
    from .models import NodePermission
    NodePermission.objects.create(node_id=area, group=Group.objects.get(name="Leser"))
    NodePermission.objects.create(node_id=area, group=Group.objects.get(name="IT-Team"), can_write=True, can_publish=True)
    _, reader = _member("lisa", "Leser")
    assert reader.get(f"/api/nodes/{page}").status_code == 200
    assert reader.get(f"/api/nodes/{draft}").status_code == 404  # drafts only for writers
    assert reader.put(f"/api/pages/{page}/content", {"html": "x", "base_version": 1}, format="json").status_code == 403
    assert reader.post("/api/nodes", {"kind": "area", "title": "x"}, format="json").status_code == 404
    assert reader.get("/api/services").status_code == 200
    _, it = _member("ina", "IT-Team")
    assert it.post("/api/nodes", {"kind": "area", "title": "Neu"}, format="json").status_code == 201
    assert it.get(f"/api/nodes/{draft}").status_code == 200
    assert it.patch(f"/api/nodes/{draft}", {"status": "published"}, format="json").status_code == 200
    assert it.get(f"/api/nodes/{area}/permissions").status_code == 403
    assert it.patch(f"/api/nodes/{area}", {"is_public": True}, format="json").status_code == 403
    _, nobody = _member("nemo")
    assert [n["title"] for n in nobody.get("/api/tree").json()] == ["FAQ für Anwender"] and nobody.get("/api/services").status_code == 404


def test_anonymous_sees_only_published_public_content(admin, db):
    from django.core.files.uploadedfile import SimpleUploadedFile
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    pub = create(admin, "page", "Drucker einrichten", faq)
    admin.put(f"/api/pages/{pub}/content", {"html": "<p>Druckertreiber Anleitung</p>", "base_version": 1}, format="json")
    draft = create(admin, "page", "Druckertreiber Entwurf", faq)
    admin.patch(f"/api/nodes/{draft}", {"status": "draft"}, format="json")
    secret = create(admin, "page", "Druckertreiber intern", create(admin, "area", "IT"))
    up = admin.post("/api/files", {"parent": faq, "file": SimpleUploadedFile("faq.txt", b"Druckertreiber")}, format="multipart")
    private = admin.post("/api/files", {"parent": Node.objects.get(title="IT").id,
                                        "file": SimpleUploadedFile("geheim.txt", b"Druckertreiber")}, format="multipart")
    anon = APIClient()
    assert [n["title"] for n in anon.get("/api/tree").json()] == ["FAQ für Anwender"]
    assert anon.get(f"/api/nodes/{pub}").status_code == 200
    assert anon.get(f"/api/nodes/{pub}").json()["permissions"] == {"read": True, "write": False, "publish": False, "manage": False}
    for node in (draft, secret):
        assert anon.get(f"/api/nodes/{node}").status_code == 404
        assert anon.get(f"/api/nodes/{node}/history").status_code == 404
    assert anon.put(f"/api/pages/{pub}/content", {"html": "x", "base_version": 2}, format="json").status_code == 403
    assert anon.post("/api/nodes", {"kind": "page", "title": "x", "parent": faq}, format="json").status_code == 403
    assert sorted(h["title"] for h in anon.get("/api/search", {"q": "druckertreiber"}).json()) == ["Drucker einrichten", "faq.txt"]
    assert anon.get(up.json()["versions"][0]["url"]).status_code == 200
    assert anon.get(private.json()["versions"][0]["url"]).status_code == 404
    for path in ("/api/services", "/api/pages", f"/api/nodes/{faq}/permissions"):
        assert anon.get(path).status_code in (403, 404), path
    # Withdrawing publication or the public flag hides it again.
    admin.patch(f"/api/nodes/{faq}", {"is_public": False}, format="json")
    assert anon.get(f"/api/nodes/{pub}").status_code == 404 and anon.get("/api/tree").json() == []


def test_audit_log(admin, db, client):
    from .models import AuditLog
    area = create(admin, "area", "IT")
    folder = create(admin, "folder", "A", area)
    admin.patch(f"/api/nodes/{folder}", {"title": "B"}, format="json")
    admin.patch(f"/api/nodes/{folder}", {"parent": create(admin, "area", "Ziel")}, format="json")
    _grant(admin, area, "Leser", can_read=True)
    admin.delete(f"/api/nodes/{folder}")
    APIClient().post("/api/auth/login", {"username": "chef", "password": "falsch"}, format="json",
                     HTTP_X_REAL_IP="198.51.100.20", HTTP_X_FORWARDED_FOR="203.0.113.1")  # only Caddy's X-Real-IP is trusted, not a client's own X-Forwarded-For
    APIClient().post("/api/auth/login", {"username": "chef", "password": "x-test-pass-1"}, format="json")
    log = list(AuditLog.objects.exclude(action="password").order_by("id").values_list("action", "node_title", "username"))
    assert [a for a, _, _ in log] == ["create", "create", "update", "create", "move", "permissions", "delete",
                                      "login_failed", "login"]
    assert log[2][1] == "B" and log[-1][2] == "chef"
    failed = AuditLog.objects.get(action="login_failed")
    assert failed.ip == "198.51.100.20" and failed.user is None and failed.username == "chef"  # from X-Real-IP, the spoofed X-Forwarded-For is ignored
    assert AuditLog.objects.get(action="permissions").details["after"] == {
        "Leser": {"can_read": True, "can_write": False, "can_publish": False, "can_manage": False}}


def test_theme_setting_per_user(client, db):
    assert client.get("/api/auth/me").json()["theme"] == "auto"
    assert client.put("/api/auth/settings", {"theme": "dark"}, format="json").json()["theme"] == "dark"
    assert client.get("/api/auth/me").json()["theme"] == "dark"
    assert client.put("/api/auth/settings", {"theme": "pink"}, format="json").status_code == 400
    assert APIClient().put("/api/auth/settings", {"theme": "dark"}, format="json").status_code == 403


# --- v0.6: teams, rights per folder, download right, trash, audit ----------------------------------------------

def _team(admin, name, leader, members=(), released=True):
    """Creates a team; by default an admin also releases Aufgaben (new teams start without it)."""
    rows = [{"user": leader.id, "is_leader": True}] + [{"user": u.id, "can_write": w} for u, w in members]
    r = admin.post("/api/teams", {"name": name, "members": rows}, format="json")
    assert r.status_code == 201, r.content
    team = r.json()
    if released:
        r = admin.patch(f"/api/teams/{team['id']}", {"features": {"tasks": True}}, format="json")
        assert r.status_code == 200, r.content
        team = r.json()
    return team


def test_team_area_visible_only_to_members(admin, db):
    lead, lc = _member("lea")
    reader, rc = _member("rudi")
    writer, wc = _member("willi")
    _, other = _member("ida", "IT-Team")  # global IT-Team rights must not reach a team area
    team = _team(admin, "Netz", lead, [(reader, False), (writer, True)])
    area = team["area"]
    page = create(lc, "page", "Intern", area)
    assert rc.get(f"/api/nodes/{page}").status_code == 200
    assert rc.put(f"/api/pages/{page}/content", {"html": "x", "base_version": 1}, format="json").status_code == 403
    assert wc.put(f"/api/pages/{page}/content", {"html": "x", "base_version": 1}, format="json").status_code == 200
    assert other.get(f"/api/nodes/{page}").status_code == 404
    assert [n["title"] for n in other.get("/api/tree").json()] == [] or "Netz" not in [n["title"] for n in other.get("/api/tree").json()]
    assert any(n["title"] == "Netz" for n in admin.get("/api/tree").json())
    # Leader: may change the write right of a member, nothing else.
    r = lc.patch(f"/api/teams/{team['id']}", {"members": [{"user": lead.id, "is_leader": True}, {"user": reader.id, "can_write": True},
                                                       {"user": writer.id, "can_write": True}]}, format="json")
    assert r.status_code == 200
    assert rc.put(f"/api/pages/{page}/content", {"html": "y", "base_version": 2}, format="json").status_code == 200
    assert lc.patch(f"/api/teams/{team['id']}", {"members": [{"user": lead.id, "is_leader": True}]}, format="json").status_code == 403
    assert lc.post("/api/teams", {"name": "X", "members": []}, format="json").status_code == 403
    assert wc.patch(f"/api/teams/{team['id']}", {"trash_days": 5}, format="json").status_code == 404  # writer is not a leader


def test_download_right(admin, db):
    from django.core.files.uploadedfile import SimpleUploadedFile
    area = create(admin, "area", "Doku")
    f = admin.post("/api/files", {"parent": area, "file": SimpleUploadedFile("a.txt", b"hallo")}, format="multipart").json()
    from .models import NodePermission
    NodePermission.objects.create(node_id=area, group=Group.objects.get(name="Leser"))
    u, c = _member("lisa", "Leser")
    url = f["versions"][0]["url"]
    assert c.get(url + "?download=1").status_code == 200
    assert admin.patch(f"/api/admin/users/{u.id}", {"can_download": False}, format="json").status_code == 200
    assert c.get(url + "?download=1").status_code == 403
    assert c.get(url).status_code == 200  # inline (images in pages) stays
    assert c.get(f"/api/nodes/{area}/export?type=md").status_code == 403
    assert c.get("/api/auth/me").json()["can_download"] is False
    assert c.get("/api/admin/users").status_code == 403


def test_rights_per_folder(admin, db):
    area = create(admin, "area", "Doku")
    sub = create(admin, "folder", "Drucker", area)
    _, it = _member("ina", "IT-Team")
    from .models import NodePermission
    NodePermission.objects.create(node_id=area, group=Group.objects.get(name="IT-Team"), can_write=True)
    data = admin.get("/api/admin/folders").json()
    row = {r["title"]: r for r in data["rows"]}
    assert row["Doku"]["vis"]["badge"] == "Nur IT-Team" and row["Drucker"]["inherit"] is True
    assert row["Drucker"]["vis"]["text"].endswith("(geerbt)")
    g = next(p["key"] for p in data["principals"] if p["label"] == "Leser")
    # "Ohne Anmeldung" exists only inside the FAQ: anywhere else it is refused
    r = admin.put("/api/admin/folders/save", {"rows": [{"id": sub, "inherit": False, "public": True, "cells": {}}]}, format="json")
    assert r.status_code == 400
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    fsub = create(admin, "folder", "Drucker FAQ", faq)
    fpage = create(admin, "page", "Treiber", fsub)
    assert APIClient().get(f"/api/nodes/{fpage}").status_code == 200  # inherited from the public FAQ
    r = admin.put("/api/admin/folders/save", {"faq": True, "rows": [{"id": fsub, "inherit": False, "public": False, "cells": {}}]}, format="json")
    assert r.status_code == 200
    assert APIClient().get(f"/api/nodes/{fpage}").status_code == 404  # a private FAQ folder
    admin.put("/api/admin/folders/save", {"faq": True, "rows": [{"id": fsub, "inherit": True}]}, format="json")
    assert APIClient().get(f"/api/nodes/{fpage}").status_code == 200
    assert [r["title"] for r in admin.get("/api/admin/folders?faq=1").json()["rows"]][:1] == ["FAQ für Anwender"]
    # The per-team folder matrix is gone: folders are shared with other teams (test_share_folder_with_other_teams)
    lead, lc = _member("lea")
    team = _team(admin, "Netz", lead)
    assert lc.get(f"/api/admin/folders?team={team['id']}").status_code == 404 and admin.get(f"/api/admin/folders?team={team['id']}").status_code == 404
    assert lc.put("/api/admin/folders/save", {"team": team["id"], "rows": []}, format="json").status_code == 404
    assert lc.get("/api/admin/folders").status_code == 403 and lc.get("/api/admin/folders?faq=1").status_code == 403


def test_share_folder_with_other_teams(admin, db):
    from .models import AuditLog
    la, lac = _member("lea"); ma, mac = _member("mia"); lb, lbc = _member("leo"); mb, mbc = _member("max")
    a = _team(admin, "Netz", la, [(ma, True)])
    b = _team(admin, "Team IT", lb, [(mb, False)])
    folder = create(lac, "folder", "Gemeinsam", a["area"])
    page = create(lac, "page", "Anleitung", folder)
    other = create(lac, "folder", "Intern", a["area"])
    shares = lambda c, n=folder: c.get(f"/api/nodes/{n}/shares")
    put = lambda c, teams, n=folder: c.put(f"/api/nodes/{n}/shares", {"teams": teams}, format="json")
    # Nothing is visible to the other team before the leader shares.
    assert mbc.get(f"/api/nodes/{folder}").status_code == 404 and mbc.get("/api/shares/incoming").json() == []
    # Only the leader of the owning team (and admins) share: members, the other team's leader and anonymous visitors cannot.
    for c in (mac, lbc, mbc, APIClient()):
        assert put(c, [{"team": b["id"], "edit": False}]).status_code in (403, 404)
    assert put(lbc, [{"team": b["id"]}], other).status_code in (403, 404)
    # Validation: the own team, unknown teams, pages and areas are refused.
    assert put(lac, [{"team": a["id"]}]).status_code == 400 and put(lac, [{"team": 99999}]).status_code == 400
    assert put(lac, [{"team": b["id"]}], page).status_code == 200 and put(lac, [{"team": b["id"]}], a["area"]).status_code == 400  # single pages can be shared (0.9.8), the area itself not
    put(lac, [], page)
    # Read-only share: the other team sees the folder and what is below it, nothing else, and cannot write.
    r = put(lac, [{"team": b["id"], "edit": False}])
    assert r.status_code == 200 and r.json()["shared"] == [{"team": b["id"], "name": "Team IT", "edit": False}]
    assert mbc.get(f"/api/nodes/{folder}").status_code == 200 and mbc.get(f"/api/nodes/{page}").status_code == 200
    assert mbc.get(f"/api/nodes/{other}").status_code == 404 and mbc.get(f"/api/nodes/{a['area']}").status_code == 404
    assert [n["id"] for n in mbc.get(f"/api/tree?parent={folder}").json()] == [page]
    assert mbc.put(f"/api/pages/{page}/content", {"html": "<p>x</p>", "base_version": 1}, format="json").status_code == 403
    # The receiving team neither hands the folder on nor changes sharing or rights in it: only the owning team (and admins) do.
    c3 = _team(admin, "Dritte", _member("dora")[0])
    sub = create(lac, "folder", "Unter", folder)
    for c in (lbc, mbc):
        assert put(c, [{"team": c3["id"], "edit": False}]).status_code == 403  # no re-share to a third team
        assert put(c, [], sub).status_code == 403 and put(c, [{"team": c3["id"]}], sub).status_code == 403
        assert c.put(f"/api/nodes/{folder}/permissions", {"rows": []}, format="json").status_code in (403, 404)
        assert c.get(f"/api/nodes/{folder}/shares").json()["can_manage"] is False
    assert {n["title"]: n["can_share"] for n in lbc.get(f"/api/tree?parent={folder}").json() if n["kind"] == "folder"} == {"Unter": False}
    assert [s["team"] for s in shares(lac).json()["shared"]] == [b["id"]]  # nothing changed
    # Inside the shared folder the page opens in the receiving team's tab and its path starts at the shared folder.
    d = mbc.get(f"/api/nodes/{page}").json()
    assert d["via_team"] == b["id"] and [x["id"] for x in d["breadcrumb"]] == [folder] and "via_team" not in lac.get(f"/api/nodes/{page}").json()
    assert mbc.get(f"/api/nodes/{folder}").json()["breadcrumb"] == []
    # Everyone who may read the folder sees to whom it is shared; only the leader may change it.
    for c in (lac, mac, mbc, lbc):
        s = shares(c).json()
        assert s["shared"] == [{"team": b["id"], "name": "Team IT", "edit": False}] and s["owner"] == "Netz"
        assert s["can_manage"] is (c is lac) and bool(s["teams"]) is (c is lac)
    tree = {n["title"]: n for n in lac.get(f"/api/tree?parent={a['area']}").json()}
    assert tree["Gemeinsam"]["shared"] == ["Team IT"] and tree["Gemeinsam"]["can_share"] is True and tree["Intern"]["shared"] == []
    assert {n["title"]: n["can_share"] for n in mac.get(f"/api/tree?parent={a['area']}").json()} == {"Gemeinsam": False, "Intern": False}
    # "Von anderen Teams": the target team lists the folder, the owning team does not.
    inc = mbc.get("/api/shares/incoming").json()
    strip = lambda rows: [{k: v for k, v in r.items() if k != "can_leave"} for r in rows]
    assert strip(inc) == [{"id": folder, "kind": "folder", "title": "Gemeinsam", "from_team": "Netz", "edit": False, "to": "Team IT", "to_user": False}] and strip(lbc.get("/api/shares/incoming").json()) == strip(inc)
    assert mac.get("/api/shares/incoming").json() == [] and APIClient().get("/api/shares/incoming").status_code in (401, 403)
    # With edit the other team's writers write; the folder itself still cannot be moved or deleted from there.
    assert put(lac, [{"team": b["id"], "edit": True}]).json()["shared"][0]["edit"] is True
    assert lbc.put(f"/api/pages/{page}/content", {"html": "<p>x</p>", "base_version": 1}, format="json").status_code == 200
    assert mbc.put(f"/api/pages/{page}/content", {"html": "<p>y</p>", "base_version": 2}, format="json").status_code == 403  # read-only member of Team IT
    assert put(lbc, [{"team": c3["id"], "edit": True}]).status_code == 403  # even with edit rights the folder is not theirs to share
    assert lbc.delete(f"/api/nodes/{folder}").status_code == 403
    assert lbc.patch(f"/api/nodes/{folder}", {"parent": None}, format="json").status_code == 403
    assert lbc.patch(f"/api/nodes/{folder}", {"title": "Umbenannt"}, format="json").status_code == 200  # renaming is not taking it away
    # Unsharing takes everything away again; admins may share too; every change is in the audit log.
    assert put(lac, []).json()["shared"] == [] and mbc.get(f"/api/nodes/{folder}").status_code == 404 and mbc.get("/api/shares/incoming").json() == []
    assert put(admin, [{"team": b["id"], "edit": False}]).status_code == 200 and mbc.get(f"/api/nodes/{page}").status_code == 200
    assert AuditLog.objects.filter(action="permissions", details__has_key="freigabe").count() == 6


def test_trash_restore_purge_and_audit(admin, db):
    from datetime import timedelta
    from django.core.management import call_command
    from django.utils import timezone
    lead, lc = _member("lea")
    writer, wc = _member("willi")
    team = _team(admin, "Netz", lead, [(writer, True)])
    page = create(lc, "page", "Alt", team["area"])
    assert wc.delete(f"/api/nodes/{page}").status_code == 204
    items = wc.get("/api/trash").json()["items"]
    assert [i["title"] for i in items] == ["Alt"] and items[0]["can_purge"] is False
    assert wc.delete(f"/api/trash/{page}").status_code == 403
    assert wc.post(f"/api/trash/{page}/restore").status_code == 200
    assert wc.get(f"/api/nodes/{page}").status_code == 200
    lc.delete(f"/api/nodes/{page}")
    assert lc.patch(f"/api/teams/{team['id']}", {"trash_days": 3}, format="json").status_code == 200
    Node.objects.filter(pk=page).update(deleted_at=timezone.now() - timedelta(days=2))
    call_command("purge_trash")
    assert Node.objects.filter(pk=page).exists()
    Node.objects.filter(pk=page).update(deleted_at=timezone.now() - timedelta(days=4))
    call_command("purge_trash")
    assert not Node.objects.filter(pk=page).exists()
    # Leader sees the log of the own team only, admin can filter by team.
    mine = lc.get("/api/audit").json()
    assert mine["items"] and all(i["team"] == "Netz" for i in mine["items"])
    assert wc.get("/api/audit").status_code == 403
    assert admin.get(f"/api/audit?team={team['id']}&action=delete").json()["total"] >= 1


def test_dashboard_user_team_global(admin, db):
    from .models import Shortcut, ShortcutCategory
    lead, lc = _member("lea")
    mem, mc = _member("mia")
    team = _team(admin, "Netz", lead, [(mem, False)])
    cat = lc.post("/api/dashboard/categories", {"name": "Dienste", "team": team["id"]}, format="json").json()["id"]
    sc = lc.post("/api/dashboard/shortcuts", {"category": cat, "name": "Switch", "url": "http://198.51.100.6"}, format="json").json()["id"]
    cats = {c["name"]: c for c in mc.get("/api/dashboard").json()["categories"]}
    assert cats["Dienste"]["kind"] == "team" and not cats["Dienste"]["editable"]
    assert mc.delete(f"/api/dashboard/shortcuts/{sc}").status_code == 404  # members cannot delete team shortcuts
    assert mc.post("/api/dashboard/categories", {"name": "X", "team": team["id"]}, format="json").status_code == 404
    assert mc.post("/api/dashboard/categories", {"name": "G", "global": True}, format="json").status_code == 403
    own = mc.post("/api/dashboard/categories", {"name": "Privat"}, format="json").json()["id"]
    a = mc.post("/api/dashboard/shortcuts", {"category": own, "name": "A", "url": "https://a.example"}, format="json").json()["id"]
    b = mc.post("/api/dashboard/shortcuts", {"category": own, "name": "B", "url": "https://b.example"}, format="json").json()["id"]
    assert mc.put("/api/dashboard/order", {"shortcuts": {str(own): [b, a]}}, format="json").status_code == 200
    mine = next(c for c in mc.get("/api/dashboard").json()["categories"] if c["name"] == "Privat")
    assert [x["name"] for x in mine["shortcuts"]] == ["B", "A"]
    assert lc.get("/api/dashboard").json()["categories"] and "Privat" not in [c["name"] for c in lc.get("/api/dashboard").json()["categories"]]
    assert mc.post("/api/dashboard/shortcuts", {"category": own, "name": "bad", "url": "javascript:alert(1)"}, format="json").status_code == 400
    assert admin.post("/api/dashboard/categories", {"name": "G", "global": True}, format="json").status_code == 201
    for given, stored in [("192.0.2.1", "http://192.0.2.1"), ("fritz.box:8080", "http://fritz.box:8080"), ("tcp://192.0.2.1:22", "tcp://192.0.2.1:22")]:
        r = mc.post("/api/dashboard/shortcuts", {"category": own, "name": "S", "url": given}, format="json")
        assert r.status_code == 201 and Shortcut.objects.get(pk=r.json()["id"]).url == stored, given


def test_views_stats_and_faq_editors(admin, db):
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    page = create(admin, "page", "Drucker", faq)
    anon = APIClient()
    assert anon.post(f"/api/nodes/{page}/view").status_code == 204
    assert anon.post(f"/api/nodes/{page}/view").status_code == 204  # same viewer within a minute: once
    assert admin.post(f"/api/nodes/{page}/view").status_code == 204
    from .models import PageCounter
    assert PageCounter.objects.get(node_id=page).total == 2
    land = anon.get("/api/faq").json()
    assert land["top"][0]["title"] == "Drucker" and land["top"][0]["views"] == 2
    st = admin.get("/api/stats").json()
    assert st["counts"]["faqs"] >= 1 and st["top7"][0]["title"] == "Drucker" and st["recent"][0]["user"] in ("chef", "anonym")
    assert anon.get("/api/stats").status_code == 403
    assert all(anon.get(u).status_code in (401, 403, 404) for u in ("/api/teams", "/api/trash", "/api/audit", "/api/admin/folders", "/api/admin/users", "/api/dashboard"))
    assert [h["title"] for h in anon.get("/api/search?q=Drucker&faq=1").json()] == ["Drucker"]
    # FAQ editors: without any configured, IT-Team keeps writing; once configured only the named people may.
    lead, lc = _member("lea")
    from .models import NodePermission
    NodePermission.objects.update_or_create(node_id=faq, group=Group.objects.get(name="IT-Team"), defaults=dict(can_read=True, can_write=True, can_publish=True))  # area rows were removed with migration 0015
    it, itc = _member("ina", "IT-Team")
    assert itc.patch(f"/api/nodes/{page}", {"title": "Drucker 2"}, format="json").status_code == 200
    team = _team(admin, "Redaktion", lead, [(it, True)])
    r = admin.put("/api/admin/faq-editors", {"users": [lead.id], "teams": []}, format="json")
    assert r.status_code == 200 and r.json()["restricted"] is True
    assert itc.patch(f"/api/nodes/{page}", {"title": "Drucker 3"}, format="json").status_code == 403  # not named
    assert itc.get(f"/api/nodes/{page}").status_code == 200  # reading stays open
    NodeP = __import__("core.models", fromlist=["NodePermission"]).NodePermission
    NodeP.objects.update_or_create(node_id=faq, group=Group.objects.get(name="Team Redaktion · Schreiben"), defaults=dict(can_read=True, can_write=True, can_publish=True))
    assert lc.patch(f"/api/nodes/{page}", {"title": "Drucker 4"}, format="json").status_code == 200  # named person
    admin.put("/api/admin/faq-editors", {"users": [], "teams": [team["id"]]}, format="json")
    assert itc.patch(f"/api/nodes/{page}", {"title": "Drucker 5"}, format="json").status_code == 200  # whole team named
    assert admin.put("/api/admin/faq-editors", {"users": [it.id + 999], "teams": []}, format="json").status_code == 400
    # Ticket link: only http(s); the public landing data carries it only when a URL is set
    assert anon.get("/api/faq").json()["ticket"] is None
    assert admin.put("/api/admin/faq-editors", {"users": [], "teams": [team["id"]], "ticket_url": "javascript:alert(1)"}, format="json").status_code == 400
    r = admin.put("/api/admin/faq-editors", {"users": [], "teams": [team["id"]], "ticket_url": "https://tickets.example/new?subject={q}", "ticket_label": "Ticket öffnen"}, format="json")
    assert r.status_code == 200 and anon.get("/api/faq").json()["ticket"] == {"url": "https://tickets.example/new?subject={q}", "label": "Ticket öffnen"}
    assert itc.get("/api/admin/faq-editors").status_code == 403


def test_migration_0015_drops_only_empty_legacy_groups(db):
    import importlib
    from django.apps import apps
    from .models import NodePermission
    mig = importlib.import_module("core.migrations.0015_drop_legacy_groups")
    leser = Group.objects.get(name="Leser")
    User.objects.create_user("lena", password="x-test-pass-1").groups.add(leser)
    mig.drop_empty(apps, None)
    assert not Group.objects.filter(name="IT-Team").exists()
    assert not NodePermission.objects.filter(group__name="IT-Team").exists()
    assert Group.objects.filter(name="Leser").exists() and NodePermission.objects.filter(group=leser).exists()
    assert Group.objects.filter(name="Admin").exists()


def test_user_admin_flag_keeps_other_groups(admin, db):
    u = User.objects.create_user("gina", password="x-test-pass-1")
    g_admin, g_leser = Group.objects.get(name="Admin"), Group.objects.get(name="Leser")
    u.groups.add(g_leser)
    r = admin.patch(f"/api/admin/users/{u.id}", {"groups": [g_leser.id, g_admin.id]}, format="json")
    assert r.status_code == 200 and sorted(r.json()["groups"]) == ["Admin", "Leser"]


def test_recent_pages_per_user(admin, db):
    from datetime import timedelta
    from django.utils import timezone
    from .models import PageView
    a = create(admin, "area", "Doku")
    p1, p2, p3 = (create(admin, "page", t, a) for t in ("Eins", "Zwei", "Drei"))
    for pid in (p1, p2, p3):
        assert admin.post(f"/api/nodes/{pid}/view").status_code == 204
    PageView.objects.filter(node_id=p1).update(at=timezone.now() - timedelta(hours=1))
    got = admin.get("/api/recent").json()
    assert [x["title"] for x in got][-1] == "Eins" and {x["title"] for x in got} == {"Eins", "Zwei", "Drei"} and got[0]["area"] == "Doku"
    other, oc = _member("rolf")
    assert oc.get("/api/recent").json() == []  # per user, not global
    assert APIClient().get("/api/recent").status_code in (401, 403, 404)
    admin.delete(f"/api/nodes/{p2}")
    assert "Zwei" not in [x["title"] for x in admin.get("/api/recent").json()]


def test_single_team_area_is_not_shown_as_open_to_all(admin, db):
    Group.objects.filter(name__in=["IT-Team", "Leser"]).delete()  # state after migration 0015
    lead, _ = _member("lea")
    team = _team(admin, "Netz", lead, [])
    row = next(n for n in admin.get("/api/tree").json() if n["id"] == team["area"])
    assert row["vis"]["badge"] == "Nur Netz" and row["vis"]["kind"] == "team"


# --- v0.7: folder import/export and Collabora (WOPI) -------------------------------------------------------------

def _file_up(client, parent, path, data=b"hello", name="x.bin"):
    from django.core.files.uploadedfile import SimpleUploadedFile
    return client.post("/api/import", {"parent": parent, "path": path, "file": SimpleUploadedFile(name, data)}, format="multipart")


def test_import_creates_folders_and_files(admin, db):
    area = create(admin, "area", "Doku")
    r = _file_up(admin, area, "Netz/Switch/plan.docx", b"v1")
    assert r.status_code == 201 and r.json()["created"] is True
    again = _file_up(admin, area, "Netz/Switch/plan.docx", b"v2")
    assert again.status_code == 200 and again.json()["id"] == r.json()["id"]  # same path: new version, no duplicate
    node = Node.objects.get(pk=r.json()["id"])
    assert node.file_versions.count() == 2 and "Doku" in [a.title for a in node.ancestors()]
    assert Node.objects.filter(kind="folder", title="Netz").count() == 1


@pytest.mark.parametrize("bad", ["../evil.txt", "a/../../b.txt", "/etc/passwd", "a/..", "", "a\\..\\..\\x"])
def test_import_refuses_path_tricks(admin, db, bad):
    area = create(admin, "area", "Doku")
    assert _file_up(admin, area, bad).status_code == 400
    assert not Node.objects.filter(kind="file").exists()


def test_import_cleans_names_and_needs_write(admin, db):
    area = create(admin, "area", "Doku")
    r = _file_up(admin, area, 'a:b/c*d?.txt')
    assert r.status_code == 201
    assert sorted(Node.objects.filter(kind__in=["file", "folder"], parent__in=[area, *Node.objects.filter(parent=area)]).values_list("title", flat=True)) == ["a_b", "c_d_.txt"]
    other, oc = _member("rolf")
    assert _file_up(oc, area, "x.txt").status_code in (403, 404)
    assert _file_up(admin, area, "x/" * 20 + "y.txt").status_code == 400  # deeper than allowed


def test_export_originals_zip_and_right(admin, db):
    import io, zipfile
    area = create(admin, "area", "Doku")
    _file_up(admin, area, "Netz/plan.txt", b"AAA")
    r = admin.get(f"/api/nodes/{area}/export-originals")
    assert r.status_code == 200
    z = zipfile.ZipFile(io.BytesIO(b"".join(r.streaming_content)))
    assert z.namelist() == ["Doku/Netz/plan.txt"] and z.read("Doku/Netz/plan.txt") == b"AAA"
    from .models import UserSettings
    _grant(admin, area, "Leser", can_read=True)
    lisa, lc = _member("lisa", "Leser")
    assert lc.get(f"/api/nodes/{area}/export-originals").status_code == 200
    UserSettings.objects.update_or_create(user=lisa, defaults={"can_download": False})
    assert lc.get(f"/api/nodes/{area}/export-originals").status_code == 403


def _office_node(admin):
    area = create(admin, "area", "Office")
    node = _file_up(admin, area, "Brief.docx", b"DOCX").json()["id"]
    return Node.objects.get(pk=node)


def test_wopi_token_rights_and_save(admin, db):
    from .wopi import make_token
    from .models import FileVersion
    node = _office_node(admin)
    chef = User.objects.get(username="chef")
    c = APIClient()
    base = f"/wopi/files/{node.id}"
    assert c.get(base).status_code == 401 and c.get(base + "?access_token=junk").status_code == 401
    view, edit = make_token(chef, node, "view"), make_token(chef, node, "edit")
    info = c.get(f"{base}?access_token={view}").json()
    assert info["BaseFileName"] == "Brief.docx" and info["UserCanWrite"] is False and info["DisablePrint"] is False
    assert c.get(f"{base}/contents?access_token={view}").status_code == 200
    assert c.post(f"{base}/contents?access_token={view}", b"x", content_type="application/octet-stream").status_code == 401  # view token cannot write
    other = Node.objects.create(kind="file", title="y.docx", parent=node.parent, space="wiki")
    assert c.get(f"/wopi/files/{other.id}?access_token={edit}").status_code == 401  # token is bound to its file
    assert c.get(f"{base}?access_token={edit}").json()["UserCanWrite"] is True
    h = {"HTTP_X_WOPI_OVERRIDE": "LOCK", "HTTP_X_WOPI_LOCK": "L1"}
    assert c.post(f"{base}?access_token={edit}", **h).status_code == 200
    h2 = {"HTTP_X_WOPI_OVERRIDE": "LOCK", "HTTP_X_WOPI_LOCK": "L2"}
    r = c.post(f"{base}?access_token={edit}", **h2)
    assert r.status_code == 409 and r["X-WOPI-Lock"] == "L1"
    assert c.post(f"{base}/contents?access_token={edit}", b"NEW", content_type="application/octet-stream", HTTP_X_WOPI_LOCK="L2").status_code == 409
    ok = c.post(f"{base}/contents?access_token={edit}", b"NEW", content_type="application/octet-stream", HTTP_X_WOPI_LOCK="L1")
    assert ok.status_code == 200
    node.refresh_from_db()
    top = node.file_versions.first()
    assert top.source == FileVersion.COLLABORA and top.file.read() == b"NEW" and node.file_versions.count() == 2
    assert c.post(f"{base}?access_token={edit}", HTTP_X_WOPI_OVERRIDE="UNLOCK", HTTP_X_WOPI_LOCK="L1").status_code == 200
    assert c.post(f"{base}?access_token={edit}", HTTP_X_WOPI_OVERRIDE="PUT_RELATIVE").status_code == 501


def test_wopi_without_export_right_and_after_revoke(admin, db):
    from .wopi import make_token
    from .models import UserSettings
    node = _office_node(admin)
    _grant(admin, node.parent_id, "IT-Team", can_read=True, can_write=True)
    ina, _ = _member("ina", "IT-Team")
    UserSettings.objects.update_or_create(user=ina, defaults={"can_download": False})
    c = APIClient()
    info = c.get(f"/wopi/files/{node.id}?access_token={make_token(ina, node, 'edit')}").json()
    assert info["DisablePrint"] and info["DisableExport"] and info["HideSaveOption"] and info["UserCanWrite"]
    lea, lc = _member("lea")  # no rights on this area
    assert c.get(f"/wopi/files/{node.id}?access_token={make_token(lea, node, 'view')}").status_code == 401
    assert admin.get(f"/api/files/{node.id}/collabora").status_code == 404  # not configured in tests
# --- v0.7: functions per team, tasks ----------------------------------------------------------------------------

ALL = ["export", "faq", "tasks", "wiki"]


def _features(admin, team, **flags):
    r = admin.patch(f"/api/teams/{team['id']}", {"features": flags}, format="json")
    assert r.status_code == 200, r.content
    return r.json()


def _feats(c):
    return c.get("/api/auth/me").json()["features"]


def test_new_team_has_tasks_off_until_an_admin_releases_it(admin, db):
    lead, lc = _member("lea")
    mem, mc = _member("max")
    team = _team(admin, "Netz", lead, [(mem, False)], released=False)
    assert team["features"] == {**dict.fromkeys(ALL, True), "tasks": False}
    assert _feats(lc) == ["export", "faq", "wiki"] and _feats(mc) == ["export", "faq", "wiki"]
    assert admin.patch(f"/api/teams/{team['id']}", {"features": {"nope": True}}, format="json").status_code == 400
    assert _features(admin, team, tasks=True)["features"]["tasks"] is True
    assert _feats(mc) == ["export", "faq", "tasks", "wiki"]


def test_only_admins_switch_functions_not_leaders_or_members(admin, db):
    lead, lc = _member("lea")
    mem, mc = _member("max")
    team = _team(admin, "Netz", lead, [(mem, False)], released=False)
    url = f"/api/teams/{team['id']}"
    for c in (lc, mc):
        for flags in ({"tasks": True}, {"export": False}, {"wiki": False}):
            assert c.patch(url, {"features": flags}, format="json").status_code in (403, 404)
    assert _feats(mc) == ["export", "faq", "wiki"]
    _features(admin, team, tasks=True)
    assert _feats(mc) == ALL
    assert lc.patch(url, {"features": {"tasks": False}}, format="json").status_code == 403
    assert "tasks" in _feats(mc)
    _features(admin, team, tasks=False)
    assert "tasks" not in _feats(mc)


def test_without_release_tasks_are_closed_in_the_api(admin, db):
    """The check sits in the backend: every task route answers 403, admins excepted."""
    lead, lc = _member("lea")
    team = _team(admin, "Netz", lead, released=False)
    sec = admin.post("/api/tasks/sections", {"title": "x"}, format="json").json()["id"]
    task = admin.post("/api/tasks", {"title": "t"}, format="json").json()["id"]
    calls = [("get", "/api/tasks"), ("post", "/api/tasks"), ("get", "/api/tasks/people"), ("get", "/api/tasks/sections"),
             ("post", "/api/tasks/sections"), ("patch", f"/api/tasks/sections/{sec}"), ("delete", f"/api/tasks/sections/{sec}"),
             ("post", f"/api/tasks/sections/{sec}/move"), ("post", f"/api/tasks/{task}/move"), ("get", f"/api/tasks/{task}/history"),
             ("patch", f"/api/tasks/{task}"), ("delete", f"/api/tasks/{task}"), ("get", "/api/integrations/todoist"),
             ]
    for method, url in calls:
        r = getattr(lc, method)(url, {"title": "x"}, format="json")
        assert r.status_code in (403, 404), (method, url, r.status_code)
    assert admin.get("/api/tasks").status_code == 200
    _features(admin, team, tasks=True)
    assert lc.get("/api/tasks").status_code == 200


def test_user_has_union_of_team_features_admin_and_teamless_have_all(admin, db):
    a, ac = _member("ann")
    b, bc = _member("bob")
    _, nc = _member("nina")
    t1 = _team(admin, "Eins", a)
    t2 = _team(admin, "Zwei", a, [(b, False)])
    _features(admin, t1, tasks=False, export=False)
    _features(admin, t2, tasks=False, wiki=False)
    assert _feats(ac) == ["export", "faq", "wiki"]  # Eins offers wiki, Zwei offers export
    assert _feats(bc) == ["export", "faq"]
    assert _feats(nc) == ["export", "faq"] and _feats(admin) == ALL  # no team, no rights: only the FAQ


def test_disabled_functions_close_the_matching_parts(admin, db):
    lead, lc = _member("lea")
    team = _team(admin, "Netz", lead)
    page = create(lc, "page", "Intern", team["area"])
    assert lc.get(f"/api/nodes/{page}").status_code == 200
    _features(admin, team, wiki=False, faq=False, export=False)
    assert lc.get(f"/api/nodes/{page}").status_code == 404
    assert lc.get("/api/tree").json() == []  # no team area, no public FAQ
    assert lc.get(f"/api/nodes/{page}/export?type=pdf").status_code == 404
    assert admin.get(f"/api/nodes/{page}").status_code == 200
    _features(admin, team, wiki=True)
    assert lc.get(f"/api/nodes/{page}").status_code == 200
    assert lc.get(f"/api/nodes/{page}/export?type=md").status_code == 403  # export still off: no download right


def team_group(team, attr):
    from .models import Team
    return getattr(Team.objects.get(pk=team["id"]), f"{attr}_id")


def test_tasks_own_colleagues_private_and_rights(admin, db):
    a, ac = _member("ann")
    b, bc = _member("bob")
    s, sc = _member("sam")  # in no shared team
    _team(admin, "Eins", a, [(b, False)])
    _team(admin, "Zwei", s, [])
    r = ac.post("/api/tasks", {"title": "Backup prüfen", "due": "2020-01-01"}, format="json")
    assert r.status_code == 201 and r.json()["mine"] and r.json()["overdue"] and r.json()["editable"]
    mine = r.json()["id"]
    private = ac.post("/api/tasks", {"title": "Geheim", "private": True}, format="json").json()["id"]
    for_bob = ac.post("/api/tasks", {"title": "Drucker", "user": b.id}, format="json").json()
    assert for_bob["owner"]["id"] == b.id and for_bob["created_by"] == "ann"
    assert ac.post("/api/tasks", {"title": "x", "user": s.id}, format="json").status_code == 400  # not a colleague
    assert [p["name"] for p in ac.get("/api/tasks/people").json()] == ["bob"] and sc.get("/api/tasks/people").json() == []
    assert ac.post("/api/tasks", {"title": " "}, format="json").status_code == 400
    assert ac.post("/api/tasks", {"title": "x", "due": "morgen"}, format="json").status_code == 400
    ids = lambda c, q="": [t["title"] for t in c.get("/api/tasks" + q).json()]
    assert ids(bc) == ["Drucker"]  # own only by default
    assert ids(bc, "?colleagues=1") == ["Backup prüfen", "Drucker"] and "Geheim" not in ids(bc, "?colleagues=1")
    assert ids(sc, "?colleagues=1") == []
    assert ids(ac, "?colleagues=1") == ["Backup prüfen", "Drucker", "Geheim"]  # soonest due first, then newest
    # Only owner, creator and admins change a task; others cannot even see private ones.
    assert bc.patch(f"/api/tasks/{mine}", {"done": True}, format="json").status_code == 403
    assert bc.patch(f"/api/tasks/{private}", {"done": True}, format="json").status_code == 404
    assert sc.patch(f"/api/tasks/{mine}", {"done": True}, format="json").status_code == 404
    assert bc.patch(f"/api/tasks/{for_bob['id']}", {"done": True}, format="json").json()["done"] is True  # owner
    assert ac.patch(f"/api/tasks/{for_bob['id']}", {"title": "Drucker tauschen"}, format="json").status_code == 200  # creator
    assert ids(bc) == ["Drucker tauschen"]  # done tasks stay for 14 days
    assert admin.patch(f"/api/tasks/{mine}", {"done": False, "notes": "n"}, format="json").status_code == 200
    assert bc.delete(f"/api/tasks/{mine}").status_code == 403
    assert ac.delete(f"/api/tasks/{mine}").status_code == 204
    assert APIClient().get("/api/tasks").status_code == 403


def test_task_sections_move_and_order(admin, db):
    from .models import Task, TaskSection
    a, ac = _member("ann")
    b, bc = _member("bob")
    _team(admin, "Eins", a, [(b, False)])
    new = lambda c, title, **kw: c.post("/api/tasks", {"title": title, **kw}, format="json").json()["id"]
    t1, t2, t3 = new(ac, "Eins"), new(ac, "Zwei"), new(ac, "Drei")
    s1 = ac.post("/api/tasks/sections", {"title": "Woche"}, format="json").json()["id"]
    s2 = ac.post("/api/tasks/sections", {"title": "Später"}, format="json").json()["id"]
    assert ac.post("/api/tasks/sections", {"title": " "}, format="json").status_code == 400
    assert [s["title"] for s in ac.get("/api/tasks/sections").json()] == ["Woche", "Später"] and bc.get("/api/tasks/sections").json() == []
    # Sections are private to their user: others get 404 for rename, delete, move and as a target.
    assert bc.patch(f"/api/tasks/sections/{s1}", {"title": "x"}, format="json").status_code == 404
    assert bc.delete(f"/api/tasks/sections/{s1}").status_code == 404
    bt = new(bc, "Bobs")
    assert bc.post(f"/api/tasks/{bt}/move", {"section": s1}, format="json").status_code == 400
    assert ac.post(f"/api/tasks/{bt}/move", {"section": s1}, format="json").status_code == 404  # not Ann's task
    # Move between sections and inside one; the order is stored.
    order = lambda sec: [t["title"] for t in ac.get("/api/tasks").json() if t["section"] == sec]
    assert ac.post(f"/api/tasks/{t3}/move", {"section": s1, "before": None}, format="json").status_code == 200
    assert ac.post(f"/api/tasks/{t1}/move", {"section": s1, "before": t3}, format="json").status_code == 200
    assert ac.post(f"/api/tasks/{t2}/move", {"section": s1, "before": t3}, format="json").status_code == 200
    assert order(s1) == ["Eins", "Zwei", "Drei"] and order(None) == []
    assert ac.post(f"/api/tasks/{t3}/move", {"section": s1, "before": t1}, format="json").status_code == 200
    assert order(s1) == ["Drei", "Eins", "Zwei"]
    assert ac.post(f"/api/tasks/{t1}/move", {"section": s1, "before": 999999}, format="json").status_code == 400
    # A move is no edit: Todoist's "later change wins" compares updated_at.
    before = Task.objects.get(pk=t1).updated_at
    ac.post(f"/api/tasks/{t1}/move", {"section": s2}, format="json")
    assert Task.objects.get(pk=t1).updated_at == before and order(s2) == ["Eins"]
    # Sections reorder; deleting one keeps its tasks.
    assert [s["title"] for s in ac.post(f"/api/tasks/sections/{s2}/move", {"before": s1}, format="json").json()] == ["Später", "Woche"]
    assert ac.patch(f"/api/tasks/sections/{s2}", {"title": "Irgendwann"}, format="json").json()["title"] == "Irgendwann"
    assert ac.delete(f"/api/tasks/sections/{s1}").status_code == 204
    assert order(None) == ["Drei", "Zwei"] or sorted(order(None)) == ["Drei", "Zwei"]
    assert TaskSection.objects.filter(user=a).count() == 1
    assert APIClient().get("/api/tasks/sections").status_code == 403


def test_tasks_off_for_team_and_old_done_tasks_hidden(admin, db):
    from datetime import timedelta
    from django.utils import timezone
    from .models import Task
    a, ac = _member("ann")
    team = _team(admin, "Eins", a)
    old = ac.post("/api/tasks", {"title": "Alt"}, format="json").json()["id"]
    Task.objects.filter(pk=old).update(done_at=timezone.now() - timedelta(days=30))
    assert ac.get("/api/tasks").json() == [] and len(ac.get("/api/tasks?done=1").json()) == 1
    _features(admin, team, tasks=False)
    assert ac.get("/api/tasks").status_code == 403 and ac.post("/api/tasks", {"title": "x"}, format="json").status_code == 403


# --- v0.7: navigation per team, public help portal --------------------------------------------------------------

def _publish_text(c, page, html):
    r = c.put(f"/api/pages/{page}/content", {"html": html, "base_version": 1}, format="json")
    assert r.status_code == 200, r.content


def test_public_portal_serves_only_published_pages_of_public_areas(admin, db):
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    folder = create(admin, "folder", "Drucker", faq)
    ok = create(admin, "page", "Drucker einrichten", folder)
    _publish_text(admin, ok, "<p>Druckertreiber Anleitung</p>")
    draft = create(admin, "page", "Druckertreiber Entwurf", faq)
    admin.patch(f"/api/nodes/{draft}", {"status": "draft"}, format="json")
    gone = create(admin, "page", "Druckertreiber alt", faq)
    admin.delete(f"/api/nodes/{gone}")
    private_area = create(admin, "area", "Intern")
    private = create(admin, "page", "Druckertreiber intern", private_area)
    lead, _ = _member("lea")
    team = _team(admin, "Netz", lead)
    team_page = create(admin, "page", "Druckertreiber Team", team["area"])
    anon = APIClient()
    r = anon.get(f"/api/public/pages/{ok}")
    assert r.status_code == 200 and r.json()["title"] == "Drucker einrichten" and "Anleitung" in r.json()["content_html"]
    assert [b["title"] for b in r.json()["breadcrumb"]] == ["Drucker"]  # the area itself is not part of the portal
    for hidden in (draft, gone, private, team_page, folder, faq, "00000000-0000-0000-0000-000000000000"):
        assert anon.get(f"/api/public/pages/{hidden}").status_code == 404, hidden
        assert admin.get(f"/api/public/pages/{hidden}").status_code == 404, hidden  # even a logged-in admin sees the portal view
    assert [h["title"] for h in anon.get("/api/public/search", {"q": "druckertreiber"}).json()] == ["Drucker einrichten"]
    landing = anon.get("/api/public/faq").json()
    assert {p["title"] for p in landing["recent"]} == {"Drucker einrichten", "Willkommen"} and landing["categories"][0]["title"] == "Drucker"
    assert not any(t in str(landing) for t in ("intern", "Team", "Entwurf"))
    for method in ("post", "put", "patch", "delete"):
        assert getattr(anon, method)(f"/api/public/pages/{ok}").status_code == 405
    assert anon.get(f"/api/public/pages/{ok}").status_code == 200 and anon.get(f"/api/public/pages/{ok}").json()["id"] == ok


def test_public_portal_counts_views_and_nothing_else_is_reachable(admin, db):
    from .models import PageCounter
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    page = create(admin, "page", "Hilfe", faq)
    anon = APIClient()
    anon.get(f"/api/public/pages/{page}")
    assert PageCounter.objects.get(node_id=page).total == 1
    assert anon.get("/api/public/faq").json()["top"][0]["title"] == "Hilfe"
    # The portal's API gives no way to enumerate anything else.
    assert anon.get("/api/public/tree").status_code == 404 and anon.get("/api/public/nodes").status_code == 404
    assert anon.get("/api/public/search", {"q": ""}).json() == []


def test_nav_data_teams_other_areas_and_tree_scopes(admin, db):
    a, ac = _member("ann")
    _, nc = _member("nina")
    team = _team(admin, "Netz", a)
    _team(admin, "Büro", _member("bob")[0])
    create(admin, "area", "Handbücher")
    nav = ac.get("/api/auth/me").json()["nav"]; nav.pop("private")
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    assert nav == {"teams": [{"id": team["id"], "name": "Netz", "area": team["area"], "write": True}], "other": False, "public_areas": [faq]}
    assert {k: v for k, v in nc.get("/api/auth/me").json()["nav"].items() if k != "private"} == {"teams": [], "other": False, "public_areas": [faq]}
    adm = admin.get("/api/auth/me").json()["nav"]
    assert [t["name"] for t in adm["teams"]] == ["Büro", "Netz"] and adm["other"] is True
    titles = lambda c, s: [n["title"] for n in c.get(f"/api/tree?scope={s}").json()]
    assert titles(admin, "public") == ["FAQ für Anwender"]
    assert titles(admin, "other") == ["Handbücher"]  # neither public nor a team area
    assert titles(ac, "public") == ["FAQ für Anwender"] and titles(ac, "other") == []
def test_migration_graph_is_linear():
    """Two branches adding migrations at the same time must be merged into one chain (a split broke a deploy once)."""
    from django.db.migrations.loader import MigrationLoader
    leaves = MigrationLoader(None, ignore_no_migrations=True).graph.leaf_nodes("core")
    assert len(leaves) == 1, leaves


def test_collabora_config_url_is_german(admin, db, settings, monkeypatch):
    from . import wopi
    settings.COLLABORA_UPSTREAM = "collabora.test:9980"
    monkeypatch.setattr(wopi, "_actions", lambda: {("edit", "docx"): "/collabora/browser/x/cool.html", ("view", "docx"): "/collabora/browser/x/cool.html"})
    node = _office_node(admin)
    r = admin.get(f"/api/files/{node.id}/collabora?mode=edit", HTTP_HOST="localhost")
    assert r.status_code == 200 and "lang=de" in r.json()["url"] and "WOPISrc=" in r.json()["url"] and r.json()["token"]


def _plain(name):
    """A user without any team and without global rights."""
    u = User.objects.create_user(name, password="x-test-pass-1")
    c = APIClient()
    c.force_login(u)
    return u, c


def test_user_without_team_or_rights_only_has_the_faq(admin, db):
    _, pc = _plain("paula")
    lead, _ = _member("lea")
    team = _team(admin, "Netz", lead)
    page = create(admin, "page", "Intern", team["area"])
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    fpage = create(admin, "page", "Frage", faq)
    mapf = create(admin, "map", "Karte", team["area"])  # a map is wiki content and follows the Wiki function
    assert pc.get("/api/auth/me").json()["features"] == ["export", "faq"]
    assert pc.get(f"/api/nodes/{fpage}").status_code == 200 and pc.get("/api/faq").status_code == 200  # the FAQ stays readable
    assert pc.get(f"/api/nodes/{page}").status_code == 404 and pc.get(f"/api/nodes/{mapf}").status_code == 404
    assert pc.get("/api/tasks").status_code == 403 and pc.post("/api/tasks", {"title": "x"}, format="json").status_code == 403
    assert pc.post("/api/nodes", {"kind": "area", "title": "x"}, format="json").status_code in (403, 404)
    assert pc.get("/api/search", {"q": "Intern"}).json() == []
    assert admin.get(f"/api/nodes/{page}").status_code == 200  # admins keep everything


def test_user_with_old_global_rights_keeps_all_functions(db):
    c = _member("ina", "IT-Team")[1]  # no team, but rights from the legacy global group
    assert c.get("/api/auth/me").json()["features"] == ["export", "faq", "wiki"]  # Aufgaben needs a team's release
    assert c.post("/api/nodes", {"kind": "area", "title": "Alt"}, format="json").status_code == 201


def test_functions_are_enforced_by_the_api_not_only_by_the_navigation(admin, db):
    lead, lc = _member("lea", "IT-Team")  # global write right: only the team's functions can stop this user
    team = _team(admin, "Netz", lead)
    wiki = create(lc, "page", "Seite", team["area"])
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    fpage = create(admin, "page", "Frage", faq)
    # Export off: the page is readable, exporting it is refused (403).
    _features(admin, team, export=False)
    assert lc.get(f"/api/nodes/{wiki}").status_code == 200
    assert lc.get(f"/api/nodes/{wiki}/export?type=md").status_code == 403
    _features(admin, team, export=True)
    assert lc.get(f"/api/nodes/{wiki}/export?type=md").status_code == 200
    # FAQ off: reading and editing the public FAQ stops, and the landing data is empty.
    _features(admin, team, faq=False)
    assert lc.get(f"/api/nodes/{fpage}").status_code == 404
    assert lc.put(f"/api/pages/{fpage}/content", {"html": "x", "base_version": 1}, format="json").status_code == 404
    assert lc.get("/api/faq").json()["categories"] == [] and lc.get("/api/faq").json()["top"] == []
    assert lc.get(f"/api/nodes/{wiki}").status_code == 200  # the other functions are unaffected
    # Wiki off: nothing of the wiki, and no new wiki area although the global right would allow it.
    _features(admin, team, faq=True, wiki=False)
    assert lc.get(f"/api/nodes/{wiki}").status_code == 404
    assert lc.post("/api/nodes", {"kind": "area", "title": "Neu"}, format="json").status_code == 403
    assert lc.put(f"/api/pages/{wiki}/content", {"html": "x", "base_version": 1}, format="json").status_code == 404
    assert lc.get("/api/auth/me").json()["can_create_area"] is False
    _features(admin, team, wiki=True)
    # Tasks off: 403 everywhere in the tasks API.
    _features(admin, team, tasks=False)
    assert lc.get("/api/tasks").status_code == 403 and lc.get("/api/tasks/people").status_code == 403
    # Admins keep everything whatever their teams say.
    assert admin.get(f"/api/nodes/{wiki}").status_code == 200 and admin.get("/api/tasks").status_code == 200


def test_ticket_link_is_an_admin_setting_validated_and_the_only_one_in_the_public_api(admin, db):
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    page = create(admin, "page", "Frage", faq)
    anon = APIClient()
    assert anon.get("/api/public/faq").json()["ticket"] is None and anon.get(f"/api/public/pages/{page}").json()["ticket"] is None
    _, user = _member("uli", "IT-Team")
    assert user.put("/api/admin/faq-editors", {"users": [], "teams": [], "ticket_url": "https://t.example/neu"}, format="json").status_code == 403
    assert anon.put("/api/admin/faq-editors", {"users": [], "teams": []}, format="json").status_code in (401, 403)
    for bad in ("javascript:alert(1)", "ftp://t.example/x", "http://", "https:///x", "//t.example/x", "https://t.example/a b", "t.example/neu", "data:text/html,x"):
        r = admin.put("/api/admin/faq-editors", {"users": [], "teams": [], "ticket_url": bad}, format="json")
        assert r.status_code == 400, bad
    url = "https://tickets.example.org/neu?betreff={q}"
    r = admin.put("/api/admin/faq-editors", {"users": [], "teams": [], "ticket_url": url, "ticket_label": "Ticket schreiben"}, format="json")
    assert r.status_code == 200
    ticket = {"url": url, "label": "Ticket schreiben"}
    landing = anon.get("/api/public/faq").json()
    assert landing["ticket"] == ticket and set(landing) == {"ticket", "top", "recent", "categories"}  # no other setting leaves the server
    assert anon.get(f"/api/public/pages/{page}").json()["ticket"] == ticket
    # An empty address switches the field off again.
    admin.put("/api/admin/faq-editors", {"users": [], "teams": [], "ticket_url": ""}, format="json")
    assert anon.get("/api/public/faq").json()["ticket"] is None and anon.get(f"/api/public/pages/{page}").json()["ticket"] is None


def test_named_faq_editor_may_edit_without_other_rights(admin, db):
    """Naming a person or team in the FAQ editors is enough; no group or area rows needed (the old tests hid this)."""
    from .models import Team
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    page = create(admin, "page", "Anleitung", faq)
    lead, lc = _member("lea")
    mem, mc = _member("max")
    other, oc = _member("otto")
    team = _team(admin, "Redaktion", lead, [(mem, False)])
    assert lc.patch(f"/api/nodes/{page}", {"title": "A1"}, format="json").status_code == 403  # nobody named yet, no group rights
    admin.put("/api/admin/faq-editors", {"users": [], "teams": [team["id"]]}, format="json")
    assert lc.patch(f"/api/nodes/{page}", {"title": "A2"}, format="json").status_code == 200  # leader via the named team
    assert mc.patch(f"/api/nodes/{page}", {"title": "A3"}, format="json").status_code == 200  # plain member via the named team
    assert oc.patch(f"/api/nodes/{page}", {"title": "A4"}, format="json").status_code == 403  # not named
    t = Team.objects.get(pk=team["id"]); t.disabled_features = ["faq"]; t.save()
    assert lc.patch(f"/api/nodes/{page}", {"title": "A5"}, format="json").status_code in (403, 404)  # FAQ function explicitly off
    t.disabled_features = []; t.save()
    admin.put("/api/admin/faq-editors", {"users": [other.id], "teams": []}, format="json")
    assert oc.patch(f"/api/nodes/{page}", {"title": "A6"}, format="json").status_code == 200  # named person
    assert lc.patch(f"/api/nodes/{page}", {"title": "A7"}, format="json").status_code == 403


def test_public_titles_only_visible_pages_in_order(admin, db):
    faq = str(Node.objects.get(title="FAQ für Anwender").id)
    a, b_, c = (create(admin, "page", n, faq) for n in ("A", "B", "C"))
    for p in (a, b_, c):
        admin.patch(f"/api/nodes/{p}", {"status": "published"}, format="json")
    secret = create(admin, "area", "Intern")
    hidden = create(admin, "page", "Geheim", secret)
    anon = APIClient()
    ids = ",".join([c, "nonsense", hidden, a, "x" * 36, b_])
    got = anon.get(f"/api/public/titles?ids={ids}").json()
    assert [x["title"] for x in got] == ["C", "A", "B"]  # order kept, junk and non-public ids dropped
    admin.delete(f"/api/nodes/{a}")
    assert [x["title"] for x in anon.get(f"/api/public/titles?ids={a},{b_}").json()] == ["B"]
    assert anon.get("/api/public/titles").json() == []
# --- v0.7: Todoist integration (mocked API, no real calls) ------------------------------------------------------

class FakeTodoist:
    """In-memory Todoist: projects, tasks with revision numbers for incremental sync, switchable failures, a call log."""
    TOKEN = "tok-good-0123456789"

    def __init__(self):
        self.projects_ = [{"id": "p-inbox", "name": "Inbox"}, {"id": "p-other", "name": "Privat"}]
        self.items, self.rev, self.calls, self.fail, self.n = {}, 0, [], None, 0

    def client(self, token):
        outer = self

        class C:
            def __init__(self, tok):
                self.tok = tok

            def _enter(self, name, *a):
                outer.calls.append((name, *a))
                if outer.fail:
                    from . import todoist
                    raise todoist.TodoistError(outer.fail)
                if self.tok != outer.TOKEN:
                    from . import todoist
                    raise todoist.TodoistError("auth")

            def projects(self):
                self._enter("projects")
                return [dict(p) for p in outer.projects_]

            def add_project(self, name):
                self._enter("add_project", name)
                p = {"id": f"p-{len(outer.projects_)}", "name": name}
                outer.projects_.append(p)
                return dict(p)

            def sync(self, token):
                self._enter("sync", token)
                since = int(token) if token and token != "*" else 0
                items = [dict(i) for i in outer.items.values() if i["_rev"] > since]
                return {"sync_token": str(outer.rev), "full_sync": since == 0, "items": [x for x in items if not (since == 0 and x.get("checked"))]}

            def add_task(self, project_id, content, description, due):
                self._enter("add_task", content)
                outer.n += 1
                tid = f"t{outer.n}"
                outer.put(tid, project_id=project_id, content=content, description=description, due={"date": due} if due else None)
                return tid

            def update_task(self, task_id, **f):
                self._enter("update_task", task_id)
                i = outer.items[task_id]
                if "content" in f:
                    i["content"] = f["content"]
                if "description" in f:
                    i["description"] = f["description"]
                if "due" in f:
                    i["due"] = {"date": f["due"]} if f["due"] else None
                outer.touch(i)

            def close(self, task_id):
                self._enter("close", task_id)
                outer.items[task_id]["checked"] = True
                outer.touch(outer.items[task_id])

            def reopen(self, task_id):
                self._enter("reopen", task_id)
                outer.items[task_id]["checked"] = False
                outer.touch(outer.items[task_id])

        return C(token)

    def touch(self, item):
        from django.utils import timezone
        self.rev += 1
        item["_rev"] = self.rev
        item["updated_at"] = timezone.now().isoformat()

    def put(self, tid, **fields):
        item = {"id": tid, "checked": False, "is_deleted": False, "due": None, "description": "", **fields}
        self.items[tid] = item
        self.touch(item)
        return item

    def edit(self, tid, **fields):
        """A change made in Todoist itself (not by Findus)."""
        self.items[tid].update(fields)
        self.touch(self.items[tid])

    def project_items(self, name="Findus"):
        pid = next(p["id"] for p in self.projects_ if p["name"] == name)
        return [i for i in self.items.values() if i["project_id"] == pid and not i["is_deleted"]]


@pytest.fixture
def todo(monkeypatch, settings):
    from . import todoist
    fake = FakeTodoist()
    monkeypatch.setattr(todoist, "Client", lambda token: fake.client(token))
    settings.FINDUS_URL = "https://findus.example.org"
    return fake


def _connect(c, token=FakeTodoist.TOKEN, **extra):
    return c.post("/api/integrations/todoist", {"token": token, **extra}, format="json")


def _team_user(admin, name="tina"):
    u, c = _member(name)
    t = _team(admin, f"Team {name}", u)
    return u, c, t


def test_todoist_connect_encrypts_token_and_never_returns_it(admin, todo, db):
    from . import todoist
    from .models import TodoistLink
    u, c, _ = _team_user(admin)
    assert c.get("/api/integrations/todoist").json() == {"allowed": True, "connected": False}
    r = _connect(c, "tok-wrong-0123456789")
    assert r.status_code == 400 and "ungültig" in r.json()["detail"] and not TodoistLink.objects.exists()
    r = _connect(c)
    assert r.status_code == 201 and r.json()["connected"] and r.json()["project"]["name"] == "Findus"
    blob = TodoistLink.objects.get().token_enc
    assert todo.TOKEN not in blob and todoist.decrypt(blob) == todo.TOKEN
    for resp in (r, c.get("/api/integrations/todoist"), c.get("/api/auth/me")):
        assert todo.TOKEN not in resp.content.decode() and "token" not in {k.lower() for k in resp.json()}
    assert [p["name"] for p in todo.projects_].count("Findus") == 1
    assert _connect(c).status_code == 201 and [p["name"] for p in todo.projects_].count("Findus") == 1  # reconnecting reuses the project
    # A key change makes the stored token unreadable: a clear message instead of a crash.
    from cryptography.fernet import Fernet
    from django.test import override_settings
    with override_settings(INTEGRATION_KEY=Fernet.generate_key().decode()):
        assert c.post("/api/integrations/todoist/sync").json()["last_error"].startswith("Der gespeicherte Token ist nicht mehr lesbar")
    assert c.delete("/api/integrations/todoist").json() == {"allowed": True, "connected": False} and not TodoistLink.objects.exists()


def test_todoist_initial_push_own_and_assigned_not_private_not_others(admin, todo, db):
    u, c, _ = _team_user(admin)
    other, oc = _member("otto")
    _team(admin, "Team otto", other)
    own = c.post("/api/tasks", {"title": "Backup prüfen", "due": "2030-05-01", "notes": "Restore testen"}, format="json").json()
    c.post("/api/tasks", {"title": "Geheim", "private": True}, format="json")
    done = c.post("/api/tasks", {"title": "Erledigt"}, format="json").json()
    c.patch(f"/api/tasks/{done['id']}", {"done": True}, format="json")
    oc.post("/api/tasks", {"title": "Von Otto"}, format="json")
    # a colleague gives tina a task: assigned tasks are hers
    mate, mc = _member("mia")
    from .models import TeamMember, Team
    TeamMember.objects.create(team=Team.objects.get(name="Team tina"), user=mate)
    mc.post("/api/tasks", {"title": "Zugewiesen", "user": u.id}, format="json")
    _connect(c)
    titles = sorted(i["content"] for i in todo.project_items())
    assert titles == ["Backup prüfen", "Zugewiesen"]
    item = next(i for i in todo.project_items() if i["content"] == "Backup prüfen")
    assert item["due"] == {"date": "2030-05-01"} and item["description"] == f"Restore testen\n\n🔗 Findus: https://findus.example.org/aufgaben?t={own['id']}"
    assert c.get("/api/tasks").json()[0]["todoist"] is True
    assert c.get(f"/api/tasks/{own['id']}/history").json()[0]["text"] == "Mit Todoist verbunden."
    # private tasks only when the user ticks it
    assert c.patch("/api/integrations/todoist", {"include_private": True}, format="json").json()["include_private"] is True
    c.post("/api/integrations/todoist/sync")
    assert "Geheim" in [i["content"] for i in todo.project_items()]
    # a second run changes nothing
    before = len(todo.calls)
    c.post("/api/integrations/todoist/sync")
    assert not [x for x in todo.calls[before:] if x[0] in ("add_task", "update_task", "close", "reopen")]


def test_todoist_changes_travel_both_ways(admin, todo, db):
    from .models import Task
    u, c, _ = _team_user(admin)
    t = c.post("/api/tasks", {"title": "Drucker", "due": "2030-01-01"}, format="json").json()
    _connect(c)
    tid = todo.project_items()[0]["id"]
    sync = lambda: c.post("/api/integrations/todoist/sync")
    # Findus -> Todoist: title, date, done, reopen, clearing the date
    c.patch(f"/api/tasks/{t['id']}", {"title": "Drucker tauschen", "due": "2030-02-02"}, format="json"); sync()
    assert todo.items[tid]["content"] == "Drucker tauschen" and todo.items[tid]["due"] == {"date": "2030-02-02"}
    c.patch(f"/api/tasks/{t['id']}", {"done": True}, format="json"); sync()
    assert todo.items[tid]["checked"] is True
    c.patch(f"/api/tasks/{t['id']}", {"done": False, "due": None}, format="json"); sync()
    assert todo.items[tid]["checked"] is False and todo.items[tid]["due"] is None
    # Todoist -> Findus
    todo.edit(tid, content="Drucker neu", due={"date": "2031-03-03T10:00:00"}); sync()
    row = Task.objects.get(pk=t["id"])
    assert row.title == "Drucker neu" and str(row.due) == "2031-03-03"
    todo.edit(tid, checked=True); sync()
    assert Task.objects.get(pk=t["id"]).done_at is not None
    todo.edit(tid, checked=False); sync()
    assert Task.objects.get(pk=t["id"]).done_at is None
    assert any("Aus Todoist übernommen" in e["text"] for e in c.get(f"/api/tasks/{t['id']}/history").json())
    # a task created in the Todoist project becomes a Findus task; with the switch off it does not
    new = todo.put("tnew", project_id=next(p["id"] for p in todo.projects_ if p["name"] == "Findus"), content="Aus Todoist", description="Text\n\n🔗 Findus: https://x/y")
    sync()
    imported = Task.objects.get(title="Aus Todoist")
    assert imported.user_id == u.id and imported.notes == "Text"
    c.patch("/api/integrations/todoist", {"import_new": False}, format="json")
    todo.put("tnew2", project_id=new["project_id"], content="Nicht übernehmen"); sync()
    assert not Task.objects.filter(title="Nicht übernehmen").exists()


def test_todoist_conflict_last_change_wins_and_is_noted(admin, todo, db):
    from django.utils import timezone
    from .models import Task
    u, c, _ = _team_user(admin)
    t = c.post("/api/tasks", {"title": "Start"}, format="json").json()
    _connect(c)
    tid = todo.project_items()[0]["id"]
    # Todoist changes later than Findus: Todoist wins
    c.patch(f"/api/tasks/{t['id']}", {"title": "Findus zuerst"}, format="json")
    todo.edit(tid, content="Todoist später")
    c.post("/api/integrations/todoist/sync")
    assert Task.objects.get(pk=t["id"]).title == "Todoist später" and todo.items[tid]["content"] == "Todoist später"
    hist = [e["text"] for e in c.get(f"/api/tasks/{t['id']}/history").json()]
    assert any("Konflikt bei „Titel“" in h and "Todoist" in h for h in hist)
    # Findus changes later than Todoist: Findus wins
    todo.edit(tid, content="Todoist zuerst")
    Task.objects.filter(pk=t["id"]).update(title="Findus später", updated_at=timezone.now() + timezone.timedelta(minutes=5))
    c.post("/api/integrations/todoist/sync")
    assert todo.items[tid]["content"] == "Findus später" and Task.objects.get(pk=t["id"]).title == "Findus später"
    assert any("Konflikt" in e["text"] and "Findus" in e["text"] for e in c.get(f"/api/tasks/{t['id']}/history").json())
    # different fields never conflict: both changes arrive
    c.patch(f"/api/tasks/{t['id']}", {"due": "2032-02-02"}, format="json")
    todo.edit(tid, description="Neue Notiz")
    c.post("/api/integrations/todoist/sync")
    assert todo.items[tid]["due"] == {"date": "2032-02-02"} and Task.objects.get(pk=t["id"]).notes == "Neue Notiz"


def test_todoist_deletions_and_foreign_tasks_are_left_alone(admin, todo, db):
    from .models import Task
    u, c, _ = _team_user(admin)
    keep = c.post("/api/tasks", {"title": "Bleibt"}, format="json").json()
    gone = c.post("/api/tasks", {"title": "Lokal weg"}, format="json").json()
    foreign = todo.put("tf", project_id="p-other", content="Anderes Projekt")
    inbox = todo.put("ti", project_id="p-inbox", content="Eingang")
    _connect(c)
    calls_before = list(todo.calls)
    assert not Task.objects.filter(title__in=["Anderes Projekt", "Eingang"]).exists()  # nothing outside the project comes in
    mine = {i["content"]: i["id"] for i in todo.project_items()}
    # deleted in Todoist: the Findus task stays, unlinked, with a note
    todo.edit(mine["Bleibt"], is_deleted=True)
    c.post("/api/integrations/todoist/sync")
    assert Task.objects.filter(pk=keep["id"]).exists() and c.get("/api/tasks").json()[-1]["todoist"] in (True, False)
    assert any("In Todoist gelöscht" in e["text"] for e in c.get(f"/api/tasks/{keep['id']}/history").json())
    # deleted in Findus: stays in Todoist and is not imported again
    c.delete(f"/api/tasks/{gone['id']}")
    c.post("/api/integrations/todoist/sync"); c.post("/api/integrations/todoist/sync")
    assert todo.items[mine["Lokal weg"]]["is_deleted"] is False and not Task.objects.filter(title="Lokal weg").exists()
    # tasks of other projects were never written
    writes = [x for x in todo.calls if x[0] in ("add_task", "update_task", "close", "reopen") and x[1] in ("tf", "ti")]
    assert not writes and todo.items["tf"]["content"] == "Anderes Projekt" and not todo.items["ti"]["checked"]


def test_todoist_errors_are_shown_and_nothing_is_lost(admin, todo, db):
    from .models import Task, TodoistItem
    u, c, _ = _team_user(admin)
    t = c.post("/api/tasks", {"title": "Eins"}, format="json").json()
    _connect(c)
    n_items = TodoistItem.objects.count()
    todo.fail = "network"
    c.patch(f"/api/tasks/{t['id']}", {"title": "Eins geändert"}, format="json")
    r = c.post("/api/integrations/todoist/sync").json()
    assert "nicht erreichbar" in r["last_error"] and r["last_error_at"]
    assert Task.objects.get(pk=t["id"]).title == "Eins geändert" and TodoistItem.objects.count() == n_items
    todo.fail = "auth"
    assert "ungültig" in c.post("/api/integrations/todoist/sync").json()["last_error"]
    todo.fail = None
    r = c.post("/api/integrations/todoist/sync").json()
    assert r["last_error"] == "" and todo.project_items()[0]["content"] == "Eins geändert"  # the next run delivers it
    # a run that is still going on is not started twice
    from .models import TodoistLink
    from django.utils import timezone
    TodoistLink.objects.update(syncing=True, sync_started_at=timezone.now())
    from . import todoist
    assert todoist.sync_link(TodoistLink.objects.get()) == "busy"


def test_todoist_rights_team_function_global_switch_and_command(admin, todo, db):
    from django.core.management import call_command
    from io import StringIO
    u, c, team = _team_user(admin)
    plain, pc = _plain("paula")
    assert pc.get("/api/integrations/todoist").status_code == 403  # no team: no tasks function
    _connect(c)
    _features(admin, team, tasks=False)  # the team function governs it
    assert c.get("/api/integrations/todoist").status_code == 403 and _connect(c).status_code == 403
    out = StringIO(); call_command("todoist_sync", stdout=out)
    assert "übersprungen" in out.getvalue()
    _features(admin, team, tasks=True)
    out = StringIO(); call_command("todoist_sync", stdout=out)
    assert "tina: ok" in out.getvalue()
    # only admins flip the global switch; off means off for everybody
    assert c.put("/api/admin/integrations", {"todoist_allowed": False}, format="json").status_code == 403
    assert admin.put("/api/admin/integrations", {"todoist_allowed": False}, format="json").status_code == 200
    assert c.get("/api/integrations/todoist").status_code == 403 and c.get("/api/auth/me").json()["todoist"] is False
    out = StringIO(); call_command("todoist_sync", stdout=out)
    assert "ausgeschaltet" in out.getvalue()
    assert admin.get("/api/admin/integrations").json() == {"todoist_allowed": False, "todoist_links": 1}
    admin.put("/api/admin/integrations", {"todoist_allowed": True}, format="json")
    assert c.get("/api/integrations/todoist").json()["connected"] is True
    assert APIClient().get("/api/integrations/todoist").status_code == 403


def test_todoist_choosing_another_project_starts_over_without_touching_tasks(admin, todo, db):
    from .models import Task, TodoistItem
    u, c, _ = _team_user(admin)
    c.post("/api/tasks", {"title": "Eins"}, format="json")
    _connect(c)
    assert [p["name"] for p in c.get("/api/integrations/todoist/projects").json()] == ["Inbox", "Privat", "Findus"]
    r = c.patch("/api/integrations/todoist", {"project_id": "p-other"}, format="json").json()
    assert r["project"] == {"id": "p-other", "name": "Privat"} and not TodoistItem.objects.exists()
    assert c.patch("/api/integrations/todoist", {"project_id": "nope"}, format="json").status_code == 400
    c.post("/api/integrations/todoist/sync")
    assert [i["content"] for i in todo.project_items("Privat")] == ["Eins"] and Task.objects.filter(title="Eins").count() == 1


def test_health_reports_version(client, db):
    from django.conf import settings
    r = client.get("/api/health").json()
    assert r["ok"] and r["version"] == (settings.BASE_DIR / "VERSION").read_text().strip()  # follows the release, not a hard-coded minor


# --- v0.7 security: login brute-force lock, gate for the document servers --------------------------------------

def test_login_lock_after_failures_progressive_and_audited(db):
    from datetime import timedelta
    from django.contrib.auth import get_user_model
    from django.utils import timezone
    from .models import AuditLog, LoginThrottle
    get_user_model().objects.create_user("lock1", password="right-pw-1")
    get_user_model().objects.create_user("other1", password="right-pw-2")
    c = APIClient()
    login = lambda name, pw: c.post("/api/auth/login", {"username": name, "password": pw}, format="json")
    # Four failures are plain 400s; the fifth locks (still 400 itself), then even the right password gets 429.
    assert [login("lock1", "bad").status_code for _ in range(5)] == [400] * 5
    r = login("lock1", "right-pw-1")
    assert r.status_code == 429 and int(r["Retry-After"]) >= 1 and "Fehlversuche" in r.json()["detail"]
    assert login("LOCK1", "right-pw-1").status_code == 429  # case does not dodge the lock
    assert AuditLog.objects.filter(action="login_failed", username="lock1").count() == 5
    assert AuditLog.objects.filter(action="login_locked", username="lock1").count() == 1  # once per lock, not per blocked request
    # Another account is not affected; its success is not slowed down.
    assert login("other1", "right-pw-2").status_code == 200
    # The lock ends by itself; the next failure doubles it (progressive); a success then clears the counter.
    LoginThrottle.objects.filter(key="user:lock1").update(locked_until=timezone.now() - timedelta(seconds=1))
    assert login("lock1", "bad").status_code == 400
    t = LoginThrottle.objects.get(key="user:lock1")
    assert t.fails == 6 and 50 < (t.locked_until - timezone.now()).total_seconds() <= 60
    LoginThrottle.objects.filter(key="user:lock1").update(locked_until=timezone.now() - timedelta(seconds=1))
    assert login("lock1", "right-pw-1").status_code == 200
    assert not LoginThrottle.objects.filter(key="user:lock1").exists()


def test_login_lock_per_address_and_old_failures_expire(db):
    from datetime import timedelta
    from django.utils import timezone
    from .models import LoginThrottle
    from .throttle import LIMITS
    c = APIClient()
    for i in range(LIMITS["ip"]):  # a different name every time: only the address key can lock
        assert c.post("/api/auth/login", {"username": f"nobody{i}", "password": "x"}, format="json", HTTP_X_REAL_IP="203.0.113.7").status_code == 400
    r = c.post("/api/auth/login", {"username": "nobody-new", "password": "x"}, format="json", HTTP_X_REAL_IP="203.0.113.7")
    assert r.status_code == 429
    assert c.post("/api/auth/login", {"username": "nobody-new", "password": "x"}, format="json", HTTP_X_REAL_IP="203.0.113.8").status_code == 400
    # A client's own X-Forwarded-For never counts, only X-Real-IP (set by Caddy, which is the only way to reach the app): otherwise
    # sending a different forged value on every attempt would let the address-based lock be sidestepped while really hammering from one place.
    for i in range(LIMITS["ip"]):
        assert c.post("/api/auth/login", {"username": f"spoof{i}", "password": "x"}, format="json", HTTP_X_REAL_IP="203.0.113.9", HTTP_X_FORWARDED_FOR=f"1.2.3.{i}").status_code == 400
    assert c.post("/api/auth/login", {"username": "spoof-new", "password": "x"}, format="json", HTTP_X_REAL_IP="203.0.113.9", HTTP_X_FORWARDED_FOR="9.9.9.9").status_code == 429
    # Failures older than the window start from zero again.
    LoginThrottle.objects.filter(key="user:slow").delete()
    LoginThrottle.objects.create(key="user:slow", fails=4, last_fail=timezone.now() - timedelta(minutes=20))
    assert c.post("/api/auth/login", {"username": "slow", "password": "x"}, format="json").status_code == 400
    assert LoginThrottle.objects.get(key="user:slow").fails == 1 and LoginThrottle.objects.get(key="user:slow").locked_until is None


def test_auth_gate_for_caddy(client, db):
    assert APIClient().get("/api/auth/gate").status_code == 401
    assert client.get("/api/auth/gate").status_code == 204


# --- v0.8: private area ("Mein Bereich") -------------------------------------------------------------------------

def _private(c):
    return c.get("/api/auth/me").json()["nav"]["private"]


def test_private_area_is_created_once_and_only_the_owner_uses_it(admin, db):
    ann, ac = _member("ann")
    bob, bc = _member("bob", "IT-Team")  # global write rights must not reach it
    area = _private(ac)
    assert area and _private(ac) == area and Node.objects.filter(owner=ann).count() == 1
    page = create(ac, "page", "Geheim", area)
    assert ac.put(f"/api/pages/{page}/content", {"html": "<p>streng geheim</p>", "base_version": 1}, format="json").status_code == 200
    assert ac.get(f"/api/nodes/{page}").status_code == 200
    assert [n["id"] for n in ac.get("/api/tree?scope=private").json()] == [area]
    assert ac.get("/api/tree?scope=private").json()[0]["vis"] == {"kind": "private", "badge": "Privat", "text": "Nur du"}  # not "Nur Admin"
    assert ac.get(f"/api/nodes/{page}/export?type=md").status_code in (200, 403)  # 403 only by the download right
    for who in (bc, admin):
        assert who.get(f"/api/nodes/{area}").status_code == 404
        assert who.get(f"/api/nodes/{page}").status_code == 404
        assert who.put(f"/api/pages/{page}/content", {"html": "x", "base_version": 2}, format="json").status_code in (403, 404)
        assert who.post("/api/nodes", {"kind": "page", "title": "Fremd", "parent": area}, format="json").status_code in (403, 404)
        assert who.get(f"/api/tree?parent={area}").status_code in (403, 404)
        assert who.get(f"/api/nodes/{page}/export?type=md").status_code in (403, 404)
        assert page not in str(who.get("/api/tree").json()) and str(area) not in str(who.get("/api/tree?scope=other").json())
        assert area not in [n["id"] for n in who.get("/api/tree?scope=private").json()]
        assert "streng" not in who.get("/api/search?q=streng").content.decode()
    assert ac.get("/api/search?q=streng").json() != []
    assert "Mein Bereich" not in admin.get("/api/admin/folders").content.decode()


def test_private_trash_stats_and_user_deletion(admin, db):
    ann, ac = _member("ann")
    area = _private(ac)
    page = create(ac, "page", "Weg", area)
    assert ac.delete(f"/api/nodes/{page}").status_code in (200, 204)
    assert [i["id"] for i in ac.get("/api/trash").json()["items"]] == [page]
    assert admin.get("/api/trash").json()["items"] == []
    assert admin.post(f"/api/trash/{page}/restore").status_code == 404
    assert ac.post(f"/api/trash/{page}/restore").status_code == 200
    assert "Mein Bereich" not in str(admin.get("/api/stats").content.decode())
    from django.db.models import ProtectedError
    with pytest.raises(ProtectedError):
        ann.delete()  # a hard delete never leaves an ownerless (admin-visible) area behind
    assert Node.objects.filter(owner=ann).exists()


def test_deleting_a_user_keeps_user_and_private_area_hidden_until_restored_together(admin, db):
    from datetime import timedelta
    from django.core.management import call_command
    from django.utils import timezone
    from .models import UserSettings
    ann, ac = _member("ann")
    area = _private(ac)
    page = create(ac, "page", "Privat", area)
    r = admin.delete(f"/api/admin/users/{ann.id}")
    assert r.status_code == 200 and not r.json()["is_active"] and r.json()["deleted_at"]
    ann.refresh_from_db()
    assert not ann.is_active and Node.objects.get(pk=area).deleted_at
    assert admin.get(f"/api/nodes/{page}").status_code == 404 and admin.get(f"/api/nodes/{area}").status_code == 404
    assert [i for i in admin.get("/api/trash").json()["items"] if i["id"] == area] == []
    assert admin.patch(f"/api/admin/users/{ann.id}", {"is_active": True}, format="json").status_code == 400
    assert admin.get("/api/admin/retention").json() == {"user_retention_days": 30}
    assert admin.put("/api/admin/retention", {"user_retention_days": 10}, format="json").status_code == 200
    assert admin.put("/api/admin/retention", {"user_retention_days": 0}, format="json").status_code == 400
    # restore inside the retention: both come back, only the owner sees the content
    assert admin.post(f"/api/admin/users/{ann.id}/restore").status_code == 200
    c2 = APIClient(); c2.force_login(User.objects.get(pk=ann.id))
    assert c2.get(f"/api/nodes/{page}").status_code == 200 and admin.get(f"/api/nodes/{page}").status_code == 404
    # after the retention the timer command removes user and area for good, and restore is gone
    admin.delete(f"/api/admin/users/{ann.id}")
    call_command("purge_trash")
    assert User.objects.filter(pk=ann.id).exists()
    UserSettings.objects.filter(user=ann).update(deleted_at=timezone.now() - timedelta(days=11))
    assert admin.post(f"/api/admin/users/{ann.id}/restore").status_code == 404
    call_command("purge_trash")
    assert not User.objects.filter(pk=ann.id).exists() and not Node.objects.filter(pk=area).exists()


def test_team_group_names_do_not_double_the_word_team(admin, db):
    from django.contrib.auth.models import Group
    lead, _ = _member("tom")
    t1 = _team(admin, "Team IT", lead)
    t2 = _team(admin, "Netz", _member("nina")[0])
    names = set(Group.objects.filter(name__contains="·").values_list("name", flat=True))
    assert {"Team IT · Lesen", "Team IT · Schreiben", "Team Netz · Lesen", "Team Netz · Schreiben"} <= names
    assert not any(n.startswith("Team Team") for n in names) and t1["name"] == "Team IT" and t2["name"] == "Netz"


def test_share_setting_who_may_share_leader_or_members(admin, db):
    la, lac = _member("lea"); wa, wac = _member("walt"); ra, rac = _member("rita"); lb, lbc = _member("leo")
    a = _team(admin, "Netz", la, [(wa, True), (ra, False)])
    b = _team(admin, "Team IT", lb)
    folder = create(lac, "folder", "Gemeinsam", a["area"])
    put = lambda c, teams: c.put(f"/api/nodes/{folder}/shares", {"teams": teams}, format="json")
    ro = [{"team": b["id"], "edit": False}]
    # Default: only the leader shares; members of the owning team see the folder but cannot share it.
    assert next(t for t in admin.get("/api/teams").json() if t["id"] == a["id"])["share_by_members"] is False
    assert put(wac, ro).status_code == 403 and put(rac, ro).status_code == 403
    assert wac.get(f"/api/nodes/{folder}/shares").json()["can_manage"] is False
    # Only the leader (or an admin) changes the setting, and it is validated.
    assert wac.patch(f"/api/teams/{a['id']}", {"share_by_members": True}, format="json").status_code in (403, 404)
    assert lac.patch(f"/api/teams/{a['id']}", {"share_by_members": "ja"}, format="json").status_code == 400
    assert lac.patch(f"/api/teams/{a['id']}", {"share_by_members": True}, format="json").json()["share_by_members"] is True
    # Now every member of the team shares; readers only pass on read access, writers may grant edit too.
    assert wac.get(f"/api/nodes/{folder}/shares").json()["can_manage"] is True
    assert {n["title"]: n["can_share"] for n in wac.get(f"/api/tree?parent={a['area']}").json()} == {"Gemeinsam": True}
    assert put(rac, [{"team": b["id"], "edit": True}]).status_code == 403
    assert put(rac, ro).status_code == 200 and put(wac, [{"team": b["id"], "edit": True}]).status_code == 200
    assert put(rac, [{"team": b["id"], "edit": True}]).status_code == 200  # edit was already there: nothing new is granted
    assert put(lbc, ro).status_code in (403, 404)  # the other team's leader still cannot
    # Back to leaders only.
    assert lac.patch(f"/api/teams/{a['id']}", {"share_by_members": False}, format="json").status_code == 200
    assert put(wac, []).status_code == 403 and put(lac, []).status_code == 200


def test_search_all_words_any_order_and_filters_never_widen_the_rights(admin, db):
    from .models import Node
    la, lac = _member("lea"); ma, mac = _member("mia"); lb, lbc = _member("leo")
    a = _team(admin, "Netz", la, [(ma, True)]); b = _team(admin, "Team IT", lb)
    def page(c, title, parent, html):
        p = create(c, "page", title, parent)
        assert c.put(f"/api/pages/{p}/content", {"html": html, "base_version": 1}, format="json").status_code == 200
        return p
    shared = create(lac, "folder", "Gemeinsam", a["area"])
    p1 = page(lac, "Druckertreiber", a["area"], "<p>Treiber für Windows und Linux</p>")
    p2 = page(lac, "Anleitung Linux", a["area"], "<p>Installation ohne Windows</p>")
    p3 = page(lac, "Freigegeben", shared, "<p>Treiber im gemeinsamen Ordner</p>")
    p4 = page(lbc, "Eigene IT-Seite", b["area"], "<p>Treiber für Windows beim IT-Team</p>")
    private = mac.get("/api/auth/me").json()["nav"]["private"]
    p5 = page(mac, "Privatnotiz", private, "<p>Treiber Windows geheim</p>")
    titles = lambda c, q, *scopes: sorted(h["title"] for h in c.get("/api/search", {"q": q, "scope": list(scopes)}).json())
    # Every word has to occur, in title or content, in any order (not just the exact phrase).
    assert titles(lac, "windows treiber") == titles(lac, "treiber windows") == ["Druckertreiber"]
    assert titles(lac, "linux windows") == ["Anleitung Linux", "Druckertreiber"]  # one word in the title, one in the text
    assert titles(lac, "treiber") == ["Druckertreiber", "Freigegeben"] and titles(lac, "linux treiber windows nichtda") == []
    # Filters narrow, never widen: team, private, several at once, all.
    assert titles(mac, "treiber windows") == ["Druckertreiber", "Privatnotiz"]
    assert titles(mac, "treiber windows", "private") == ["Privatnotiz"]
    assert titles(mac, "treiber windows", f"team:{a['id']}") == ["Druckertreiber"]
    assert titles(mac, "treiber windows", f"team:{a['id']}", "private") == ["Druckertreiber", "Privatnotiz"]
    assert titles(mac, "treiber windows", "all") == titles(mac, "treiber windows")
    h = mac.get("/api/search", {"q": "treiber windows"}).json()
    assert {x["title"]: (x["group"], x["bucket"]) for x in h} == {"Druckertreiber": ("Netz", "team"), "Privatnotiz": ("Privat", "private")}
    # A team's content stays invisible to people outside it, whatever the filter says; private areas are nobody else's, admins included.
    assert titles(lbc, "treiber windows", f"team:{a['id']}") == [] and titles(lbc, "treiber windows") == ["Eigene IT-Seite"]
    assert titles(lbc, "treiber windows", "private") == [] and titles(admin, "treiber windows", "private") == []
    assert "Privatnotiz" not in titles(admin, "treiber windows") and "Privatnotiz" not in titles(lac, "treiber windows", "private", "all")
    assert titles(mac, "treiber windows", "team:99999", "gibt:es:nicht") == []
    # Shared folders belong to the receiving team's filter, only after the share and only what the team may read.
    assert titles(lbc, "treiber", f"team:{b['id']}") == ["Eigene IT-Seite"]
    assert lac.put(f"/api/nodes/{shared}/shares", {"teams": [{"team": b["id"], "edit": False}]}, format="json").status_code == 200
    assert titles(lbc, "treiber", f"team:{b['id']}") == ["Eigene IT-Seite", "Freigegeben"]
    assert titles(lbc, "treiber", f"team:{a['id']}") == ["Freigegeben"]  # of team A only what was shared
    assert APIClient().get("/api/search", {"q": "treiber", "scope": ["private"]}).json() == []


def test_search_exact_mode_whole_words_and_phrases_with_the_same_rights(admin, db):
    la, lac = _member("lea"); ma, mac = _member("mia"); lb, lbc = _member("leo")
    a = _team(admin, "Netz", la, [(ma, True)]); b = _team(admin, "Team IT", lb)
    def page(c, title, parent, html):
        p = create(c, "page", title, parent)
        assert c.put(f"/api/pages/{p}/content", {"html": html, "base_version": 1}, format="json").status_code == 200
        return p
    page(lac, "Handbuch", a["area"], "<p>Der Treiber für Windows und Linux wird installiert.</p>")
    page(lac, "Treibern", a["area"], "<p>Mehrere Treiber-Pakete und Treibern im Archiv.</p>")
    page(lac, "Druckertreiber", a["area"], "<p>Nur der Druckertreiber hier.</p>")
    private = mac.get("/api/auth/me").json()["nav"]["private"]
    page(mac, "Privat", private, "<p>Der Treiber privat</p>")
    page(lbc, "Fremd", b["area"], "<p>Der Treiber im IT-Team</p>")
    def titles(c, q, *scopes, match="exact"):
        return sorted(h["title"] for h in c.get("/api/search", {"q": q, "scope": list(scopes), "match": match}).json())
    # Contains (default and explicit) keeps prefixes and stems; exact keeps whole words only (case does not matter).
    both = ["Handbuch", "Treibern"]
    assert titles(lac, "treiber", match="contains") == titles(lac, "treiber", match="") == titles(lac, "treibern", match="contains") == both  # stems
    assert titles(lac, "treib", match="contains") == both  # prefix
    assert titles(lac, "treiber") == titles(lac, "TREIBER") == both  # "Treiber-Pakete" is the whole word "Treiber"; "Druckertreiber" is not
    assert titles(lac, "treibern") == ["Treibern"] and titles(lac, "treib") == []  # no stems, no prefixes
    # Several words: each one exactly, any order; "quoted" = the exact phrase in that order.
    assert titles(lac, "linux windows") == ["Handbuch"] and titles(lac, "windows treibern") == []
    assert titles(lac, '"windows und linux"') == ["Handbuch"] and titles(lac, '"linux und windows"') == []
    assert titles(lac, '"für windows" treiber') == ["Handbuch"]
    h = lac.get("/api/search", {"q": "linux", "match": "exact"}).json()[0]
    assert "\x02Linux\x03" in h["snippet"] and h["path"] == "Netz"
    # Same rights as always: another team's pages, other people's private areas and admins' views stay as they are.
    assert titles(mac, "treiber") == ["Handbuch", "Privat", "Treibern"] and titles(mac, "treiber", "private") == ["Privat"]
    assert titles(lbc, "treiber") == ["Fremd"] and titles(lbc, "treiber", f"team:{a['id']}") == [] and titles(lbc, "treiber", "private") == []
    assert "Privat" not in titles(admin, "treiber") and titles(admin, "treiber", "private") == []
    assert APIClient().get("/api/search", {"q": "treiber", "match": "exact"}).json() == []
    for q in ['"', '""', '" "', "&|!():*'"]:
        assert lac.get("/api/search", {"q": q, "match": "exact"}).status_code == 200


# --- v0.8: start admin, own password, teams without members -----------------------------------------------------

def test_start_admin_created_once_and_must_change_the_password(db):
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from .models import AuditLog, UserSettings
    U = get_user_model()
    assert not U.objects.exists()
    call_command("ensure_start_admin")
    admin = U.objects.get(username="admin")
    assert admin.is_superuser and admin.check_password("admin1234!") and UserSettings.objects.get(user=admin).must_change_password
    call_command("ensure_start_admin")  # idempotent
    assert U.objects.count() == 1
    c = APIClient()
    assert c.post("/api/auth/login", {"username": "admin", "password": "admin1234!"}, format="json").json()["must_change_password"] is True
    # Until the password is changed nothing but me, logout and the change itself works.
    r = c.get("/api/tree")
    assert r.status_code == 403 and r.json()["must_change_password"] is True
    assert c.get("/api/teams").status_code == 403 and c.get("/api/auth/me").status_code == 200
    pw = lambda **kw: c.post("/api/auth/password", {"old": "admin1234!", "new": "Sehr-Neues-Passwort-7", "new2": "Sehr-Neues-Passwort-7", **kw}, format="json")
    assert pw(old="falsch").status_code == 400 and pw(new2="anders").status_code == 400
    assert pw(new="admin1234!", new2="admin1234!").status_code == 400  # not the old one again
    assert pw(new="12345678", new2="12345678").status_code == 400  # Django validators (too common)
    r = pw()
    assert r.status_code == 200 and r.json()["must_change_password"] is False
    assert c.get("/api/tree").status_code == 200  # same session, now free
    assert AuditLog.objects.filter(action="password", details__art="erzwungen", username="admin").count() == 1
    # The default password works only once: afterwards it is gone, the new one logs in.
    assert APIClient().post("/api/auth/login", {"username": "admin", "password": "admin1234!"}, format="json").status_code == 400
    assert APIClient().post("/api/auth/login", {"username": "admin", "password": "Sehr-Neues-Passwort-7"}, format="json").json()["must_change_password"] is False


def test_start_admin_is_not_created_on_installations_with_users(db):
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    get_user_model().objects.create_user("vorhanden", password="x-test-pass-1")
    call_command("ensure_start_admin")
    assert list(get_user_model().objects.values_list("username", flat=True)) == ["vorhanden"]


def test_own_password_change_for_every_user_and_throttled(admin, db):
    ann, ac = _member("ann")
    ok = {"old": "x-test-pass-1", "new": "Neues-Passwort-Ann-9", "new2": "Neues-Passwort-Ann-9"}
    assert APIClient().post("/api/auth/password", ok, format="json").status_code == 403
    for i in range(5):
        assert ac.post("/api/auth/password", {**ok, "old": "falsch"}, format="json").status_code == 400
    assert ac.post("/api/auth/password", ok, format="json").status_code == 429  # lock, even with the right old password
    from .models import LoginThrottle
    LoginThrottle.objects.filter(key__startswith="pwchange:").update(locked_until=None, fails=0)
    assert ac.post("/api/auth/password", ok, format="json").status_code == 200 and ac.get("/api/tree").status_code == 200
    assert APIClient().post("/api/auth/login", {"username": "ann", "password": "x-test-pass-1"}, format="json").status_code == 400
    assert APIClient().post("/api/auth/login", {"username": "ann", "password": "Neues-Passwort-Ann-9"}, format="json").status_code == 200


def test_team_may_start_without_members_but_not_without_a_leader_once_it_has_some(admin, db):
    lead, lc = _member("lea")
    r = admin.post("/api/teams", {"name": "Leer", "members": []}, format="json")
    assert r.status_code == 201 and r.json()["members"] == [] and r.json()["area"]
    tid = r.json()["id"]
    assert admin.post("/api/teams", {"name": "Zwei"}, format="json").status_code == 201  # no members key at all
    assert admin.patch(f"/api/teams/{tid}", {"members": [{"user": lead.id, "can_write": True}]}, format="json").status_code == 400  # members need a leader
    assert admin.patch(f"/api/teams/{tid}", {"members": [{"user": lead.id, "is_leader": True}]}, format="json").status_code == 200
    assert lc.patch(f"/api/teams/{tid}", {"members": []}, format="json").status_code == 403  # a leader never changes who is in the team
    assert admin.patch(f"/api/teams/{tid}", {"members": []}, format="json").status_code == 200  # an admin may


def test_page_keeps_embedded_document_blocks_and_files_stay_in_the_folder(client):
    from django.core.files.uploadedfile import SimpleUploadedFile
    area = create(client, "area", "IT")
    page = create(client, "page", "Mit Datei", area)
    up = client.post("/api/files", {"parent": area, "file": SimpleUploadedFile("Plan.docx", _zip({"word/document.xml": "<w:p><w:t>Notfallplan</w:t></w:p>"}))}, format="multipart")
    assert up.status_code == 201
    fid = up.json()["id"]
    html = f'<p>Text davor</p><div data-docfile="{fid}" data-docname="Plan.docx"></div><p>Text danach</p><div data-docfile="x" onclick="evil()" style="x"></div>'
    assert client.put(f"/api/pages/{page}/content", {"html": html, "base_version": 1}, format="json").status_code == 200
    stored = client.get(f"/api/nodes/{page}").json()["content_html"]
    assert f'data-docfile="{fid}"' in stored and 'data-docname="Plan.docx"' in stored and "Text davor" in stored and "Text danach" in stored
    assert "onclick" not in stored and "style=" not in stored  # nothing but the two data attributes survives on the block
    # The embedded file is an ordinary file node of the folder: found by the search, readable by the page's readers only.
    assert [h["title"] for h in client.get("/api/search", {"q": "notfallplan"}).json()] == ["Plan.docx"]
    assert client.get(f"/api/nodes/{fid}").json()["permissions"]["write"] is True
    assert APIClient().get(f"/api/nodes/{fid}").status_code in (401, 403, 404)


def test_file_downloads_may_be_framed_by_the_own_page_only(client):
    from django.core.files.uploadedfile import SimpleUploadedFile
    area = create(client, "area", "IT")
    r = client.post("/api/files", {"parent": area, "file": SimpleUploadedFile("Plan.pdf", _pdf("Hallo"), content_type="application/pdf")}, format="multipart")
    assert r.status_code == 201
    url = r.json()["versions"][0]["url"]
    for suffix in ("", "?download=1"):
        resp = client.get(url + suffix)
        assert resp.status_code == 200 and resp["X-Frame-Options"] == "SAMEORIGIN"  # the PDF preview is an iframe on our own origin
    assert client.get(url)["Content-Type"] == "application/pdf" and "inline" in client.get(url)["Content-Disposition"]
    assert client.get("/api/auth/me")["X-Frame-Options"] == "DENY"  # everything else stays unframeable


def test_inline_files_are_attachments_hidden_from_the_tree_but_reachable(client):
    from django.core.files.uploadedfile import SimpleUploadedFile
    area = create(client, "area", "IT")
    folder = create(client, "folder", "Doku", area)
    page = create(client, "page", "Seite", folder)
    up = lambda name, **kw: client.post("/api/files", {"parent": folder, "file": SimpleUploadedFile(name, _pdf("Hallo"), content_type="application/pdf"), **kw}, format="multipart")
    inline, normal = up("Bild 1.pdf", attachment="1"), up("Handbuch.pdf")
    assert inline.status_code == normal.status_code == 201
    titles = lambda parent: sorted(n["title"] for n in client.get(f"/api/tree?parent={parent}").json())
    assert titles(folder) == ["Handbuch.pdf", "Seite"]  # the attachment is not listed
    # A folder that only holds an attachment looks empty in the tree; the attachment itself stays reachable.
    only = create(client, "folder", "Nur Anhang", area)
    r = client.post("/api/files", {"parent": only, "attachment": "true", "file": SimpleUploadedFile("x.pdf", _pdf("x"), content_type="application/pdf")}, format="multipart")
    assert next(n for n in client.get(f"/api/tree?parent={area}").json() if n["title"] == "Nur Anhang")["has_children"] is False
    for resp in (inline, r):
        node = resp.json()
        assert client.get(f"/api/nodes/{node['id']}").status_code == 200 and client.get(node["versions"][0]["url"]).status_code == 200
        assert client.get(node["versions"][0]["url"] + "?download=1").status_code == 200
        assert client.get("/api/search", {"q": "Hallo"}).status_code == 200
    assert APIClient().get(inline.json()["versions"][0]["url"]).status_code in (401, 403, 404)  # rights unchanged
    # Existing data: files that the page's own content shows (<img>) or embeds (data-docfile) in the page's folder become attachments.
    from importlib import import_module
    from django.apps import apps
    img, doc, other_folder, loose = up("Bild 2.pdf"), up("Dokument.pdf"), None, up("Lose.pdf")
    elsewhere = client.post("/api/files", {"parent": area, "file": SimpleUploadedFile("Woanders.pdf", _pdf("w"), content_type="application/pdf")}, format="multipart")
    html = (f'<p><img src="{img.json()["versions"][0]["url"]}"></p><div data-docfile="{doc.json()["id"]}" data-docname="Dokument.pdf"></div>'
            f'<img src="{elsewhere.json()["versions"][0]["url"]}">')
    assert client.put(f"/api/pages/{page}/content", {"html": html, "base_version": 1}, format="json").status_code == 200
    from .models import Node
    Node.objects.filter(pk__in=[img.json()["id"], doc.json()["id"]]).update(hidden=False)
    import_module("core.migrations.0027_hidden_attachments").hide_inline_files(apps, None)
    flags = {n.title: n.hidden for n in Node.objects.filter(kind="file")}
    assert flags["Bild 2.pdf"] and flags["Dokument.pdf"]  # shown / embedded by the page, same folder
    assert not flags["Lose.pdf"] and not flags["Woanders.pdf"] and not flags["Handbuch.pdf"]  # unreferenced, or in another folder: untouched


def test_reorder_nodes_inside_a_folder(admin, db):
    la, lac = _member("lea"); ra, rac = _member("rita"); lb, lbc = _member("leo")
    team = _team(admin, "Netz", la, [(ra, False)]); other = _team(admin, "Zwei", lb)
    folder = create(lac, "folder", "Ordner", team["area"])
    a, b, c = create(lac, "page", "A", folder), create(lac, "page", "B", folder), create(lac, "folder", "C", folder)
    order = lambda: [n["title"] for n in lac.get(f"/api/tree?parent={folder}").json()]
    assert order() == ["A", "B", "C"]
    move = lambda who, node, before: who.post(f"/api/nodes/{node}/reorder", {"before": before}, format="json")
    assert move(lac, c, a).status_code == 200 and order() == ["C", "A", "B"]
    assert move(lac, c, None).status_code == 200 and order() == ["A", "B", "C"]
    assert move(lac, a, None).status_code == 200 and order() == ["B", "C", "A"]
    assert move(lac, a, b).status_code == 200 and order() == ["A", "B", "C"]
    new = create(lac, "page", "D", folder)
    assert order()[-1] == "D"  # new items go to the end
    # Nothing outside the folder, nothing without the write right, and the order is the stored one for everybody.
    foreign = create(lbc, "page", "X", other["area"])
    assert move(lac, a, foreign).status_code == 400 and order() == ["A", "B", "C", "D"]
    assert move(rac, b, a).status_code == 403 and move(lbc, b, a).status_code == 404 and move(APIClient(), b, a).status_code in (401, 403, 404)
    assert [n["title"] for n in rac.get(f"/api/tree?parent={folder}").json()] == ["A", "B", "C", "D"]
    assert lac.post(f"/api/nodes/{team['area']}/reorder", {"before": None}, format="json").status_code == 403  # areas have no folder to order in
    assert lac.post(f"/api/nodes/{new}/reorder", {"before": "nicht-uuid"}, format="json").status_code == 400


# --- v0.8.3: private folders shared with single users or teams -----------------------------------------------------

def _private_setup(admin):
    ann, ac = _member("anna"); ben, bc = _member("ben"); cy, cc = _member("cy"); dora, dc = _member("dora")
    team = _team(admin, "Netz", dora)
    tm, tmc = _member("tom")
    _team(admin, "Zwei", tm)
    root = ac.get("/api/auth/me").json()["nav"]["private"]
    folder = create(ac, "folder", "Mein Ordner", root)
    sub = create(ac, "folder", "Unter", folder)
    page = create(ac, "page", "Notiz", folder)
    ac.put(f"/api/pages/{page}/content", {"html": "<p>streng vertraulich</p>", "base_version": 1}, format="json")
    other = create(ac, "folder", "Nicht geteilt", root)
    return ann, ac, ben, bc, cy, cc, dora, dc, tm, tmc, team, root, folder, sub, page, other


def test_private_folder_shared_with_one_user_read_only_and_back(admin, db):
    ann, ac, ben, bc, cy, cc, dora, dc, tm, tmc, team, root, folder, sub, page, other = _private_setup(admin)
    put = lambda who, users=(), teams=(), n=None: who.put(f"/api/nodes/{n or folder}/shares", {"users": list(users), "teams": list(teams)}, format="json")
    # Without a share nobody sees it, admins included.
    for who in (bc, cc, admin):
        assert who.get(f"/api/nodes/{folder}").status_code == 404 and who.get(f"/api/nodes/{page}").status_code == 404
    assert put(ac, [{"user": ben.id, "edit": False}]).status_code == 200
    # The recipient reads the folder and everything below it (not the rest of the private area), and cannot write.
    assert bc.get(f"/api/nodes/{folder}").status_code == 200 and bc.get(f"/api/nodes/{page}").status_code == 200 and bc.get(f"/api/nodes/{sub}").status_code == 200
    assert bc.get(f"/api/nodes/{other}").status_code == 404 and bc.get(f"/api/nodes/{root}").status_code == 404
    assert [n["title"] for n in bc.get(f"/api/tree?parent={folder}").json()] == ["Notiz", "Unter"] or sorted(n["title"] for n in bc.get(f"/api/tree?parent={folder}").json()) == ["Notiz", "Unter"]
    assert bc.put(f"/api/pages/{page}/content", {"html": "x", "base_version": 2}, format="json").status_code == 403
    assert bc.post("/api/nodes", {"kind": "page", "title": "Fremd", "parent": folder}, format="json").status_code == 403
    # Everybody else, admin included, still sees nothing.
    for who in (cc, dc, admin):
        assert who.get(f"/api/nodes/{folder}").status_code == 404
    # Search finds it for the recipient with its own group, not for others; the own filter "private" stays the own area.
    hit = bc.get("/api/search", {"q": "vertraulich"}).json()
    assert [(h["title"], h["group"]) for h in hit] == [("Notiz", "Freigegeben von anna")]
    assert cc.get("/api/search", {"q": "vertraulich"}).json() == [] and bc.get("/api/search", {"q": "vertraulich", "scope": ["private"]}).json() == []
    assert [h["group"] for h in ac.get("/api/search", {"q": "vertraulich"}).json()] == ["Privat"]
    # Where the recipient sees it: "Für mich freigegeben" (incoming for a user), the path starts at the shared folder, tab = Privat.
    inc = bc.get("/api/shares/incoming").json()
    assert inc == [{"id": folder, "kind": "folder", "title": "Mein Ordner", "from_team": "anna (privat)", "edit": False, "to": "Du", "to_user": True, "can_leave": True}]
    d = bc.get(f"/api/nodes/{page}").json()
    assert d.get("via_user") is True and [x["id"] for x in d["breadcrumb"]] == [folder] and "via_team" not in d
    assert "via_user" not in ac.get(f"/api/nodes/{page}").json()
    # Tree listing: the owner sees the share icon names, the recipient does not learn who else has it.
    row = next(n for n in ac.get(f"/api/tree?parent={root}").json() if n["title"] == "Mein Ordner")
    assert row["shared"] == ["ben"] and row["can_share"] is True
    # The recipient cannot hand it on, change sharing or rights, move or delete the folder.
    assert put(bc, [{"user": cy.id}]).status_code == 403 and put(bc, [], n=sub).status_code == 403
    assert bc.put(f"/api/nodes/{folder}/permissions", {"rows": []}, format="json").status_code in (403, 404)
    assert bc.delete(f"/api/nodes/{folder}").status_code == 403 and bc.patch(f"/api/nodes/{folder}", {"parent": None}, format="json").status_code in (403, 404)
    assert bc.get(f"/api/nodes/{folder}/shares").json() == {"shared": [], "users": [], "can_manage": False, "teams": [], "owner": "anna (privat)", "private": True}
    assert next(n for n in bc.get(f"/api/tree?parent={folder}").json() if n["title"] == "Unter")["can_share"] is False
    # Taking it back: the recipient loses access at once.
    assert put(ac, []).json()["users"] == [] and bc.get(f"/api/nodes/{page}").status_code == 404 and bc.get("/api/shares/incoming").json() == []


def test_private_folder_with_edit_for_a_user_and_for_a_team(admin, db):
    ann, ac, ben, bc, cy, cc, dora, dc, tm, tmc, team, root, folder, sub, page, other = _private_setup(admin)
    put = lambda users=(), teams=(): ac.put(f"/api/nodes/{folder}/shares", {"users": list(users), "teams": list(teams)}, format="json")
    # Edit for one user: writes pages, creates content, still cannot manage.
    assert put([{"user": ben.id, "edit": True}]).status_code == 200
    assert bc.put(f"/api/pages/{page}/content", {"html": "<p>geändert von ben</p>", "base_version": 2}, format="json").status_code == 200
    new = create(bc, "page", "Von Ben", folder)
    assert ac.get(f"/api/nodes/{new}").status_code == 200 and cc.get(f"/api/nodes/{new}").status_code == 404
    assert bc.get("/api/shares/incoming").json()[0]["edit"] is True
    # A team gets it too (read only here); its members read, strangers do not; the team's tab lists it with the owner's name.
    assert put([{"user": ben.id, "edit": True}], [{"team": team["id"], "edit": False}]).status_code == 200
    assert dc.get(f"/api/nodes/{page}").status_code == 200 and dc.put(f"/api/pages/{page}/content", {"html": "x", "base_version": 3}, format="json").status_code == 403
    assert tmc.get(f"/api/nodes/{page}").status_code == 404 and cc.get(f"/api/nodes/{page}").status_code == 404
    inc = dc.get("/api/shares/incoming").json()
    assert inc == [{"id": folder, "title": "Mein Ordner", "from_team": "anna (privat)", "edit": False, "to": "Team Netz", "to_user": False, "can_leave": False}] or inc[0]["to_user"] is False
    assert dc.get(f"/api/nodes/{page}").json()["via_team"] == team["id"]
    # The team cannot share it on or change the rights either.
    assert dc.put(f"/api/nodes/{folder}/shares", {"teams": []}, format="json").status_code == 403
    assert ac.get(f"/api/nodes/{folder}/shares").json()["shared"][0]["name"] == "Netz"
    # Edit for a team needs the owner, and the owner's audit entry carries no folder name.
    assert put([], [{"team": team["id"], "edit": True}]).status_code == 200 and dc.put(f"/api/pages/{page}/content", {"html": "<p>y</p>", "base_version": 3}, format="json").status_code == 200
    from .models import AuditLog
    logs = AuditLog.objects.filter(action="permissions", details__has_key="freigabe")
    assert logs.exists() and not any("Mein Ordner" in str(l.details) or l.node_title == "Mein Ordner" for l in logs)


def test_private_share_validation_and_people_search(admin, db):
    ann, ac, ben, bc, cy, cc, dora, dc, tm, tmc, team, root, folder, sub, page, other = _private_setup(admin)
    put = lambda body, n=None: ac.put(f"/api/nodes/{n or folder}/shares", body, format="json")
    assert put({"users": [{"user": ann.id}]}).status_code == 400  # not yourself
    assert put({"users": [{"user": 99999}]}).status_code == 400 and put({"users": [{"user": "x"}]}).status_code == 400
    assert put({"users": [{"user": ben.id}]}, n=page).status_code == 200 and put({"users": [{"user": ben.id}]}, n=root).status_code == 400  # folders and pages, not the area
    ben.is_active = False
    ben.save()
    assert put({"users": [{"user": ben.id}]}).status_code == 400  # blocked accounts cannot receive
    assert put({"users": [{"user": cy.id}], "teams": [{"team": 99999}]}).status_code == 400
    # Only the owner shares; an admin cannot even see the folder.
    assert admin.put(f"/api/nodes/{folder}/shares", {"users": [{"user": cy.id}]}, format="json").status_code == 404
    assert bc.put(f"/api/nodes/{folder}/shares", {"users": [{"user": cy.id}]}, format="json").status_code in (403, 404)
    # Finding people: two letters at least, active others only, never yourself.
    assert [p["username"] for p in ac.get("/api/people", {"q": "c"}).json()] == []
    assert [p["username"] for p in ac.get("/api/people", {"q": "cy"}).json()] == ["cy"]
    assert "anna" not in [p["username"] for p in ac.get("/api/people", {"q": "an"}).json()] and "ben" not in [p["username"] for p in ac.get("/api/people", {"q": "ben"}).json()]
    assert APIClient().get("/api/people", {"q": "cy"}).status_code in (401, 403)


def test_stats_scope_user_filter_and_lists(admin, db):
    """Leaders see only their teams' pages and people; members get 403; private areas never show up; ?user= filters."""
    lead, lc = _member("lea")
    other, oc = _member("otto")
    plain, pc = _member("pia")
    team = _team(admin, "Alpha", lead, [(plain, True)])
    team2 = _team(admin, "Beta", other)
    area, area2 = team["area"], team2["area"]
    mine = create(lc, "page", "Eigene Seite", str(area))
    foreign = create(oc, "page", "Fremde Seite", str(area2))
    pc.post(f"/api/nodes/{mine}/view")
    lc.post(f"/api/nodes/{mine}/view")
    private_page = create(lc, "page", "Geheim", lc.get("/api/auth/me").json()["nav"]["private"])
    st = lc.get("/api/stats").json()
    titles = {r["title"] for k in ("top", "edited", "created", "recent") for r in st[k]}
    assert "Eigene Seite" in titles and "Fremde Seite" not in titles and "Geheim" not in titles
    assert [t["name"] for t in st["teams"]] == ["Alpha"] and {u["name"] for u in st["users"]} == {"lea", "pia"}
    assert st["top"][0] == {"id": mine, "title": "Eigene Seite", "views": 2}
    assert st["created"][0]["user"] == "lea" and st["edited"][0]["user"] == "lea"
    only = lc.get(f"/api/stats?user={plain.id}").json()
    assert only["top"] == [{"id": mine, "title": "Eigene Seite", "views": 1}] and only["created"] == []
    assert lc.get(f"/api/stats?user={other.id}").status_code == 404  # not in the leader's teams
    assert lc.get(f"/api/stats?team={team2['id']}").status_code == 404
    assert pc.get("/api/stats").status_code == 403 and oc.get("/api/stats").status_code == 200
    a = admin.get("/api/stats").json()
    assert {"Eigene Seite", "Fremde Seite"} <= {r["title"] for r in a["created"]} and "Geheim" not in {r["title"] for r in a["created"]}
    assert {u["name"] for u in a["users"]} >= {"lea", "otto", "pia", "chef"}


def test_clear_whole_audit_log(admin, db):
    from .models import AuditLog
    lead, lc = _member("lea")
    _team(admin, "Alpha", lead)
    assert AuditLog.objects.count() > 1
    assert lc.delete("/api/audit", {"confirm": "PROTOKOLL LÖSCHEN"}, format="json").status_code == 403
    assert admin.delete("/api/audit").status_code == 400
    assert admin.delete("/api/audit", {"confirm": "ja"}, format="json").status_code == 400
    n = AuditLog.objects.count()
    r = admin.delete("/api/audit", {"confirm": "PROTOKOLL LÖSCHEN"}, format="json")
    assert r.status_code == 200 and r.json()["deleted"] == n
    rows = list(AuditLog.objects.all())
    assert len(rows) == 1 and rows[0].action == "audit" and rows[0].username == "chef" and rows[0].details == {"entries": n}
    assert APIClient().delete("/api/audit", {"confirm": "PROTOKOLL LÖSCHEN"}, format="json").status_code in (401, 403)
    assert admin.get("/api/audit").json()["total"] == 1


def test_admin_generated_password_and_forced_change_flag(admin, db):
    from .models import AuditLog, UserSettings
    lead, lc = _member("lea")
    # Generated password: returned once, works, forced change on by default, nothing in clear text in the log.
    r = admin.post("/api/admin/users", {"username": "neu1", "generate_password": True}, format="json")
    assert r.status_code == 201, r.content
    pw = r.json()["generated_password"]
    assert len(pw) == 16 and r.json()["must_change_password"] is True and "generated_password" not in admin.get("/api/admin/users").content.decode()
    c = APIClient()
    assert c.post("/api/auth/login", {"username": "neu1", "password": pw}, format="json").status_code == 200
    assert c.get("/api/tree").status_code == 403 and c.get("/api/tree").json()["must_change_password"] is True
    assert pw not in str(list(AuditLog.objects.values_list("details", flat=True)))
    # Two generated passwords differ; own password without the force flag stays normal.
    assert admin.post("/api/admin/users", {"username": "neu2", "generate_password": True}, format="json").json()["generated_password"] != pw
    r = admin.post("/api/admin/users", {"username": "neu3", "password": "langes-passwort-1"}, format="json")
    assert r.status_code == 201 and r.json()["must_change_password"] is False and "generated_password" not in r.json()
    r = admin.post("/api/admin/users", {"username": "neu4", "generate_password": True, "must_change_password": False}, format="json")
    assert r.json()["must_change_password"] is False
    # Existing user: flag set and removed without touching the password.
    u3 = User.objects.get(username="neu3"); before = u3.password
    assert admin.patch(f"/api/admin/users/{u3.id}", {"must_change_password": True}, format="json").json()["must_change_password"] is True
    assert User.objects.get(pk=u3.pk).password == before and UserSettings.objects.get(user=u3).must_change_password
    c3 = APIClient(); assert c3.post("/api/auth/login", {"username": "neu3", "password": "langes-passwort-1"}, format="json").status_code == 200
    assert c3.get("/api/tree").status_code == 403
    assert admin.patch(f"/api/admin/users/{u3.id}", {"must_change_password": False}, format="json").json()["must_change_password"] is False
    assert c3.get("/api/tree").status_code == 200
    # Only admins.
    assert lc.post("/api/admin/users", {"username": "x1", "generate_password": True}, format="json").status_code == 403
    assert lc.patch(f"/api/admin/users/{u3.id}", {"must_change_password": True}, format="json").status_code == 403


# --- v0.8.6: identical file content is stored once; file versions are cleaned up per team (default: keep everything) -------------

def _up(client, parent, name, data):
    from django.core.files.uploadedfile import SimpleUploadedFile
    r = client.post("/api/files", {"parent": str(parent), "file": SimpleUploadedFile(name, data)})
    assert r.status_code == 201, r.content
    return r.json()["id"]


def test_identical_files_share_one_stored_file(admin, db):
    from .models import FileVersion
    area = create(admin, "area", "Dedup")
    a, b = _up(admin, area, "a.txt", b"gleicher inhalt"), _up(admin, area, "b.txt", b"gleicher inhalt")
    c = _up(admin, area, "c.txt", b"anderer inhalt")
    va, vb, vc = (FileVersion.objects.get(node_id=n) for n in (a, b, c))
    assert va.file.name == vb.file.name and va.file.name != vc.file.name and va.sha256 == vb.sha256
    storage = va.file.storage
    assert vb.file.open("rb").read() == b"gleicher inhalt"
    from .admin_api import purge
    purge(Node.objects.get(pk=a))  # the other version still uses the file: it stays
    assert storage.exists(va.file.name) and FileVersion.objects.get(node_id=b).file.read() == b"gleicher inhalt"
    purge(Node.objects.get(pk=b))
    assert not storage.exists(va.file.name) and storage.exists(vc.file.name)
    # A new version and a restore with known content reuse the stored file as well.
    from django.core.files.uploadedfile import SimpleUploadedFile
    assert admin.post(f"/api/files/{c}/versions", {"file": SimpleUploadedFile("c.txt", b"neu")}).status_code == 200
    assert admin.post(f"/api/files/{c}/versions", {"file": SimpleUploadedFile("c.txt", b"anderer inhalt")}).status_code == 200
    names = list(FileVersion.objects.filter(node_id=c).values_list("file", flat=True))
    assert len(names) == 3 and len(set(names)) == 2


def test_file_version_retention_per_team(admin, db):
    from datetime import timedelta
    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.core.management import call_command
    from django.utils import timezone
    from .models import AuditLog, FileVersion
    lead, lc = _member("lea"); plain, pc = _member("pia")
    team = _team(admin, "Archiv", lead, [(plain, True)])
    node = _up(lc, team["area"], "doc.txt", b"v1")
    for i in (2, 3, 4, 5):
        assert lc.post(f"/api/files/{node}/versions", {"file": SimpleUploadedFile("doc.txt", f"v{i}".encode())}).status_code == 200
    vs = list(FileVersion.objects.filter(node_id=node).order_by("created_at"))
    assert len(vs) == 5
    for v, days in zip(vs, (400, 300, 20, 10, 0)):
        FileVersion.objects.filter(pk=v.pk).update(created_at=timezone.now() - timedelta(days=days))
    # Default: nothing configured, nothing deleted.
    assert team["file_keep_versions"] is None and team["file_keep_days"] is None
    call_command("purge_file_versions")
    assert FileVersion.objects.filter(node_id=node).count() == 5
    # Validation and rights: both values together, plain members cannot change it.
    url = f"/api/teams/{team['id']}"
    assert lc.patch(url, {"file_keep_versions": 2}, format="json").status_code == 400
    assert lc.patch(url, {"file_keep_versions": 0, "file_keep_days": 30}, format="json").status_code == 400
    assert pc.patch(url, {"file_keep_versions": 2, "file_keep_days": 30}, format="json").status_code in (403, 404)
    r = lc.patch(url, {"file_keep_versions": 2, "file_keep_days": 30}, format="json")
    assert r.status_code == 200 and r.json()["file_keep_versions"] == 2 and r.json()["file_keep_days"] == 30
    call_command("purge_file_versions", dry_run=True)
    assert FileVersion.objects.filter(node_id=node).count() == 5
    call_command("purge_file_versions")
    # Newest 2 stay (10 and 0 days); of the others only those older than 30 days go (400, 300); the 20-day one stays.
    assert FileVersion.objects.filter(node_id=node).count() == 3 and FileVersion.objects.filter(node_id=node).order_by("-created_at").first().sha256
    assert AuditLog.objects.filter(username="System", team_id=team["id"]).count() == 1
    # N larger than the count: nothing more goes however old; clearing the setting keeps everything again.
    assert lc.patch(url, {"file_keep_versions": 10, "file_keep_days": 1}, format="json").status_code == 200
    call_command("purge_file_versions")
    assert FileVersion.objects.filter(node_id=node).count() == 3
    assert lc.patch(url, {"file_keep_versions": None, "file_keep_days": None}, format="json").json()["file_keep_days"] is None
    # Files of a team without settings and private areas are never touched.
    other = _team(admin, "Anderes", plain)
    onode = _up(admin, other["area"], "o.txt", b"o1")
    call_command("purge_file_versions")
    assert FileVersion.objects.filter(node_id=onode).count() == 1


def test_reorder_moves_out_of_a_folder_and_to_the_top(admin, db):
    lead, lc = _member("lea"); plain, pc = _member("pia")
    team = _team(admin, "Ordnung", lead, [(plain, False)])
    area = team["area"]
    anleitungen, netzwerk = create(lc, "folder", "Anleitungen", area), create(lc, "folder", "Netzwerk", area)
    switch = create(lc, "folder", "Switch", netzwerk)
    page = create(lc, "page", "Seite", netzwerk)
    order = lambda p: [n["title"] for n in lc.get(f"/api/tree?parent={p}").json()] if False else [x.title for x in Node.objects.filter(parent_id=p, deleted_at=None).order_by("position")]
    assert order(area) == ["Anleitungen", "Netzwerk"]
    # Out of "Netzwerk" in front of it, then to the very top, then behind "Anleitungen".
    assert lc.post(f"/api/nodes/{switch}/reorder", {"before": netzwerk, "parent": area}, format="json").status_code == 200
    assert order(area) == ["Anleitungen", "Switch", "Netzwerk"] and order(netzwerk) == ["Seite"]
    assert lc.post(f"/api/nodes/{switch}/reorder", {"first": True, "parent": area}, format="json").status_code == 200
    assert order(area) == ["Switch", "Anleitungen", "Netzwerk"]
    assert lc.post(f"/api/nodes/{page}/reorder", {"before": None, "parent": anleitungen}, format="json").status_code == 200
    assert order(anleitungen) == ["Seite"] and order(netzwerk) == []
    assert lc.post(f"/api/nodes/{switch}/reorder", {"before": None, "parent": area}, format="json").status_code == 200  # same folder as before: plain reorder
    assert order(area) == ["Anleitungen", "Netzwerk", "Switch"]
    # Not into itself or its own subtree, not into a folder without write right, not before a foreign node.
    assert lc.post(f"/api/nodes/{netzwerk}/reorder", {"before": None, "parent": netzwerk}, format="json").status_code == 400
    sub = create(lc, "folder", "Unter", netzwerk)
    assert lc.post(f"/api/nodes/{netzwerk}/reorder", {"before": None, "parent": sub}, format="json").status_code == 400
    assert lc.post(f"/api/nodes/{switch}/reorder", {"before": anleitungen, "parent": netzwerk}, format="json").status_code == 400
    other = create(admin, "area", "Fremd"); of = create(admin, "folder", "Fremdordner", other)
    assert lc.post(f"/api/nodes/{switch}/reorder", {"first": True, "parent": of}, format="json").status_code in (403, 404)
    assert pc.post(f"/api/nodes/{switch}/reorder", {"first": True, "parent": area}, format="json").status_code in (403, 404)
    from .models import AuditLog
    assert AuditLog.objects.filter(action="move", node_title="Switch").count() == 1  # moved out once; later calls stayed in the same folder


def test_owner_sees_own_private_folder_shared_with_a_team(admin, db):
    owner, oc = _member("otto"); mem, mc = _member("mia")
    team = _team(admin, "Sicht", owner, [(mem, False)])
    root = oc.get("/api/auth/me").json()["nav"]["private"]
    folder = create(oc, "folder", "Privat an Team", root)
    assert oc.put(f"/api/nodes/{folder}/shares", {"teams": [{"team": team["id"], "edit": False}], "users": []}, format="json").status_code == 200
    mine = [r for r in oc.get("/api/shares/incoming").json() if r["title"] == "Privat an Team"]
    assert len(mine) == 1 and mine[0]["from_team"] == "Du (privat)" and mine[0]["to_user"] is False
    theirs = [r for r in mc.get("/api/shares/incoming").json() if r["title"] == "Privat an Team"]
    assert len(theirs) == 1 and theirs[0]["from_team"] == "otto (privat)"


def test_internal_page_links_survive_sanitizing(admin, db):
    area = create(admin, "area", "Links")
    target, page = create(admin, "page", "Ziel", area), create(admin, "page", "Quelle", area)
    html = f'<p><a href="/n/{target}">Ziel</a> <a href="https://example.org/x">Extern</a> <a href="javascript:alert(1)">böse</a></p>'
    assert admin.put(f"/api/pages/{page}/content", {"html": html, "base_version": 1, "content": {"type": "doc", "content": []}}, format="json").status_code == 200
    stored = admin.get(f"/api/nodes/{page}").json()["content_html"]
    assert f'href="/n/{target}"' in stored and 'href="https://example.org/x"' in stored and "javascript:" not in stored


def test_idle_logout_rolling_session_and_setting(admin, db):
    from datetime import timedelta
    from django.contrib.sessions.models import Session
    from django.utils import timezone
    u, c = _member("ina")
    assert c.get("/api/auth/me").json()["idle_logout_minutes"] == 240  # default: 4 hours
    key = c.session.session_key
    assert abs(Session.objects.get(session_key=key).expire_date - timezone.now() - timedelta(hours=4)) < timedelta(minutes=2)
    # Admin only; range checked; the setting is applied to the next request of the user.
    assert c.put("/api/admin/idle-logout", {"minutes": 1}, format="json").status_code == 403
    assert admin.put("/api/admin/idle-logout", {"minutes": -1}, format="json").status_code == 400 and admin.put("/api/admin/idle-logout", {"minutes": "x"}, format="json").status_code == 400
    assert admin.put("/api/admin/idle-logout", {"minutes": 1}, format="json").json()["minutes"] == 1
    assert c.get("/api/auth/me").json()["idle_logout_minutes"] == 1
    assert abs(Session.objects.get(session_key=key).expire_date - timezone.now() - timedelta(minutes=1)) < timedelta(seconds=30)
    # Activity rolls the expiry forward; no activity: the session is gone.
    Session.objects.filter(session_key=key).update(expire_date=timezone.now() + timedelta(seconds=5))
    assert c.get("/api/auth/me").json()["authenticated"] is True
    assert Session.objects.get(session_key=key).expire_date > timezone.now() + timedelta(seconds=40)
    Session.objects.filter(session_key=key).update(expire_date=timezone.now() - timedelta(seconds=1))
    assert c.get("/api/auth/me").json()["authenticated"] is False and c.get("/api/trash").status_code in (401, 403)
    # 0 = off: the normal cookie age applies.
    assert admin.put("/api/admin/idle-logout", {"minutes": 0}, format="json").json()["minutes"] == 0
    u2, c2 = _member("ivo"); c2.get("/api/auth/me")
    from django.conf import settings
    assert Session.objects.get(session_key=c2.session.session_key).expire_date > timezone.now() + timedelta(seconds=settings.SESSION_COOKIE_AGE - 120)


def test_info_endpoint_version_and_changelog(admin, db):
    from .views import VERSION
    assert APIClient().get("/api/info").status_code in (401, 403)
    r = admin.get("/api/info").json()
    assert r["name"] == "Findus" and r["version"] == VERSION and r["license"].startswith("GNU AGPL")
    first = [l for l in r["changelog"].splitlines() if l.startswith("## [")][0]
    assert first.startswith(f"## [{VERSION}]"), first  # the newest changelog entry is the running version
    assert APIClient().get("/api/health").json()["version"] == VERSION


def test_language_setting_per_user(client, db):
    assert client.get("/api/auth/me").json()["language"] == "de"
    assert client.put("/api/auth/settings", {"language": "en"}, format="json").json()["language"] == "en"
    assert client.get("/api/auth/me").json()["language"] == "en" and client.get("/api/auth/me").json()["theme"] == "auto"
    assert client.put("/api/auth/settings", {"language": "xx"}, format="json").status_code == 400
    assert client.put("/api/auth/settings", {"theme": "dark"}, format="json").json()["language"] == "en"  # theme change keeps the language
    assert client.put("/api/auth/settings", {}, format="json").status_code == 400
    assert APIClient().put("/api/auth/settings", {"language": "en"}, format="json").status_code == 403


def test_dashboard_shortcut_folders(admin, db):
    from .models import Shortcut, ShortcutFolder
    a, ac = _member("ann"); b, bc = _member("bob")
    cat = ac.post("/api/dashboard/categories", {"name": "Server"}, format="json").json()["id"]
    other = ac.post("/api/dashboard/categories", {"name": "Medien"}, format="json").json()["id"]
    s1 = ac.post("/api/dashboard/shortcuts", {"category": cat, "name": "Proxmox", "url": "https://pve.example"}, format="json").json()["id"]
    s2 = ac.post("/api/dashboard/shortcuts", {"category": cat, "name": "NAS", "url": "https://nas.example"}, format="json").json()["id"]
    f = ac.post("/api/dashboard/folders", {"category": cat, "name": "Netz"}, format="json")
    assert f.status_code == 201; f = f.json()["id"]
    assert bc.post("/api/dashboard/folders", {"category": cat, "name": "x"}, format="json").status_code == 404  # not their category
    assert ac.post("/api/dashboard/folders", {"category": cat, "name": " "}, format="json").status_code == 400
    # Put a shortcut into the folder (PATCH and the drag & drop order call).
    assert ac.patch(f"/api/dashboard/shortcuts/{s1}", {"folder": f}, format="json").status_code == 200
    d = ac.get("/api/dashboard").json()["categories"]
    mine = [c for c in d if c["id"] == cat][0]
    assert [x["name"] for x in mine["folders"]] == ["Netz"] and {x["name"]: x["folder"] for x in mine["shortcuts"]} == {"Proxmox": f, "NAS": None}
    assert ac.put("/api/dashboard/order", {"folder_shortcuts": {str(f): [s2, s1]}, "shortcuts": {str(cat): []}}, format="json").status_code == 200
    assert [s.name for s in ShortcutFolder.objects.get(pk=f).shortcuts.order_by("position")] == ["NAS", "Proxmox"]
    assert ac.put("/api/dashboard/order", {"shortcuts": {str(cat): [s1, s2]}}, format="json").status_code == 200  # back to loose
    assert Shortcut.objects.get(pk=s1).folder_id is None
    # A folder of another category is refused; moving to another category loosens the folder; others cannot touch it.
    f2 = ac.post("/api/dashboard/folders", {"category": other, "name": "Filme"}, format="json").json()["id"]
    assert ac.patch(f"/api/dashboard/shortcuts/{s1}", {"folder": f2}, format="json").status_code == 400
    assert ac.patch(f"/api/dashboard/shortcuts/{s1}", {"folder": f}, format="json").status_code == 200
    assert ac.patch(f"/api/dashboard/shortcuts/{s1}", {"category": other}, format="json").status_code == 200 and Shortcut.objects.get(pk=s1).folder_id is None
    assert bc.patch(f"/api/dashboard/folders/{f}", {"name": "x"}, format="json").status_code == 404 and bc.delete(f"/api/dashboard/folders/{f}").status_code == 404
    assert ac.patch(f"/api/dashboard/folders/{f}", {"name": "Netzwerk", "icon": "🌐"}, format="json").status_code == 200
    # Folder order, and deleting a folder keeps its shortcuts.
    f3 = ac.post("/api/dashboard/folders", {"category": cat, "name": "Zweit"}, format="json").json()["id"]
    assert ac.put("/api/dashboard/order", {"folders": {str(cat): [f3, f]}}, format="json").status_code == 200
    assert [x["name"] for x in [c for c in ac.get("/api/dashboard").json()["categories"] if c["id"] == cat][0]["folders"]] == ["Zweit", "Netzwerk"]
    ac.patch(f"/api/dashboard/shortcuts/{s2}", {"folder": f}, format="json")
    assert ac.delete(f"/api/dashboard/folders/{f}").status_code == 204 and Shortcut.objects.get(pk=s2).folder_id is None
    # Team categories: only the leader edits the folders; members only see them.
    lead, lc = _member("lea"); team = _team(admin, "Netz2", lead, [(b, False)])
    tc = lc.post("/api/dashboard/categories", {"name": "Team", "team": team["id"]}, format="json").json()["id"]
    tf = lc.post("/api/dashboard/folders", {"category": tc, "name": "Intern"}, format="json")
    assert tf.status_code == 201 and bc.post("/api/dashboard/folders", {"category": tc, "name": "x"}, format="json").status_code == 404
    assert [x["name"] for x in [c for c in bc.get("/api/dashboard").json()["categories"] if c["id"] == tc][0]["folders"]] == ["Intern"]


def test_dashboard_nested_shortcut_folders(db):
    from .models import Shortcut, ShortcutFolder
    a, ac = _member("ann"); b, bc = _member("bob")
    cat = ac.post("/api/dashboard/categories", {"name": "Server"}, format="json").json()["id"]
    mk = lambda **kw: ac.post("/api/dashboard/folders", {"category": cat, **kw}, format="json")
    f1 = mk(name="Netz").json()["id"]
    f2 = mk(name="Switche", parent=f1).json()["id"]
    f3 = mk(name="Access", parent=f2).json()["id"]
    r = mk(name="Zu tief", parent=f3)
    assert r.status_code == 400 and "Ebenen" in str(r.json())  # 3 levels at most
    sc = ac.post("/api/dashboard/shortcuts", {"category": cat, "name": "SW1", "url": "http://sw1.example", "folder": f3}, format="json").json()["id"]
    folders = {f["name"]: f["parent"] for f in [c for c in ac.get("/api/dashboard").json()["categories"] if c["id"] == cat][0]["folders"]}
    assert folders == {"Netz": None, "Switche": f1, "Access": f2}
    # Moves: not into itself or its own subtree, depth is checked for the whole subtree, other categories refused.
    assert ac.patch(f"/api/dashboard/folders/{f1}", {"parent": f3}, format="json").status_code == 400
    assert ac.patch(f"/api/dashboard/folders/{f1}", {"parent": f1}, format="json").status_code == 400
    other = mk(name="Zweiter").json()["id"]
    assert ac.patch(f"/api/dashboard/folders/{f1}", {"parent": other}, format="json").status_code == 400  # f1 has 3 levels, other is level 1
    assert ac.patch(f"/api/dashboard/folders/{f3}", {"parent": other}, format="json").status_code == 200
    assert ac.patch(f"/api/dashboard/folders/{f3}", {"parent": None}, format="json").status_code == 200 and ShortcutFolder.objects.get(pk=f3).parent_id is None
    other_cat = ac.post("/api/dashboard/categories", {"name": "Anderes"}, format="json").json()["id"]
    foreign = ac.post("/api/dashboard/folders", {"category": other_cat, "name": "X"}, format="json").json()["id"]
    assert ac.patch(f"/api/dashboard/folders/{f2}", {"parent": foreign}, format="json").status_code == 400
    # Drag and drop result: new tree with sibling order.
    tree = [{"id": other, "parent": None}, {"id": f1, "parent": None}, {"id": f2, "parent": other}, {"id": f3, "parent": f2}]
    assert ac.put("/api/dashboard/order", {"folder_tree": {str(cat): tree}}, format="json").status_code == 200
    got = {f.name: (f.parent_id, f.position) for f in ShortcutFolder.objects.filter(category_id=cat)}
    assert got == {"Zweiter": (None, 0), "Netz": (None, 1), "Switche": (other, 0), "Access": (f2, 0)}
    # Deleting a folder moves its sub folders and shortcuts one level up.
    ac.patch(f"/api/dashboard/shortcuts/{sc}", {"folder": f2}, format="json")
    assert ac.delete(f"/api/dashboard/folders/{f2}").status_code == 204
    assert ShortcutFolder.objects.get(pk=f3).parent_id == other and Shortcut.objects.get(pk=sc).folder_id == other
    assert ac.delete(f"/api/dashboard/folders/{other}").status_code == 204
    assert ShortcutFolder.objects.get(pk=f3).parent_id is None and Shortcut.objects.get(pk=sc).folder_id is None
    # Others cannot touch them.
    assert bc.post("/api/dashboard/folders", {"category": cat, "name": "x", "parent": f1}, format="json").status_code == 404
    assert bc.patch(f"/api/dashboard/folders/{f1}", {"parent": None}, format="json").status_code == 404


def test_theme_color_wiki_view_and_tree_details(admin, db):
    from .models import UserSettings
    u, c = _member("ola")
    assert c.get("/api/auth/me").json()["wiki_view"] == "tree"
    assert c.put("/api/auth/settings", {"theme": "dark"}, format="json").json()["theme"] == "dark"
    assert c.put("/api/auth/settings", {"theme": "color"}, format="json").status_code == 400  # the blue theme was dropped again
    r = c.put("/api/auth/settings", {"wiki_view": "classic"}, format="json").json()
    assert r["wiki_view"] == "classic" and r["theme"] == "dark"  # one setting does not reset the other
    assert c.put("/api/auth/settings", {"wiki_view": "grid"}, format="json").status_code == 400
    assert c.put("/api/auth/settings", {"theme": "neon"}, format="json").status_code == 400
    assert c.put("/api/auth/settings", {"language": "en"}, format="json").json()["wiki_view"] == "classic"
    # Explorer listing: details on request only.
    team = _team(admin, "Expl", u)
    f = create(c, "folder", "Ordner", team["area"]); p = create(c, "page", "Seite", f)
    plain = c.get(f"/api/tree?parent={f}").json()[0]
    det = c.get(f"/api/tree?parent={f}&details=1").json()[0]
    assert "updated_at" not in plain and det["updated_by"] == "ola" and det["updated_at"] and det["size"] is None and det["writable"] is True


def test_empty_paragraphs_survive_saving(admin, db):
    area = create(admin, "area", "Leer")
    page = create(admin, "page", "Abstand", area)
    html = "<p>Oben</p><p></p><p></p><p>Unten</p>"
    assert admin.put(f"/api/pages/{page}/content", {"html": html, "base_version": 1, "content": {"type": "doc", "content": []}}, format="json").status_code == 200
    assert admin.get(f"/api/nodes/{page}").json()["content_html"].count("<p></p>") == 2  # the sanitizer keeps blank lines


def test_explorer_listing_tells_manage_right(admin, db):
    lead, lc = _member("lia"); mem, mc = _member("max")
    team = _team(admin, "Rechte2", lead, [(mem, True)])
    f = create(lc, "folder", "Ordner", team["area"])
    rows = lambda cl: cl.get(f"/api/tree?parent={team['area']}&details=1").json()
    assert "can_manage" not in rows(admin)[0]  # rights are set in Verwaltung (admins, team leaders), the listing no longer carries the flag
    assert rows(mc)[0]["writable"] is True


def test_receivers_never_delete_but_can_leave_the_share(admin, db):
    from .models import UserShare, NodePermission
    owner, oc = _member("olli"); rec, rc = _member("rex"); lead, lc = _member("lena")
    t_owner = _team(admin, "Besitz", owner); t_rec = _team(admin, "Empfang", lead, [(rec, True)])
    folder = create(oc, "folder", "Geteilt", t_owner["area"]); sub = create(oc, "folder", "Unter", folder); page = create(oc, "page", "Seite", sub)
    # team share (edit): the receiving team's writer can edit, never delete
    assert oc.put(f"/api/nodes/{folder}/shares", {"teams": [{"team": t_rec["id"], "edit": True}], "users": []}, format="json").status_code == 200
    assert rc.patch(f"/api/nodes/{page}", {"title": "Neu"}, format="json").status_code == 200
    for n in (page, sub, folder):
        assert rc.delete(f"/api/nodes/{n}").status_code == 403, n
        assert lc.delete(f"/api/nodes/{n}").status_code == 403, n  # not even the receiving team's leader
    assert rc.get(f"/api/tree?parent={folder}").json()[0]["received"] is True and oc.get(f"/api/tree?parent={folder}").json()[0]["received"] is False
    # leaving: members cannot, the leader can; the content stays with the owner
    inc = {r["title"]: r for r in rc.get("/api/shares/incoming").json()}["Geteilt"]; assert inc["can_leave"] is False
    assert rc.post(f"/api/shares/{folder}/leave").status_code == 403
    assert lc.get("/api/shares/incoming").json()[0]["can_leave"] is True
    assert lc.post(f"/api/shares/{page}/leave").status_code == 400  # only the shared folder itself
    assert lc.post(f"/api/shares/{folder}/leave").json()["removed"] >= 1
    assert rc.get("/api/shares/incoming").json() == [] and rc.get(f"/api/nodes/{folder}").status_code == 404
    assert oc.get(f"/api/nodes/{page}").status_code == 200 and oc.delete(f"/api/nodes/{page}").status_code == 204  # the owner keeps everything and may delete
    # user share
    folder2 = create(oc, "folder", "Nur fuer Rex", t_owner["area"])
    priv = oc.get("/api/auth/me").json()["nav"]["private"]
    pf = create(oc, "folder", "Privat geteilt", priv); pp = create(oc, "page", "P", pf)
    assert oc.put(f"/api/nodes/{pf}/shares", {"teams": [], "users": [{"user": rec.id, "edit": True}]}, format="json").status_code == 200
    assert rc.delete(f"/api/nodes/{pp}").status_code == 403 and rc.delete(f"/api/nodes/{pf}").status_code == 403
    assert rc.post(f"/api/shares/{pf}/leave").status_code == 200 and rc.get(f"/api/nodes/{pf}").status_code == 404 and oc.get(f"/api/nodes/{pp}").status_code == 200


def test_folder_export_contains_pages_as_pdf(admin, db, monkeypatch):
    import io, zipfile
    from . import export
    area = create(admin, "area", "Doku2")
    f = create(admin, "folder", "Netz", area); create(admin, "page", "Anleitung", f)
    _file_up(admin, f, "plan.txt", b"AAA")
    monkeypatch.setattr(export, "to_pdf", lambda html, title: b"%PDF-1.4 " + title.encode())
    r = admin.get(f"/api/nodes/{area}/export-originals")
    z = zipfile.ZipFile(io.BytesIO(b"".join(r.streaming_content)))
    assert sorted(z.namelist()) == ["Doku2/Netz/Anleitung.pdf", "Doku2/Netz/plan.txt"] and z.read("Doku2/Netz/Anleitung.pdf").startswith(b"%PDF")
    # A failing converter does not lose the page: it comes as HTML.
    def broken(html, title):
        raise RuntimeError("OnlyOffice down")
    monkeypatch.setattr(export, "to_pdf", broken)
    z2 = zipfile.ZipFile(io.BytesIO(b"".join(admin.get(f"/api/nodes/{area}/export-originals").streaming_content)))
    assert "Doku2/Netz/Anleitung.html" in z2.namelist()
    # Only what the exporter may read: a reader without rights on a draft folder never gets it.
    lead, lc = _member("exa"); team = _team(admin, "Export Team", lead)
    tf = create(lc, "folder", "Intern", team["area"]); create(lc, "page", "Geheim", tf)
    outsider, oc = _member("outi")
    assert oc.get(f"/api/nodes/{team['area']}/export-originals").status_code == 404


def test_share_single_pages_and_files_with_teams_and_users(admin, db):
    owner, oc = _member("sven"); lead, lc = _member("lutz"); solo, sc = _member("solo")  # solo is in no team at all
    t1, t2 = _team(admin, "Gibt", owner), _team(admin, "Nimmt", lead)
    page = create(oc, "page", "Handout", t1["area"]); f = _file_up(oc, t1["area"], "regeln.txt", b"x").json()["id"]
    oc.put(f"/api/pages/{page}/content", {"html": "<p>Hallo</p>", "base_version": 1, "content": {"type": "doc", "content": []}}, format="json")
    assert sc.get(f"/api/nodes/{page}").status_code == 404 and lc.get(f"/api/nodes/{page}").status_code == 404
    # a single page to a team and a single file to a user, from a team area
    assert oc.put(f"/api/nodes/{page}/shares", {"teams": [{"team": t2["id"], "edit": False}], "users": [{"user": solo.id, "edit": False}]}, format="json").status_code == 200
    assert oc.put(f"/api/nodes/{f}/shares", {"teams": [], "users": [{"user": solo.id, "edit": False}]}, format="json").status_code == 200
    assert lc.get(f"/api/nodes/{page}").status_code == 200 and sc.get(f"/api/nodes/{page}").status_code == 200 and sc.get(f"/api/nodes/{f}").status_code == 200
    assert sc.get(f"/api/nodes/{t1['area']}").status_code == 404  # only the shared items, not the area around them
    inc = {r["title"]: r for r in sc.get("/api/shares/incoming").json()}
    assert set(inc) == {"Handout", "regeln.txt"} and inc["Handout"]["kind"] == "page" and inc["Handout"]["from_team"] == "Gibt" and inc["Handout"]["to_user"] is True
    assert {r["title"] for r in lc.get("/api/shares/incoming").json()} == {"Handout"}
    # read-only: no write; receivers never delete, they remove the share
    assert sc.patch(f"/api/nodes/{page}", {"title": "X"}, format="json").status_code == 403
    assert sc.delete(f"/api/nodes/{page}").status_code == 403 and lc.delete(f"/api/nodes/{page}").status_code == 403
    assert sc.post(f"/api/shares/{page}/leave").status_code == 200 and sc.get(f"/api/nodes/{page}").status_code == 404
    assert oc.get(f"/api/nodes/{page}").status_code == 200  # the owner still has it
    # edit right for a single user; who may share: not the receiver
    assert oc.put(f"/api/nodes/{page}/shares", {"teams": [], "users": [{"user": solo.id, "edit": True}]}, format="json").status_code == 200
    assert sc.patch(f"/api/nodes/{page}", {"title": "Von Solo"}, format="json").status_code == 200
    assert sc.put(f"/api/nodes/{page}/shares", {"teams": [], "users": []}, format="json").status_code in (403, 404)
    assert oc.delete(f"/api/nodes/{page}").status_code == 204


def test_expensive_endpoints_are_rate_limited_per_user(admin, db, settings):
    """Search, export and the folder-ZIP export share one generous per-account limit, so a script cannot loop one of them to
    run the server out of resources; normal use (a handful of calls) is unaffected."""
    from rest_framework.throttling import SimpleRateThrottle
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {**settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], "expensive": "3/min"}}
    SimpleRateThrottle.THROTTLE_RATES = settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
    from django.core.cache import cache
    cache.clear()
    area = create(admin, "area", "Last")
    codes = [admin.get(f"/api/search?q=x").status_code for _ in range(5)]
    assert codes[:3] == [200, 200, 200] and 429 in codes[3:], codes
    # a different signed-in user has their own, unaffected budget
    other, oc = _member("tilo")
    assert oc.get("/api/search?q=x").status_code == 200
    cache.clear()


def test_xff_header_from_the_client_is_never_trusted_for_the_login_lock(db):
    """Only X-Real-IP (set by Caddy, unreachable from the outside: core/audit.py:client_ip) counts for the per-address
    brute-force lock; a client sending its own X-Forwarded-For must not be able to look like a different address each try."""
    from .throttle import LIMITS
    c = APIClient()
    for i in range(LIMITS["ip"]):
        assert c.post("/api/auth/login", {"username": f"spoof{i}", "password": "x"}, format="json",
                      HTTP_X_REAL_IP="198.51.100.50", HTTP_X_FORWARDED_FOR=f"10.0.0.{i}").status_code == 400
    assert c.post("/api/auth/login", {"username": "spoof-new", "password": "x"}, format="json",
                  HTTP_X_REAL_IP="198.51.100.50", HTTP_X_FORWARDED_FOR="10.0.0.99").status_code == 429


# --- case-insensitive usernames (0.9.10) ---
@pytest.mark.django_db
def test_login_username_case_insensitive():
    User.objects.create_user("Philipp", password="pw-Strong-1!")
    c = APIClient()
    for n in ("Philipp", "philipp", "PHILIPP", " philipp "):
        r = APIClient().post("/api/auth/login", {"username": n, "password": "pw-Strong-1!"}, format="json")
        assert r.status_code == 200, n
        assert r.json()["username"] == "Philipp"
    assert c.post("/api/auth/login", {"username": "philipp", "password": "wrong"}, format="json").status_code == 400
    assert c.post("/api/auth/login", {"username": "nobody", "password": "x"}, format="json").status_code == 400


@pytest.mark.django_db
def test_new_account_refused_when_other_spelling_exists():
    from django.core.exceptions import ValidationError
    User.objects.create_user("Anna", password="x")
    with pytest.raises(ValidationError):
        User.objects.create_user("anna", password="x")
    b = User.objects.create_user("Berta", password="x")
    b.username = "ANNA"
    with pytest.raises(ValidationError):
        b.save()
    b.username = "BERTA"  # only case changed on itself is fine
    b.save()
    admin = User.objects.create_superuser("Root", "", "pw")
    r = APIClient()
    r.force_authenticate(admin)
    resp = r.post("/api/admin/users", {"username": "aNNa", "password": "Sehr-Lang-Pw-1!"}, format="json")
    assert resp.status_code == 400


@pytest.mark.django_db
def test_legacy_collision_needs_exact_spelling_and_command_reports():
    from io import StringIO
    from django.core.management import call_command
    from django.db.models.signals import pre_save
    from core import auth_backend
    pre_save.disconnect(dispatch_uid="findus_username_ci", sender=User)
    try:
        User.objects.create_user("Tom", password="pw1")
        User.objects.create_user("tom", password="pw2")
    finally:
        auth_backend.connect()
    assert APIClient().post("/api/auth/login", {"username": "TOM", "password": "pw1"}, format="json").status_code == 400
    assert APIClient().post("/api/auth/login", {"username": "tom", "password": "pw2"}, format="json").status_code == 200
    out = StringIO()
    with pytest.raises(SystemExit):
        call_command("check_username_collisions", stdout=out)
    assert "Collision" in out.getvalue() and "'Tom'" in out.getvalue() and "'tom'" in out.getvalue()
    User.objects.filter(username="tom").update(username="tom2")
    out = StringIO()
    call_command("check_username_collisions", stdout=out)
    assert "No username collisions" in out.getvalue()


# --- password audit (0.9.11) ---
def _pw_entries():
    from .models import AuditLog
    return list(AuditLog.objects.filter(action="password").order_by("id"))


@pytest.mark.django_db
def test_password_audit_self_forced_failed_and_no_secret():
    from .models import UserSettings
    u = User.objects.create_user("pwu", password="Alt-Passwort-1!")
    assert _pw_entries() == [] or _pw_entries()[0].details["art"] == "cli"  # creation through the ORM counts as System/CLI
    from .models import AuditLog
    AuditLog.objects.all().delete()
    c = APIClient(); c.force_authenticate(u)
    r = c.post("/api/auth/password", {"old": "falsch", "new": "Neu-Passwort-2!", "new2": "Neu-Passwort-2!"}, format="json")
    assert r.status_code == 400
    r = c.post("/api/auth/password", {"old": "Alt-Passwort-1!", "new": "Neu-Passwort-2!", "new2": "Neu-Passwort-2!"}, format="json")
    assert r.status_code == 200
    UserSettings.objects.update_or_create(user=u, defaults={"must_change_password": True})
    r = c.post("/api/auth/password", {"old": "Neu-Passwort-2!", "new": "Dritt-Passwort-3!", "new2": "Dritt-Passwort-3!"}, format="json")
    assert r.status_code == 200
    e = _pw_entries()
    assert [(x.details["art"], x.username, x.details["ziel"]) for x in e] == [("fehlversuch", "pwu", "pwu"), ("selbst", "pwu", "pwu"), ("erzwungen", "pwu", "pwu")]
    blob = " ".join(str(x.details) + x.username for x in e)
    for secret in ("falsch", "Alt-Passwort", "Neu-Passwort", "Dritt-Passwort", "pbkdf2"):
        assert secret not in blob


@pytest.mark.django_db
def test_password_audit_admin_set_and_cli_and_login_upgrade_silent():
    from io import StringIO
    from django.core.management import call_command
    from .models import AuditLog
    admin = User.objects.create_superuser("Root", "", "pw")
    target = User.objects.create_user("zed", password="Start-Passwort-1!")
    AuditLog.objects.all().delete()
    c = APIClient(); c.force_authenticate(admin)
    assert c.patch(f"/api/admin/users/{target.pk}", {"password": "Von-Admin-Pw-4!"}, format="json").status_code == 200
    assert c.patch(f"/api/admin/users/{target.pk}", {"first_name": "Zed"}, format="json").status_code == 200  # no password, no entry
    e = _pw_entries()
    assert [(x.details["art"], x.username, x.details["ziel"]) for x in e] == [("admin", "Root", "zed")]
    # login (incl. Django's silent hash upgrade) is not a password event
    assert APIClient().post("/api/auth/login", {"username": "zed", "password": "Von-Admin-Pw-4!"}, format="json").status_code == 200
    assert len(_pw_entries()) == 1
    # command line
    t = User.objects.get(pk=target.pk)
    t.set_password("Cli-Passwort-5!")
    t.save()
    last = _pw_entries()[-1]
    assert (last.details["art"], last.username, last.user_id, last.details["ziel"]) == ("cli", "System/CLI", None, "zed")
    # unrelated save does not log
    t.first_name = "Z"; t.save()
    assert len(_pw_entries()) == 2
    # visible through the admin audit API only for admins
    r = c.get("/api/audit?action=password")
    assert r.status_code == 200 and r.json()["total"] == 2
    plain = User.objects.create_user("plain", password="x-Plain-pw-9!")
    p = APIClient(); p.force_authenticate(plain)
    assert p.get("/api/audit?action=password").status_code == 403 or p.get("/api/audit?action=password").json()["total"] == 0


# --- folder rights only for admins and team leaders (0.9.12) ---
@pytest.mark.django_db
def test_folder_rights_only_admin_and_team_leader():
    from .models import Team, TeamMember, NodePermission
    from . import teams as teams_mod
    admin = User.objects.create_superuser("Chef", "", "pw")
    lead, mem, other, manager = (User.objects.create_user(n, password="x-test-pass-1") for n in ("lead", "mem", "other", "mgr"))
    t = Team.objects.create(name="Alpha")
    TeamMember.objects.create(team=t, user=lead, is_leader=True, can_write=True)
    TeamMember.objects.create(team=t, user=mem, can_write=True)
    teams_mod.sync(t)
    ac = APIClient(); ac.force_authenticate(admin)
    folder = create(ac, "folder", "Ordner", t.area_id)
    grp = Group.objects.filter(name__startswith="Team Alpha").first()
    # a user holding R (can_manage) on the folder is no longer enough
    g2 = Group.objects.create(name="Verwalter"); g2.user_set.add(manager)
    NodePermission.objects.create(node_id=t.area_id, group=g2, can_read=True, can_write=True, can_manage=True)
    clients = {}
    for u in (lead, mem, other, manager):
        c = APIClient(); c.force_authenticate(u); clients[u.username] = c
    body = {"rows": [{"group": grp.id, "can_read": True, "can_write": True, "can_publish": False, "can_manage": False}]}
    assert clients["lead"].get(f"/api/nodes/{folder}/permissions").status_code == 200
    assert clients["lead"].put(f"/api/nodes/{folder}/permissions", body, format="json").status_code == 200
    for n in ("mem", "mgr"):
        assert clients[n].get(f"/api/nodes/{folder}/permissions").status_code == 403, n
        assert clients[n].put(f"/api/nodes/{folder}/permissions", body, format="json").status_code == 403, n
    assert clients["other"].get(f"/api/nodes/{folder}/permissions").status_code in (403, 404)
    assert ac.put(f"/api/nodes/{folder}/permissions", body, format="json").status_code == 200
    # the Verwaltung list: leader sees only own team, admin sees all wiki areas, members nothing
    assert [r["name"] for r in clients["lead"].get("/api/admin/rights-roots").json()] == ["Alpha"]
    assert any(r["name"] == "Alpha" for r in ac.get("/api/admin/rights-roots").json())
    assert clients["mem"].get("/api/admin/rights-roots").status_code == 403


# --- mind maps ("Karten", 0.9.12) ---------------------------------------------------------------------------------
def _mm(**extra):
    root = {"id": "r", "title": "Server", "children": [
        {"id": "a", "title": "Proxmox", "side": "r", "color": "orange", "icon": "server", "link": {"type": "web", "url": "https://pve.example.lan:8006"},
         "children": [{"id": "b", "title": "pve1", "children": []}]},
        {"id": "c", "title": "VMware", "side": "l", "children": []}]}
    return {"root": root, "cross": [{"from": "b", "to": "c", "label": "siehe auch"}], **extra}


def test_mindmap_create_save_history_and_search(admin, db):
    area = create(admin, "area", "IT")
    folder = create(admin, "folder", "Doku", area)
    page = create(admin, "page", "Findus Betrieb", folder)
    m = create(admin, "map", "Server", folder)
    assert admin.get(f"/api/nodes/{m}").json()["kind"] == "map"
    content = _mm()
    content["root"]["children"][0]["children"][0]["link"] = {"type": "page", "target": page}
    r = admin.put(f"/api/pages/{m}/content", {"content": content, "base_version": 1}, format="json")
    assert r.status_code == 200, r.content
    saved = admin.get(f"/api/nodes/{m}").json()["content"]
    assert saved["root"]["children"][0]["link"] == {"type": "web", "url": "https://pve.example.lan:8006"}
    assert saved["cross"] == [{"from": "b", "to": "c", "label": "siehe auch"}]
    assert [(h["id"], h["kind"]) for h in admin.get("/api/search", {"q": "pve1"}).json()] == [(m, "map")]
    assert [h["id"] for h in admin.get("/api/search", {"q": "pve.example.lan"}).json()] == [m]
    rev = admin.get(f"/api/nodes/{m}/history").json()[0]["id"]
    assert admin.post(f"/api/nodes/{m}/history/{rev}/restore").status_code == 200
    assert admin.post("/api/nodes", {"kind": "map", "title": "Oben"}, format="json").status_code in (400, 403, 404)  # maps live in a folder or area
    assert admin.post("/api/nodes", {"kind": "link", "title": "x", "parent": folder}, format="json").status_code == 400  # network shortcuts are gone
    assert admin.post("/api/nodes", {"kind": "folder", "title": "x", "space": "karte"}, format="json").status_code == 400


@pytest.mark.parametrize("bad", [
    lambda c: c.update(root="x"),
    lambda c: c["root"].update(id=""),
    lambda c: c["root"]["children"][1].update(id="a"),  # duplicate id
    lambda c: c["root"]["children"][0]["link"].update(url="javascript:alert(1)"),
    lambda c: c["root"]["children"][0]["link"].update(url="ftp://x"),
    lambda c: c["root"]["children"][0]["link"].update(url="https://a b"),
    lambda c: c["root"]["children"][0].update(link={"type": "exec", "url": "x"}),
    lambda c: c["root"]["children"][0].update(link={"type": "page", "target": "not-a-uuid"}),
    lambda c: c["root"]["children"][0].update(color="pink"),
    lambda c: c["root"]["children"][0].update(icon="<script>"),
    lambda c: c["cross"].append({"from": "a", "to": "zzz"}),
    lambda c: c["cross"].append({"from": "a", "to": "a"}),
])
def test_mindmap_content_is_validated(admin, db, bad):
    m = create(admin, "map", "K", create(admin, "area", "IT"))
    c = _mm(); bad(c)
    assert admin.put(f"/api/pages/{m}/content", {"content": c, "base_version": 1}, format="json").status_code == 400


def test_mindmap_limits(admin, db):
    m = create(admin, "map", "K", create(admin, "area", "IT"))
    wide = {"root": {"id": "r", "title": "x", "children": [{"id": f"n{i}", "title": "k", "children": []} for i in range(1600)]}, "cross": []}
    assert admin.put(f"/api/pages/{m}/content", {"content": wide, "base_version": 1}, format="json").status_code == 400
    deep = {"id": "d0", "title": "x", "children": []}
    cur = deep
    for i in range(1, 40):
        nxt = {"id": f"d{i}", "title": "x", "children": []}; cur["children"].append(nxt); cur = nxt
    assert admin.put(f"/api/pages/{m}/content", {"content": {"root": deep, "cross": []}, "base_version": 1}, format="json").status_code == 400
    t = {"root": {"id": "r", "title": "t" * 500, "children": []}, "cross": []}
    assert admin.put(f"/api/pages/{m}/content", {"content": t, "base_version": 1}, format="json").status_code == 200
    assert len(admin.get(f"/api/nodes/{m}").json()["content"]["root"]["title"]) == 200


def test_mindmap_rights_follow_the_folder(admin, db):
    lead, lc = _member("mia"); plain, pc = _member("pit")
    t = _team(admin, "Karten", lead)
    m = create(lc, "map", "Teamkarte", t["area"])
    assert lc.put(f"/api/pages/{m}/content", {"content": _mm(), "base_version": 1}, format="json").status_code == 200
    assert pc.get(f"/api/nodes/{m}").status_code == 404
    assert pc.put(f"/api/pages/{m}/content", {"content": _mm(), "base_version": 2}, format="json").status_code in (403, 404)


def test_network_data_migration_deletes_everything_and_is_irreversible(admin, db):
    import importlib
    from django.apps import apps
    from django.db import connection
    from .models import Node, Team
    mig = importlib.import_module("core.migrations.0038_delete_network_data_irreversible")
    area = create(admin, "area", "IT")
    keep = create(admin, "map", "Neue Karte", area)
    # an old network tree as the pre-0.9.12 system had it: raw rows with the retired space and kinds
    old = Node.objects.create(kind="area", space="karte", title="Altes Netz", created_by=None)
    sub = Node.objects.create(kind="folder", space="karte", title="Keller", parent=old)
    Node.objects.create(kind="map", space="karte", title="Rack", parent=sub)
    Node.objects.create(kind="link", space="karte", title="Verknüpfung", parent=sub)
    t = Team.objects.create(name="Alt", disabled_features=["tasks", "network"])
    mig.delete_network_data(apps, connection.schema_editor() if False else None)
    assert not Node.objects.filter(space="karte").exists() and not Node.objects.filter(kind="link").exists()
    assert Node.objects.filter(pk=keep).exists() and Node.objects.filter(pk=area).exists()  # wiki content is untouched
    t.refresh_from_db()
    assert t.disabled_features == ["tasks"]
    # no reverse operation: rolling back is refused
    from django.db.migrations.operations.special import RunPython
    op = [o for o in mig.Migration.operations if isinstance(o, RunPython)][0]
    assert op.reversible is False


# --- map import / export (0.9.13) ---------------------------------------------------------------------------------
def _upload_map(c, folder, name, data):
    from django.core.cache import cache
    from django.core.files.uploadedfile import SimpleUploadedFile
    cache.clear()  # the shared "expensive" rate limit must not make unrelated tests flaky
    return c.post(f"/api/nodes/{folder}/import-map", {"file": SimpleUploadedFile(name, data)}, format="multipart")


def _zipb(**members):
    import io, zipfile
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in members.items():
            z.writestr(n.replace("__", "."), d)
    return b.getvalue()


MM = b"""<map version="1.0.1"><node ID="ID_1" TEXT="Server"><node ID="ID_2" TEXT="Proxmox" LINK="https://pve.example.lan:8006" COLOR="#ff6600" POSITION="left"><icon BUILTIN="password"/>
<node ID="ID_3" TEXT="pve1" FOLDED="true"><node TEXT="VM 104"/></node></node>
<node ID="ID_4" TEXT="Datei" LINK="file:///c:/doku.doc"/><node ID="ID_5" TEXT="Mail" LINK="mailto:a@example.org"><arrowlink DESTINATION="ID_2"/></node>
<node ID="ID_6" TEXT="Skript" LINK="javascript:alert(1)"/></node></map>"""


def _check_mm_like(r, title="Server"):
    assert r.status_code == 201, r.content
    d = r.json()
    root = d["node"]["content"]["root"]
    return d, root


def test_import_freemind(admin, db):
    folder = create(admin, "folder", "F", create(admin, "area", "IT"))
    r = _upload_map(admin, folder, "server.mm", MM)
    d, root = _check_mm_like(r)
    assert d["node"]["title"] == "Server" and d["node"]["kind"] == "map"
    kids = {k["title"]: k for k in root["children"]}
    assert kids["Proxmox"]["link"] == {"type": "web", "url": "https://pve.example.lan:8006"} and kids["Proxmox"]["color"] == "orange" and kids["Proxmox"]["icon"] == "lock"
    assert kids["Proxmox"]["side"] == "l" and kids["Proxmox"]["children"][0]["collapsed"] is True
    assert "link" not in kids["Datei"] and "link" not in kids["Mail"] and "link" not in kids["Skript"]  # only http(s) links survive
    assert d["node"]["content"]["cross"] == [{"from": kids["Mail"]["id"], "to": kids["Proxmox"]["id"], "label": "siehe auch"}]
    notes = " ".join(d["notes"])
    assert "Datei-Links" in notes and "E-Mail-Links" in notes and "anderen Formaten" in notes
    assert admin.get(f"/api/nodes/{d['node']['id']}/history").json()[0]["comment"].startswith("Import:")


def test_import_xmind_json_and_legacy_xml_and_mindmanager(admin, db):
    folder = create(admin, "folder", "F", create(admin, "area", "IT"))
    zen = [{"rootTopic": {"id": "t0", "title": "Netz", "children": {"attached": [
        {"id": "t1", "title": "VLAN 10", "href": "https://sw.example.lan", "markers": [{"markerId": "mail"}], "branch": "folded", "children": {"attached": [{"id": "t2", "title": "Server"}]}},
        {"id": "t3", "title": "VLAN 20", "href": "file:///x"}]}}, "relationships": [{"end1Id": "t2", "end2Id": "t3", "title": "Route"}]}]
    import json
    d, root = _check_mm_like(_upload_map(admin, folder, "netz.xmind", _zipb(content__json=json.dumps(zen))))
    kids = {k["title"]: k for k in root["children"]}
    assert kids["VLAN 10"]["link"]["url"] == "https://sw.example.lan" and kids["VLAN 10"]["icon"] == "mail" and kids["VLAN 10"]["collapsed"] and "link" not in kids["VLAN 20"]
    assert d["node"]["content"]["cross"][0]["label"] == "Route"
    legacy = b"""<?xml version="1.0"?><xmap-content xmlns="urn:xmind:xmap:xmlns:content:2.0" xmlns:xlink="http://www.w3.org/1999/xlink"><sheet id="s"><topic id="a"><title>Alt</title>
      <children><topics type="attached"><topic id="b" xlink:href="https://alt.example.lan"><title>Kind</title></topic><topic id="c"><title>Zwei</title></topic></topics></children></topic>
      <relationships><relationship end1="b" end2="c"><title>x</title></relationship></relationships></sheet></xmap-content>"""
    d, root = _check_mm_like(_upload_map(admin, folder, "alt.xmind", _zipb(content__xml=legacy)))
    assert root["title"] == "Alt" and root["children"][0]["link"]["url"] == "https://alt.example.lan" and len(d["node"]["content"]["cross"]) == 1
    mm = b"""<?xml version="1.0"?><ap:Map xmlns:ap="http://schemas.mindjet.com/MindManager/Application/2003"><ap:OneTopic><ap:Topic OId="o1"><ap:Text PlainText="Basis"/>
      <ap:SubTopics><ap:Topic OId="o2"><ap:Text PlainText="Plattform"/><ap:Hyperlink Url="https://p.example.lan"/></ap:Topic><ap:Topic OId="o3"><ap:Text PlainText="Storage"/></ap:Topic></ap:SubTopics></ap:Topic></ap:OneTopic></ap:Map>"""
    d, root = _check_mm_like(_upload_map(admin, folder, "basis.mmap", _zipb(Document__xml=mm)))
    assert root["title"] == "Basis" and [k["title"] for k in root["children"]] == ["Plattform", "Storage"] and root["children"][0]["link"]["url"] == "https://p.example.lan"
    assert {k["side"] for k in root["children"]} == {"l", "r"}  # no side hints: balanced


def test_import_export_findus_json_roundtrip_and_missing_links(admin, db):
    area = create(admin, "area", "IT")
    folder = create(admin, "folder", "F", area)
    page = create(admin, "page", "Seite", folder)
    m = create(admin, "map", "Original", folder)
    content = _mm(); content["root"]["children"][0]["children"][0]["link"] = {"type": "page", "target": page, "title": "Seite"}
    content["root"]["children"][1]["link"] = {"type": "page", "target": "11111111-2222-3333-4444-555555555555", "title": "Weg"}
    content["root"]["children"][0]["collapsed"] = True
    assert admin.put(f"/api/pages/{m}/content", {"content": content, "base_version": 1}, format="json").status_code == 200
    r = admin.get(f"/api/nodes/{m}/export-map")
    assert r.status_code == 200 and "attachment" in r["Content-Disposition"] and r["Content-Disposition"].endswith('.findus-map.json"')
    body = r.content
    import json
    d = json.loads(body)
    assert d["format"] == "findus-map" and d["version"] == 1 and d["title"] == "Original" and d["root"]["children"][0]["collapsed"] is True
    other = create(admin, "folder", "Ziel", area)
    r = _upload_map(admin, other, "Original.findus-map.json", body)
    assert r.status_code == 201, r.content
    new = r.json()["node"]["content"]
    assert new["cross"] == content["cross"] and new["root"]["children"][0]["children"][0]["link"]["target"] == page and new["root"]["children"][0]["collapsed"] is True
    assert "link" not in new["root"]["children"][1] and any("interne Findus-Links" in n for n in r.json()["notes"])
    # newer format versions and foreign JSON are refused
    d["version"] = 99
    assert _upload_map(admin, other, "x.json", json.dumps(d).encode()).status_code == 400
    assert _upload_map(admin, other, "x.json", b'{"a": 1}').status_code == 400
    # a link target the importing user may not read is dropped as well
    lead, lc = _member("ida"); team = _team(admin, "Imp", lead)
    tf = create(lc, "folder", "T", team["area"])
    secret = create(admin, "page", "Geheim", area)
    d["version"] = 1; d["root"]["children"][0]["link"] = {"type": "page", "target": secret}
    r = _upload_map(lc, tf, "g.json", json.dumps(d).encode())
    assert r.status_code == 201 and "link" not in r.json()["node"]["content"]["root"]["children"][0]


def test_import_refuses_xxe_bombs_oversize_and_unknown_formats(admin, db):
    folder = create(admin, "folder", "F", create(admin, "area", "IT"))
    xxe = b'<?xml version="1.0"?><!DOCTYPE m [<!ENTITY x SYSTEM "file:///etc/passwd">]><map><node TEXT="&x;"/></map>'
    assert _upload_map(admin, folder, "x.mm", xxe).status_code == 400
    laughs = b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><map><node TEXT="&b;"/></map>'
    assert _upload_map(admin, folder, "l.mm", laughs).status_code == 400
    bomb = _zipb(content__json="0" * (25 * 1024 * 1024))
    assert len(bomb) < 200_000
    assert _upload_map(admin, folder, "b.xmind", bomb).status_code == 400
    assert _upload_map(admin, folder, "big.mm", b"<map><node TEXT='x'/></map>" + b" " * (6 * 1024 * 1024)).status_code == 400
    assert _upload_map(admin, folder, "x.txt", b"hi").status_code == 400
    assert _upload_map(admin, folder, "x.xmind", b"not a zip").status_code == 400
    assert _upload_map(admin, folder, "x.xmind", _zipb(foo__txt="x")).status_code == 400
    assert APIClient().post(f"/api/nodes/{folder}/import-map").status_code in (401, 403, 404)
    from .models import Node
    assert not Node.objects.filter(kind="map").exists()  # nothing was created by any refused upload


def test_import_enforces_node_and_depth_limits(admin, db):
    folder = create(admin, "folder", "F", create(admin, "area", "IT"))
    wide = b"<map><node TEXT='r'>" + b"".join(b"<node TEXT='k%d'/>" % i for i in range(1700)) + b"</node></map>"
    r = _upload_map(admin, folder, "wide.mm", wide)
    assert r.status_code == 201 and r.json()["nodes"] == 1500 and any("weggelassen" in n for n in r.json()["notes"])
    deep = b"<map>" + b"<node TEXT='x'>" * 45 + b"</node>" * 45 + b"</map>"
    r = _upload_map(admin, folder, "deep.mm", deep)
    assert r.status_code == 201 and r.json()["nodes"] == 31 and any("weggelassen" in n for n in r.json()["notes"])


def test_import_needs_write_right_in_the_folder(admin, db):
    lead, lc = _member("ivo"); plain, pc = _member("ina2")
    team = _team(admin, "Imp2", lead, [(plain, False)])  # plain only reads
    f = create(lc, "folder", "F", team["area"])
    assert _upload_map(lc, f, "a.mm", MM).status_code == 201
    assert _upload_map(pc, f, "a.mm", MM).status_code == 403
    outsider, oc = _member("otto2")
    assert _upload_map(oc, f, "a.mm", MM).status_code in (403, 404)


# --- files embedded in a shared page are readable for whoever may read the page (0.9.14) -----------------------------
def _embed_setup(admin, private=True):
    """Owner with a private folder holding a page that embeds a document, an image and a drawio file, a secret file next to them, a user it is shared with."""
    owner, oc = _member("emma"); rec, rc = _member("rolf")
    if private:
        base = oc.get("/api/auth/me").json()["nav"]["private"]
    else:
        base = _team(admin, "Eins", owner)["area"]
    folder = create(oc, "folder", "Privat F", base)
    att = lambda name, data, mime="application/octet-stream": oc.post("/api/files", {"parent": folder, "file": SimpleUploadedFile(name, data, mime), "attachment": "1"}, format="multipart").json()
    doc, img, dio = att("Total Commander.pdf", b"%PDF-1.4 x", "application/pdf"), att("bild.png", b"\x89PNG\r\n\x1a\n", "image/png"), att("plan.drawio", b"<mxfile/>", "application/xml")
    secret = upload(oc, folder, "geheim.txt", b"nur ich", "text/plain")
    other_page = create(oc, "page", "Andere Seite", folder)
    page = create(oc, "page", "Handout", folder)
    html = (f'<p>Text</p><div data-docfile="{doc["id"]}" data-docname="Total Commander.pdf"></div><img src="{img["versions"][0]["url"]}">'
            f'<div data-drawio="{dio["id"]}"></div>')
    assert oc.put(f"/api/pages/{page}/content", {"html": html, "base_version": 1, "content": {"type": "doc", "content": []}}, format="json").status_code == 200
    assert oc.put(f"/api/nodes/{page}/shares", {"teams": [], "users": [{"user": rec.id, "edit": False}]}, format="json").status_code == 200
    return oc, rc, folder, page, other_page, doc, img, dio, secret


def test_embedded_files_of_a_shared_page_are_readable_for_the_receiver(admin, db):
    oc, rc, folder, page, other_page, doc, img, dio, secret = _embed_setup(admin)
    assert rc.get(f"/api/nodes/{page}").status_code == 200  # the shared page itself works
    for f in (doc, img, dio):
        assert rc.get(f"/api/nodes/{f['id']}").status_code == 200, f["title"]
        assert rc.get(f["versions"][0]["url"]).status_code == 200, f["title"]  # download
    assert b"".join(rc.get(img["versions"][0]["url"]).streaming_content).startswith(b"\x89PNG")
    # only what the page embeds: not the secret file, not the folder, not a page that was not shared
    assert rc.get(f"/api/nodes/{secret['id']}").status_code == 404 and rc.get(secret["versions"][0]["url"]).status_code == 404
    assert rc.get(f"/api/nodes/{folder}").status_code == 404 and rc.get(f"/api/nodes/{other_page}").status_code == 404
    # read only: no write, no delete
    assert rc.delete(f"/api/nodes/{doc['id']}").status_code in (403, 404)
    # export of the shared page (PDF needs the weasyprint stack; the Markdown ZIP carries the embedded files)
    r = rc.get(f"/api/nodes/{page}/export?type=md")
    assert r.status_code == 200
    import io, zipfile
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert any("bild.png" in n for n in names), names
    # nothing for an outsider
    out, oc2 = _member("otto3")
    assert oc2.get(f"/api/nodes/{doc['id']}").status_code == 404 and oc2.get(doc["versions"][0]["url"]).status_code == 404


def test_embedded_files_follow_the_page_share_being_withdrawn_or_the_embed_removed(admin, db):
    oc, rc, folder, page, other_page, doc, img, dio, secret = _embed_setup(admin)
    assert rc.get(f"/api/nodes/{doc['id']}").status_code == 200
    # the owner removes the document block from the page: the receiver loses access to the file
    oc.put(f"/api/pages/{page}/content", {"html": "<p>nur Text</p>", "base_version": 2, "content": {"type": "doc", "content": []}}, format="json")
    assert rc.get(f"/api/nodes/{doc['id']}").status_code == 404
    # embedded again, then the share is withdrawn
    oc.put(f"/api/pages/{page}/content", {"html": f'<div data-docfile="{doc["id"]}"></div>', "base_version": 3, "content": {"type": "doc", "content": []}}, format="json")
    assert rc.get(f"/api/nodes/{doc['id']}").status_code == 200
    assert oc.put(f"/api/nodes/{page}/shares", {"teams": [], "users": []}, format="json").status_code == 200
    assert rc.get(f"/api/nodes/{doc['id']}").status_code == 404


def test_embedded_files_of_a_team_page_shared_with_another_team(admin, db):
    owner, oc = _member("tom4"); lead, lc = _member("lea4")
    t1, t2 = _team(admin, "Geber", owner), _team(admin, "Nehmer", lead)
    folder = create(oc, "folder", "F", t1["area"])
    doc = oc.post("/api/files", {"parent": folder, "file": SimpleUploadedFile("d.pdf", b"%PDF x", "application/pdf"), "attachment": "1"}, format="multipart").json()
    secret = upload(oc, folder, "intern.txt", b"x", "text/plain")
    page = create(oc, "page", "P", folder)
    oc.put(f"/api/pages/{page}/content", {"html": f'<div data-docfile="{doc["id"]}"></div>', "base_version": 1, "content": {"type": "doc", "content": []}}, format="json")
    assert oc.put(f"/api/nodes/{page}/shares", {"teams": [{"team": t2["id"], "edit": False}], "users": []}, format="json").status_code == 200
    assert lc.get(f"/api/nodes/{page}").status_code == 200
    assert lc.get(f"/api/nodes/{doc['id']}").status_code == 200 and lc.get(doc["versions"][0]["url"]).status_code == 200
    assert lc.get(f"/api/nodes/{secret['id']}").status_code == 404


# --- maps from existing folders (0.9.15) ---------------------------------------------------------------------------
def _sync_setup(admin):
    lead, lc = _member("sina"); reader, rc = _member("rudi")
    team = _team(admin, "Sync", lead, [(reader, False)])
    area = team["area"]
    A = create(lc, "folder", "A", area); a1 = create(lc, "page", "a1", A); A1 = create(lc, "folder", "A1", A); a2 = create(lc, "page", "a2", A1)
    B = create(lc, "folder", "B", area); b1 = create(lc, "page", "b1", B)
    M = create(lc, "folder", "Karten", area)
    return lc, rc, area, dict(A=A, a1=a1, A1=A1, a2=a2, B=B, b1=b1, M=M)


def _mk_sync_map(c, parent, marks, title="Sync"):
    r = c.post("/api/nodes", {"kind": "map", "title": title, "parent": parent, "sync": {"marks": marks}}, format="json")
    assert r.status_code == 201, r.content
    return r.json()


def _flat(box, out=None):
    out = {} if out is None else out
    out[box["title"]] = box
    for c in box["children"]:
        _flat(c, out)
    return out


def _content(c, m):
    return c.get(f"/api/nodes/{m}").json()["content"]


def test_map_from_folders_builds_the_tree_with_links(admin, db):
    lc, rc, area, n = _sync_setup(admin)
    m = _mk_sync_map(lc, n["M"], {n["A"]: True})
    root = m["content"]["root"]
    assert [b["title"] for b in root["children"]] == ["A"] and root["title"] == "Sync"
    f = _flat(root)
    assert set(f) == {"Sync", "A", "a1", "A1", "a2"}  # B is not selected
    assert f["A"]["link"] == {"type": "folder", "target": n["A"], "title": "A"} and f["A"]["src"] == n["A"]
    assert f["a1"]["link"]["type"] == "page" and f["a1"]["link"]["target"] == n["a1"] and f["a1"]["children"] == []  # pages are leaves
    assert f["a2"]["children"] == [] and [c["title"] for c in f["A1"]["children"]] == ["a2"]
    assert m["version"] == 2 and lc.get(f"/api/nodes/{m['id']}/history").json()[0]["comment"] == "Aus bestehenden Ordnern erzeugt"
    # the map itself never shows up in its own tree, even when its folder is selected
    m2 = _mk_sync_map(lc, n["M"], {n["M"]: True}, "Selbst")
    assert set(_flat(m2["content"]["root"])) == {"Selbst", "Karten", "Sync"}


def test_map_marks_exclusions_and_single_pages(admin, db):
    lc, rc, area, n = _sync_setup(admin)
    m = _mk_sync_map(lc, n["M"], {n["A"]: True, n["A1"]: False})
    assert set(_flat(m["content"]["root"])) == {"Sync", "A", "a1"}
    m = _mk_sync_map(lc, n["M"], {n["A"]: True, n["A1"]: False, n["a2"]: True}, "Mix")  # a page below an excluded folder can be selected again
    assert [b["title"] for b in m["content"]["root"]["children"]] == ["A", "a2"]
    m = _mk_sync_map(lc, n["M"], {n["b1"]: True}, "Einzeln")
    assert [b["title"] for b in m["content"]["root"]["children"]] == ["b1"]
    m = _mk_sync_map(lc, n["M"], {area: True}, "Alles")  # marking the area itself selects all of it
    assert {"A", "B", "a2", "b1"} <= set(_flat(m["content"]["root"]))


def test_map_follows_new_renamed_and_deleted_sources_without_saving(admin, db):
    lc, rc, area, n = _sync_setup(admin)
    m = _mk_sync_map(lc, n["M"], {n["A"]: True})["id"]
    new = create(lc, "page", "a3", n["A"])
    lc.patch(f"/api/nodes/{n['A']}", {"title": "A neu"}, format="json")
    lc.delete(f"/api/nodes/{n['a1']}")
    f = _flat(_content(lc, m)["root"])
    assert set(f) == {"Sync", "A neu", "A1", "a2", "a3"}
    assert f["A neu"]["link"]["title"] == "A neu" and f["a3"]["src"] == new
    assert _content(rc, m)["root"]["children"][0]["title"] == "A neu"  # for every reader
    lc.delete(f"/api/nodes/{n['A']}")  # the whole selected folder is gone
    assert _content(lc, m)["root"]["children"] == []


def test_manual_boxes_and_settings_survive_synchronisation(admin, db):
    lc, rc, area, n = _sync_setup(admin)
    m = _mk_sync_map(lc, n["M"], {n["A"]: True})["id"]
    c = _content(lc, m)
    A = c["root"]["children"][0]
    A["color"], A["icon"] = "orange", "server"
    A["children"][0]["color"] = "rot"
    A["children"].append({"id": "man1", "title": "Doku-Portal", "link": {"type": "web", "url": "https://wiki.example.lan"}, "children": [{"id": "man2", "title": "Unter", "children": []}]})
    c["root"]["children"].append({"id": "man3", "title": "Eigener Ast", "side": "l", "children": []})
    c["cross"] = [{"from": "man1", "to": "man3", "label": "siehe auch"}]
    assert lc.put(f"/api/pages/{m}/content", {"content": c, "base_version": 2}, format="json").status_code == 200
    # sources change: rename, new page, delete a source of the first level
    lc.patch(f"/api/nodes/{n['A']}", {"title": "A2"}, format="json"); create(lc, "page", "neu", n["A"]); lc.delete(f"/api/nodes/{n['a1']}")
    c = _content(lc, m); f = _flat(c["root"])
    assert f["A2"]["color"] == "orange" and f["A2"]["icon"] == "server" and "neu" in f and "a1" not in f
    assert "Doku-Portal" in f and f["Doku-Portal"]["link"]["url"] == "https://wiki.example.lan" and "Unter" in f and "Eigener Ast" in f and f["Eigener Ast"]["side"] == "l"
    assert c["cross"] == [{"from": "man1", "to": "man3", "label": "siehe auch"}]
    assert "src" not in f["Doku-Portal"] and f["A2"]["src"] == n["A"]
    # a title typed into a synced box does not stick: the source decides
    f["A2"]["title"] = "Umbenannt in der Karte"
    assert lc.put(f"/api/pages/{m}/content", {"content": c, "base_version": 3}, format="json").status_code == 200
    assert "A2" in _flat(_content(lc, m)["root"])
    # manual children under a synced box live as long as its source: when the source goes, they go; root level manual boxes stay
    lc.delete(f"/api/nodes/{n['A']}")
    f = _flat(_content(lc, m)["root"])
    assert "Doku-Portal" not in f and "Unter" not in f and "Eigener Ast" in f


def test_map_shows_no_titles_of_sources_the_reader_may_not_read(admin, db):
    lc, rc, area, n = _sync_setup(admin)
    m = _mk_sync_map(lc, n["M"], {n["A"]: True})["id"]
    secret = create(lc, "page", "Vertraulich", n["A"])
    assert lc.patch(f"/api/nodes/{secret}", {"status": "draft"}, format="json").status_code == 200  # drafts are for writers only
    assert rc.get(f"/api/nodes/{secret}").status_code == 404
    assert "Vertraulich" in _flat(_content(lc, m)["root"]) and "Vertraulich" not in _flat(_content(rc, m)["root"])
    blob = str(rc.get(f"/api/nodes/{m}").json()) + str(rc.get(f"/api/nodes/{m}/export-map").content) + str(rc.get(f"/api/nodes/{m}/history").json())
    assert "Vertraulich" not in blob
    rev = rc.get(f"/api/nodes/{m}/history").json()[0]["id"]
    assert "Vertraulich" not in str(rc.get(f"/api/nodes/{m}/history/{rev}").json())
    assert [h["id"] for h in rc.get("/api/search", {"q": "Vertraulich"}).json()] == []
    # the writer saves a map with a manual box under the hidden page: for the reader nothing of it shows, for the writer all stays
    c = _content(lc, m); box = _flat(c["root"])["Vertraulich"]
    box["children"].append({"id": "m1", "title": "Notiz zur Seite", "children": []})
    assert lc.put(f"/api/pages/{m}/content", {"content": c, "base_version": 2}, format="json").status_code == 200
    assert "Notiz zur Seite" in _flat(_content(lc, m)["root"]) and "Notiz zur Seite" not in _flat(_content(rc, m)["root"])
    assert "Vertraulich" not in str(rc.get(f"/api/nodes/{m}").json())
    # an editor who cannot see a part does not remove it by saving: the writer (sees all) saves what the reader's view would look like
    from .models import PageRevision
    stored = PageRevision.objects.filter(node_id=m).first().content
    assert "Vertraulich" in str(stored)  # stored in full, served per reader


def test_map_selection_must_stay_in_the_maps_own_area_and_be_valid(admin, db):
    lc, rc, area, n = _sync_setup(admin)
    other_lead, oc = _member("olga"); t2 = _team(admin, "Fremd", other_lead)
    foreign = create(oc, "folder", "Fremd F", t2["area"])
    r = lc.post("/api/nodes", {"kind": "map", "title": "X", "parent": n["M"], "sync": {"marks": {foreign: True}}}, format="json")
    assert r.status_code == 400
    r = lc.post("/api/nodes", {"kind": "map", "title": "X", "parent": n["M"], "sync": {"marks": {"nope": True}}}, format="json")
    assert r.status_code == 400
    m = _mk_sync_map(lc, n["M"], {n["A"]: True})["id"]
    c = _content(lc, m); c["sync"]["marks"][foreign] = True
    assert lc.put(f"/api/pages/{m}/content", {"content": c, "base_version": 2}, format="json").status_code == 400


def test_map_selection_respects_the_box_and_depth_limits_with_a_message(admin, db):
    from .models import Node
    lc, rc, area, n = _sync_setup(admin)
    big = Node.objects.get(pk=create(lc, "folder", "Viele", area))
    Node.objects.bulk_create([Node(parent=big, kind="page", title=f"p{i}", position=i) for i in range(1600)])
    m = _mk_sync_map(lc, n["M"], {str(big.pk): True}, "Gross")
    from .maps import validate_mindmap
    validate_mindmap(m["content"])  # still a valid map
    count = len(_flat(m["content"]["root"]))
    assert count <= 1500 and any("zu groß" in x for x in m.get("sync_notes", [])), m.get("sync_notes")
    top = Node.objects.get(pk=create(lc, "folder", "Tief", area)); cur = top
    for i in range(35):
        cur = Node.objects.create(parent=cur, kind="folder", title=f"t{i}")
    m = _mk_sync_map(lc, n["M"], {str(top.pk): True}, "Tief")
    validate_mindmap(m["content"])
    assert m.get("sync_notes")


def test_map_can_be_made_static_again_and_exports_have_no_sources(admin, db):
    import json
    lc, rc, area, n = _sync_setup(admin)
    m = _mk_sync_map(lc, n["M"], {n["A"]: True})["id"]
    d = json.loads(lc.get(f"/api/nodes/{m}/export-map").content)
    assert "sync" not in d and "src" not in json.dumps(d) and "A1" in json.dumps(d)
    c = _content(lc, m); c.pop("sync")
    assert lc.put(f"/api/pages/{m}/content", {"content": c, "base_version": 2}, format="json").status_code == 200
    lc.patch(f"/api/nodes/{n['A']}", {"title": "Danach"}, format="json")
    stored = _content(lc, m)
    assert "sync" not in stored and "src" not in json.dumps(stored) and _flat(stored["root"]).get("A") and "Danach" not in _flat(stored["root"])
    # importing a file with sync/src data does not bring the selection along
    d["sync"] = {"marks": {n["A"]: True}}; d["root"]["children"][0]["src"] = n["A"]
    from django.core.files.uploadedfile import SimpleUploadedFile
    r = lc.post(f"/api/nodes/{n['M']}/import-map", {"file": SimpleUploadedFile("x.json", json.dumps(d).encode())}, format="multipart")
    assert r.status_code == 201 and "sync" not in r.json()["node"]["content"] and "src" not in json.dumps(r.json()["node"]["content"])


def test_synced_titles_are_not_searchable_through_the_map(admin, db):
    lc, rc, area, n = _sync_setup(admin)
    m = _mk_sync_map(lc, n["M"], {n["A"]: True})["id"]
    c = _content(lc, m); c["root"]["children"].append({"id": "mx", "title": "Eigenes Zeug", "children": []})
    lc.put(f"/api/pages/{m}/content", {"content": c, "base_version": 2}, format="json")
    assert [h["id"] for h in lc.get("/api/search", {"q": "Eigenes"}).json()] == [m]
    assert m not in [h["id"] for h in lc.get("/api/search", {"q": "a2"}).json()]  # the page a2 itself is found, not the map for its title
