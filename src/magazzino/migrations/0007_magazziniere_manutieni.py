"""Il gruppo «Magazziniere» registra anche la manutenzione degli oggetti."""

from django.contrib.auth.management import create_permissions
from django.db import migrations


def aggiungi(apps, schema_editor):
    for app_config in apps.get_app_configs():
        app_config.models_module = True
        create_permissions(app_config, apps=apps, verbosity=0)
        app_config.models_module = None
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    gruppo, _ = Group.objects.get_or_create(name="Magazziniere")
    gruppo.permissions.add(
        *Permission.objects.filter(
            content_type__app_label="magazzino", codename="manutieni"
        )
    )


class Migration(migrations.Migration):
    dependencies = [("magazzino", "0006_oggetti_tracciati")]

    operations = [migrations.RunPython(aggiungi, migrations.RunPython.noop)]
