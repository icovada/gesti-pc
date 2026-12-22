from datetime import date, timedelta

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from servizio.models import Incarico, ScheduledTask, Servizio
from servizio.timbrature import servizio_in_corso
from volontario.models import Volontario

from .models import Articolo, Categoria, Dotazione, Giacenza, Locale, Mobile, Vano


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class VanoChoiceField(forms.ModelChoiceField):
    """Vano scelto da un elenco «Locale › Scaffale B · 2-3». Il 3D può anche
    sceglierlo con un tocco (vedi `data-scegli-vano` nei template)."""

    def __init__(self, **kwargs):
        kwargs.setdefault("required", False)
        kwargs.setdefault("empty_label", "— da collocare —")
        super().__init__(
            queryset=Vano.objects.select_related("mobile__locale"),
            to_field_name="token",
            **kwargs,
        )
        self.widget.attrs["data-scegli-vano"] = ""

    def label_from_instance(self, obj):
        return str(obj)


class VolontarioChoiceField(forms.ModelChoiceField):
    def __init__(self, **kwargs):
        super().__init__(
            queryset=Volontario.objects.filter(attivo=True).order_by("cognome", "nome"),
            **kwargs,
        )

    def label_from_instance(self, obj):
        return f"{obj.cognome} {obj.nome}"


class CaricoForm(forms.Form):
    articolo = forms.ModelChoiceField(
        queryset=Articolo.objects.all(),
        required=False,
        empty_label="— scegli —",
        help_text="Oppure scrivi il nome di un articolo nuovo qui sotto.",
    )
    nuovo_articolo = forms.CharField(
        label="Nuovo articolo", max_length=100, required=False
    )
    categoria = forms.ModelChoiceField(
        queryset=Categoria.objects.all(),
        required=False,
        help_text="Solo per un articolo nuovo.",
    )
    vano = VanoChoiceField()
    quantita = forms.IntegerField(label="Quantità", min_value=1, initial=1)
    taglia = forms.CharField(max_length=10, required=False)
    matricola = forms.CharField(
        max_length=50, required=False, help_text="Numero di serie: quantità 1."
    )
    scadenza = forms.DateField(required=False, widget=DateInput())
    reso = forms.BooleanField(
        label="È materiale riportato dopo l'uso (reso)", required=False
    )
    note = forms.CharField(max_length=200, required=False)

    def clean(self):
        dati = super().clean()
        articolo = dati.get("articolo")
        nuovo = (dati.get("nuovo_articolo") or "").strip()
        if bool(articolo) == bool(nuovo):
            raise forms.ValidationError(
                "Scegli un articolo esistente oppure scrivi il nome di uno nuovo."
            )
        if nuovo:
            # Un nome già in catalogo riusa l'articolo; altrimenti lo crea la vista.
            dati["articolo"] = Articolo.objects.filter(nome__iexact=nuovo).first()
            dati["nuovo_articolo"] = nuovo
        if dati.get("matricola") and dati.get("quantita") not in (None, 1):
            self.add_error("quantita", "Un oggetto con matricola ha quantità 1.")
        return dati


class _GiacenzaForm(forms.Form):
    def __init__(self, giacenza: Giacenza, *args, **kwargs):
        self.giacenza = giacenza
        super().__init__(*args, **kwargs)


class PrelievoForm(_GiacenzaForm):
    quantita = forms.IntegerField(label="Quantità", min_value=1, initial=1)
    note = forms.CharField(
        max_length=200, required=False, help_text="Es. per quale servizio."
    )

    def __init__(self, giacenza, *args, **kwargs):
        super().__init__(giacenza, *args, **kwargs)
        self.fields["quantita"] = forms.IntegerField(
            label="Quantità",
            min_value=1,
            max_value=giacenza.quantita,
            initial=1,
            help_text=f"Disponibili: {giacenza.quantita} {giacenza.articolo.unita}",
        )


