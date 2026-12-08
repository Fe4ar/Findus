"""IRREVERSIBLE: deletes all network data. The "Netzwerk" tab (network plans, devices, cables, drawio shortcuts, the whole "karte"
space) was removed in Findus 0.9.12 and replaced by mind maps ("Karten") in the wiki. Nothing is migrated; take a backup or an
export first. Rolling this migration back is refused on purpose."""
from django.db import migrations, models


def delete_network_data(apps, schema_editor):
    Node = apps.get_model("core", "Node")
    # Children, revisions, permissions and file versions go with their node (CASCADE). Top-level first is enough, the rest follows;
    # the explicit second pass catches anything that was moved out of the tree but still carries the old space or kind.
    Node.objects.filter(space="karte", parent=None).delete()
    Node.objects.filter(space="karte").delete()
    Node.objects.filter(kind="link").delete()
    # A mind map is a "map" in the wiki space; a leftover network plan there (should not exist) would have the old content format.
    PageRevision = apps.get_model("core", "PageRevision")
    for rev in PageRevision.objects.filter(node__kind="map", node__space="wiki"):
        if not isinstance(rev.content, dict) or "elements" in rev.content:
            rev.node.delete()
    Team = apps.get_model("core", "Team")
    for t in Team.objects.all():
        if "network" in (t.disabled_features or []):
            t.disabled_features = [f for f in t.disabled_features if f != "network"]
            t.save(update_fields=["disabled_features"])


class Migration(migrations.Migration):

    dependencies = [("core", "0037_audit_action_password")]

    operations = [
        migrations.RunPython(delete_network_data, reverse_code=None),  # no reverse: the data is gone for good
        migrations.AlterField(
            model_name="node",
            name="kind",
            field=models.CharField(choices=[("area", "Bereich"), ("folder", "Ordner"), ("page", "Seite"), ("file", "Datei"), ("map", "Karte")], max_length=10),
        ),
        migrations.AlterField(
            model_name="node",
            name="space",
            field=models.CharField(choices=[("wiki", "Wiki")], default="wiki", max_length=10),
        ),
    ]
