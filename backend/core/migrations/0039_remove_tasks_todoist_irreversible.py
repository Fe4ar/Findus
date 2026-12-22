"""IRREVERSIBLE: deletes all tasks and Todoist links. The task list ("Aufgaben": tasks, sections, history) and the Todoist
integration (links, stored API tokens, sync state) were removed in Findus 1.0.0. Nothing is migrated; take a backup first.
The tasks in Todoist itself are not touched. Rolling this migration back is refused on purpose."""
from django.db import migrations


def strip_tasks_flag(apps, schema_editor):
    Team = apps.get_model("core", "Team")
    for t in Team.objects.all():
        if "tasks" in (t.disabled_features or []):
            t.disabled_features = [f for f in t.disabled_features if f != "tasks"]
            t.save(update_fields=["disabled_features"])


class Migration(migrations.Migration):

    dependencies = [("core", "0038_delete_network_data_irreversible")]

    operations = [
        migrations.RunPython(strip_tasks_flag, reverse_code=None),  # no reverse: the data is gone for good
        migrations.DeleteModel(name="TodoistItem"),
        migrations.DeleteModel(name="TodoistLink"),
        migrations.DeleteModel(name="TaskEvent"),
        migrations.DeleteModel(name="Task"),
        migrations.DeleteModel(name="TaskSection"),
        migrations.RemoveField(model_name="integrationsettings", name="todoist_allowed"),
    ]