class SpostaForm(PrelievoForm):
    vano = VanoChoiceField(label="Nuovo vano")

    field_order = ["vano", "quantita", "note"]

    def __init__(self, giacenza, *args, **kwargs):
        super().__init__(giacenza, *args, **kwargs)
        self.fields["quantita"].initial = giacenza.quantita
        self.fields["note"].help_text = ""
        if giacenza.matricola:
            self.fields["quantita"].widget = forms.HiddenInput()

    def clean_vano(self):
        vano = self.cleaned_data["vano"]
        if (vano.pk if vano else None) == self.giacenza.vano_id:
            raise forms.ValidationError("Il materiale è già qui.")
        return vano


PERM_PRESTITO = "magazzino.add_prestito"
PERM_PRESTA_AD_ALTRI = "magazzino.presta_ad_altri"
PERM_MOVIMENTA = "magazzino.movimenta"


def modi_prelievo(user) -> list[tuple[str, str]]:
    """Come può prendere materiale questo utente: prestito e/o consumo."""
    modi = []
    if user.has_perm(PERM_PRESTITO):
        modi.append(("prestito", "In prestito: poi torna in magazzino"))
    if user.has_perm(PERM_MOVIMENTA):
        modi.append(("consumo", "Consumato: non torna"))
    return modi


def attivita_selezionabili() -> list:
    """Scelte «per cosa» raggruppate: servizi vicini, attività aperte, incarichi."""
    adesso = timezone.now()
    servizi = Servizio.objects.filter(
        data_ora__gte=adesso - timedelta(days=3),
        data_ora__lte=adesso + timedelta(days=14),
    ).order_by("data_ora")
    task = ScheduledTask.objects.filter(completed=False).order_by("deadline")
    incarichi = Incarico.objects.filter(attivo=True).order_by("nome")
    gruppi = [("", "— nessuna —")]
    for nome, chiave, oggetti, etichetta in (
        (
            "Servizi",
            "servizio",
            servizi,
            lambda o: f"{o.nome} — {timezone.localtime(o.data_ora):%d/%m %H:%M}",
        ),
        (
            "Attività",
            "task",
            task,
            lambda o: f"{o.nome} — entro il {timezone.localtime(o.deadline):%d/%m}",
        ),
        ("Incarichi", "incarico", incarichi, str),
    ):
        voci = [(f"{chiave}:{o.pk}", etichetta(o)) for o in oggetti]
        if voci:
            gruppi.append((nome, voci))
    return gruppi


def attivita_da_valore(valore: str):
    if not valore:
        return None
    chiave, _, pk = valore.partition(":")
    modello = {"servizio": Servizio, "task": ScheduledTask, "incarico": Incarico}.get(
        chiave
    )
    if modello is None:
        return None
    try:
        return modello.objects.filter(pk=pk).first()
    except ValidationError:
        return None


