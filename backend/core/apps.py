from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"
    verbose_name = "Wiki"

    def ready(self):
        from . import auth_backend
        auth_backend.connect()
        from . import audit
        audit.connect_password_signals()
