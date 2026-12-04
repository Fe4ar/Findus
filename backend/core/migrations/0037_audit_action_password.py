from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("core", "0036_remove_theme_color")]

    operations = [
        migrations.AlterField(
            model_name="auditlog",
            name="action",
            field=models.CharField(choices=[(a, a) for a in ("create", "update", "delete", "move", "restore", "publish", "permissions", "login", "login_failed", "login_locked", "logout", "team", "user", "audit", "password")], max_length=20),
        ),
    ]