class PrendiForm(PrelievoForm):
    """Prelievo da un vano: in prestito (torna) o consumato, per sé o, con
    `presta_ad_altri`, per un altro volontario."""

    modo = forms.ChoiceField(
        label="Come", widget=forms.RadioSelect(attrs={"class": "scelte"})
    )
    volontario = VolontarioChoiceField(
        label="Per chi", required=False, empty_label="— io —"
    )
    attivita = forms.ChoiceField(label="Per cosa", required=False)

    field_order = ["modo", "quantita", "volontario", "attivita", "note"]

    def __init__(self, giacenza, user, *args, **kwargs):
        super().__init__(giacenza, *args, **kwargs)
        self.user = user
        self.proprio = getattr(user, "volontario", None)
        modi = modi_prelievo(user)
        self.fields["modo"].choices = modi
        preferito = "prestito" if giacenza.articolo.da_restituire else "consumo"
        valori = [m for m, _ in modi]
        self.fields["modo"].initial = preferito if preferito in valori else valori[0]
        if len(modi) == 1:
            self.fields["modo"].widget = forms.HiddenInput()
            self.fields["modo"].required = False
        if user.has_perm(PERM_PRESTA_AD_ALTRI):
            self.fields["volontario"].initial = self.proprio
        else:
            del self.fields["volontario"]
        self.fields["attivita"].choices = attivita_selezionabili()
        in_corso = servizio_in_corso()
        if in_corso:
            self.fields["attivita"].initial = f"servizio:{in_corso.pk}"
        self.fields["note"].help_text = ""

    def clean_modo(self):
        modi = modi_prelievo(self.user)
        modo = self.cleaned_data["modo"] or (modi[0][0] if len(modi) == 1 else "")
        if modo not in dict(modi_prelievo(self.user)):
            raise forms.ValidationError("Non puoi prendere materiale in questo modo.")
        return modo

    def clean(self):
        dati = super().clean()
        if "volontario" not in self.fields or not dati.get("volontario"):
            dati["volontario"] = self.proprio
        if dati.get("modo") == "prestito" and dati["volontario"] is None:
            raise forms.ValidationError(
                "Il prestito va a nome di un volontario: il tuo utente non è "
                "associato a nessuno."
            )
        dati["attivita"] = attivita_da_valore(dati.get("attivita", ""))
        return dati


