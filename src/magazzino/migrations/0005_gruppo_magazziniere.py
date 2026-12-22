"""Gruppo «Magazziniere»: movimenta il magazzino e presta materiale anche ad altri.

Basta aggiungerci gli utenti dall'admin. Gli altri volontari prendono materiale
solo se hanno (a sé o a un loro gruppo) il permesso di prestito o di movimento.
"""

from django.contrib.auth.management import create_permissions
from django.db import migrations

GRUPPO = "Magazziniere"
PERMESSI = ["movimenta", "add_prestito", "change_prestito", "presta_ad_altri"]


def crea_gruppo(apps, schema_editor):
    # I permessi nascono dopo le migrazioni: creali subito per poterli assegnare.
    for app_config in apps.get_app_configs():
        app_config.models_module = True
        create_permissions(app_config, apps=apps, verbosity=0)
        app_config.models_module = None
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    gruppo, _ = Group.objects.get_or_create(name=GRUPPO)
    gruppo.permissions.add(
        *Permission.objects.filter(
            content_type__app_label="magazzino", codename__in=PERMESSI
        )
    )


class Migration(migrations.Migration):
    dependencies = [
        ("magazzino", "0004_prestiti"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(crea_gruppo, migrations.RunPython.noop),
    ]
