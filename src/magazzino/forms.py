from datetime import date

from django import forms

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
