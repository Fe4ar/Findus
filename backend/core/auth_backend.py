"""Case-insensitive usernames: "Philipp", "philipp" and "PHILIPP" are the same account at login, and a new account is
refused when the name already exists in another spelling. Existing accounts are never renamed or merged automatically;
`manage.py check_username_collisions` lists accounts that differ only in letter case."""
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import ValidationError
from django.db.models.signals import pre_save


class CaseInsensitiveBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        User = get_user_model()
        if username is None:
            username = kwargs.get(User.USERNAME_FIELD)
        if not isinstance(username, str) or password is None:
            return None
        matches = list(User.objects.filter(**{f"{User.USERNAME_FIELD}__iexact": username.strip()})[:2])
        if len(matches) > 1:  # legacy collision: only the exact spelling may sign in, never a guess
            matches = [u for u in User.objects.filter(**{User.USERNAME_FIELD: username.strip()})]
        if len(matches) != 1:
            User().set_password(password)  # constant work, so timing does not reveal whether the name exists
            return None
        user = matches[0]
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None


def refuse_case_duplicate(sender, instance, **kwargs):
    """A new username, or a changed one, must not exist in another spelling (admin, API, createsuperuser alike)."""
    name = instance.username or ""
    clash = sender.objects.filter(username__iexact=name)
    if instance.pk:
        clash = clash.exclude(pk=instance.pk)
        old = sender.objects.filter(pk=instance.pk).values_list("username", flat=True).first()
        if old == name:
            return  # untouched name (a legacy collision must not block unrelated saves)
    if clash.exists():
        raise ValidationError({"username": "Benutzername existiert bereits (Groß-/Kleinschreibung wird nicht unterschieden)."})


def connect():
    pre_save.connect(refuse_case_duplicate, sender=get_user_model(), dispatch_uid="findus_username_ci")