class RientroPrestitoForm(forms.Form):
    rientrati = forms.IntegerField(label="Rientrati", min_value=0)
    persi = forms.IntegerField(
        label="Non rientrati (persi, rotti)", min_value=0, initial=0
    )
    vano = VanoChoiceField(label="Dove li rimetti")
    note = forms.CharField(max_length=200, required=False)

    def __init__(self, prestito, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.prestito = prestito
        self.fields["rientrati"].initial = prestito.quantita
        self.fields["rientrati"].help_text = f"Fuori: {prestito.quantita}"
        self.fields["vano"].initial = (
            prestito.da_vano.token if prestito.da_vano else None
        )

    def clean(self):
        dati = super().clean()
        totale = (dati.get("rientrati") or 0) + (dati.get("persi") or 0)
        if totale < 1:
            raise forms.ValidationError("Indica quanti pezzi rientrano.")
        if totale > self.prestito.quantita:
            raise forms.ValidationError(f"Ne mancano solo {self.prestito.quantita}.")
        if dati.get("persi") and not dati.get("note"):
            self.add_error("note", "Spiega cosa è successo ai pezzi non rientrati.")
        return dati


class RettificaForm(_GiacenzaForm):
    quantita = forms.IntegerField(
        label="Quantità effettiva", min_value=0, help_text="0 toglie la riga."
    )
    note = forms.CharField(
        max_length=200, help_text="Perché: inventario, rottura, smarrimento…"
    )

    def __init__(self, giacenza, *args, **kwargs):
        super().__init__(giacenza, *args, **kwargs)
        self.fields["quantita"].initial = giacenza.quantita


class ConsegnaForm(_GiacenzaForm):
    volontario = VolontarioChoiceField()
    data = forms.DateField(initial=date.today, widget=DateInput())
    note = forms.CharField(max_length=200, required=False)


class RientroForm(forms.Form):
    dotazione = forms.ModelChoiceField(
        queryset=Dotazione.objects.filter(data_restituzione__isnull=True)
        .select_related("volontario", "tipo")
        .order_by("volontario__cognome", "volontario__nome"),
        label="Dotazione restituita",
    )
    rimetti = forms.BooleanField(
        label="Rimetti in magazzino (non è da buttare)", required=False, initial=True
    )
    vano = VanoChoiceField()
    data = forms.DateField(initial=date.today, widget=DateInput())
    note = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["dotazione"].label_from_instance = lambda d: (
            f"{d.volontario.cognome} {d.volontario.nome} — {d.tipo}"
            + (f" tg. {d.taglia}" if d.taglia else "")
        )


class LocaleForm(forms.ModelForm):
    class Meta:
        model = Locale
        fields = ["nome", "larghezza", "profondita", "altezza"]


class MobileForm(forms.ModelForm):
    """Usato dagli endpoint JSON dell'editor 3D."""

    class Meta:
        model = Mobile
        fields = [
            "nome",
            "tipo",
            "x",
            "y",
            "rotazione",
            "larghezza",
            "profondita",
            "altezza",
            "righe",
            "colonne",
        ]


# --- Oggetti tracciati -------------------------------------------------------------


class PrendiOggettoForm(forms.Form):
    volontario = VolontarioChoiceField(
        label="Per chi", required=False, empty_label="— io —"
    )
    attivita = forms.ChoiceField(label="Per cosa", required=False)
    consapevole = forms.BooleanField(label="Lo prendo lo stesso", required=False)
    note = forms.CharField(max_length=200, required=False)

    def __init__(self, oggetto, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.oggetto = oggetto
        self.user = user
        self.proprio = getattr(user, "volontario", None)
        if not user.has_perm(PERM_PRESTA_AD_ALTRI):
            del self.fields["volontario"]
        self.fields["attivita"].choices = attivita_selezionabili()
        in_corso = servizio_in_corso()
        if in_corso:
            self.fields["attivita"].initial = f"servizio:{in_corso.pk}"
        if oggetto.pronto:
            del self.fields["consapevole"]
        else:
            self.fields[
                "consapevole"
            ].help_text = (
                f"È da sistemare: {oggetto.cosa_fare or 'vedi la segnalazione'}"
            )

    def clean(self):
        dati = super().clean()
        if "consapevole" in self.fields and not dati.get("consapevole"):
            raise forms.ValidationError(
                "L'oggetto è da sistemare: spunta «Lo prendo lo stesso» per prenderlo."
            )
        if "volontario" not in self.fields or not dati.get("volontario"):
            dati["volontario"] = self.proprio
        if dati["volontario"] is None:
            raise forms.ValidationError(
                "Il prestito va a nome di un volontario: il tuo utente non è "
                "associato a nessuno."
            )
        dati["attivita"] = attivita_da_valore(dati.get("attivita", ""))
        return dati


class RiponiForm(forms.Form):
    vano = VanoChoiceField(label="Dove lo metti", required=True, empty_label=None)
    problema = forms.CharField(
        label="C'è qualcosa da sistemare?",
        max_length=200,
        required=False,
        help_text="Lascia vuoto se è tutto a posto.",
    )
    note = forms.CharField(max_length=200, required=False)

    def __init__(self, oggetto, *args, **kwargs):
        super().__init__(*args, **kwargs)
        posto = oggetto.posto or oggetto.vano
        if posto:
            self.fields["vano"].initial = posto.token
        if oggetto.articolo.manutenzione_dopo_uso and oggetto.prestito_aperto():
            self.fields["problema"].help_text = (
                "Al rientro risulterà comunque da sistemare: "
                f"{oggetto.articolo.istruzioni_manutenzione or 'manutenzione dopo l’uso'}."
            )


class SegnalaForm(forms.Form):
    nota = forms.CharField(
        label="Cosa c'è da sistemare",
        max_length=200,
        help_text="Es. «lama scheggiata».",
    )
    fuori_uso = forms.BooleanField(label="Non si può usare (fuori uso)", required=False)


class ManutenzioneForm(forms.Form):
    note = forms.CharField(
        label="Cosa hai fatto",
        max_length=200,
        required=False,
        help_text="Es. «rifornito, lame affilate».",
    )
    fuori_uso = forms.BooleanField(
        label="Non si può riparare: resta fuori uso", required=False
    )

    def clean(self):
        dati = super().clean()
        if dati.get("fuori_uso") and not dati.get("note"):
            self.add_error("note", "Spiega perché resta fuori uso.")
        return dati
