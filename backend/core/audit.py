"""Audit log: who did what to which node, from where."""
import contextlib
import contextvars
import ipaddress

from .models import AuditLog


def client_ip(request):
    # web is reachable only through Caddy (no published port of its own); Caddy resolves the real client IP (trusted_proxies in
    # the Caddyfile keeps a trusted reverse proxy's entry, ignores a client's own X-Forwarded-For otherwise) and sends it as
    # X-Real-IP, which nothing else can set. A raw X-Forwarded-For is never trusted: it can carry a client-supplied first value
    # (classic bypass of IP-based throttling), and nothing with internal access speaks to the app except through this Caddy.
    raw = request.META.get("HTTP_X_REAL_IP") or request.META.get("REMOTE_ADDR", "")
    try:
        return str(ipaddress.ip_address(raw))
    except ValueError:
        return None


def team_of(node):
    from .models import Team
    root = node
    while root.parent_id:
        root = root.parent
    return Team.objects.filter(area_id=root.pk).first()


def log(request, action, node=None, user=None, username="", team=None, **details):
    """request may be None for internal callbacks (OnlyOffice); user defaults to the request's user."""
    if user is None and request is not None and request.user.is_authenticated:
        user = request.user
    AuditLog.objects.create(user=user, username=username or (user.get_username() if user else ""), action=action,
                            node=node, team=team or (team_of(node) if node else None), node_title=node.title if node else "", details=details,
                            ip=client_ip(request) if request is not None else None)


# --- password events: THAT a password changed and BY WHOM, never the password or its hash ---
_manual = contextvars.ContextVar("pw_logged_manually", default=False)

PW_ART = {"selbst": "Benutzer hat das eigene Passwort geändert", "erzwungen": "Pflicht-Änderung (erster Login) abgeschlossen",
          "admin": "Admin hat das Passwort gesetzt", "fehlversuch": "Passwortänderung fehlgeschlagen (altes Passwort falsch)",
          "cli": "Passwort per Kommandozeile gesetzt (System/CLI)"}


@contextlib.contextmanager
def manual_password_log():
    """Code that writes its own password_event wraps its save in this, so the User signal does not log it a second time."""
    tok = _manual.set(True)
    try:
        yield
    finally:
        _manual.reset(tok)


def password_event(request, target, art):
    """art: selbst | erzwungen | admin | fehlversuch | cli. request None = System/CLI."""
    actor = request.user if request is not None and request.user.is_authenticated else None
    AuditLog.objects.create(user=actor, username=actor.get_username() if actor else "System/CLI", action="password",
                            details={"art": art, "ziel": target.get_username()}, ip=client_ip(request) if request is not None else None)


def connect_password_signals():
    from django.contrib.auth import get_user_model
    from django.db.models.signals import post_save, pre_save
    User = get_user_model()

    def before(sender, instance, update_fields=None, **kw):
        if _manual.get() or (update_fields is not None and set(update_fields) == {"password"}):
            instance._pw_changed = False  # own events, or Django's silent hash upgrade at login
            return
        old = sender.objects.filter(pk=instance.pk).values_list("password", flat=True).first() if instance.pk else None
        instance._pw_changed = instance.has_usable_password() and old != instance.password

    def after(sender, instance, **kw):
        if getattr(instance, "_pw_changed", False):
            instance._pw_changed = False
            password_event(None, instance, "cli")

    pre_save.connect(before, sender=User, dispatch_uid="findus_pw_before", weak=False)
    post_save.connect(after, sender=User, dispatch_uid="findus_pw_after", weak=False)
