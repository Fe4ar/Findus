"""Report accounts whose usernames differ only in letter case. Read-only: nothing is renamed or merged."""
from collections import defaultdict

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "List accounts that differ only in the spelling (upper/lower case) of the username; exit code 1 if there are any"

    def handle(self, *args, **options):
        groups = defaultdict(list)
        for u in get_user_model().objects.order_by("date_joined"):
            groups[u.username.lower()].append(u)
        found = {k: v for k, v in groups.items() if len(v) > 1}
        if not found:
            self.stdout.write("No username collisions.")
            return
        for users in found.values():
            self.stdout.write("Collision: " + ", ".join(f"{u.username!r} (id {u.pk}, active={u.is_active}, last login {u.last_login:%Y-%m-%d})"
                                                         if u.last_login else f"{u.username!r} (id {u.pk}, active={u.is_active}, never signed in)" for u in users))
        self.stdout.write(f"{len(found)} collision(s). Nothing was changed; rename or remove the duplicates by hand. "
                          "Until then only the exact spelling can sign in for these names.")
        raise SystemExit(1)
