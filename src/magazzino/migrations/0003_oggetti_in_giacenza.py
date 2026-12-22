"""Porta gli Oggetto (app volontario) nel magazzino: un Articolo e una Giacenza da
collocare per ognuno, con il TipoOggetto come Categoria."""

from django.db import migrations


def oggetti_in_giacenza(apps, schema_editor):
    Oggetto = apps.get_model("volontario", "Oggetto")
    Categoria = apps.get_model("magazzino", "Categoria")
    Articolo = apps.get_model("magazzino", "Articolo")
    Giacenza = apps.get_model("magazzino", "Giacenza")

    for oggetto in Oggetto.objects.select_related("tipo", "fkorganizzazione"):
        categoria, _ = Categoria.objects.get_or_create(nome=oggetto.tipo.tipo)
        descrizione = oggetto.descrizione.strip()
        nome = (descrizione.splitlines()[0] if descrizione else oggetto.tipo.tipo)[:100]
        if oggetto.fkorganizzazione:
            descrizione = f"{descrizione}\n\nOrganizzazione: {oggetto.fkorganizzazione.name}".strip()
        articolo = Articolo.objects.create(
            nome=nome, categoria=categoria, descrizione=descrizione
        )
        Giacenza.objects.create(articolo=articolo, quantita=1)


class Migration(migrations.Migration):
    dependencies = [
        ("magazzino", "0002_locali_mobili_giacenze"),
        ("volontario", "0004_volontario_attivo"),
    ]

    operations = [
        migrations.RunPython(oggetti_in_giacenza, migrations.RunPython.noop),
    ]
