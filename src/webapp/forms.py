from datetime import timedelta

from django import forms
from django.db.models import Q
from django.utils import timezone

from servizio.models import Incarico, Servizio, Timbratura

# Oltre questo limite le presenze si correggono solo dall'admin.
GIORNI_MODIFICABILI = 60
# Durata massima di una presenza, salvo servizi più lunghi (vedi `durata_massima`).
DURATA_MASSIMA = timedelta(hours=24)
# Una presenza deve cadere attorno all'orario del servizio scelto.
MARGINE_SERVIZIO = timedelta(hours=6)


def finestra_servizio(servizio):
    """Intervallo in cui può cadere una presenza per il servizio."""
    inizio = servizio.data_ora - MARGINE_SERVIZIO
    fine = (servizio.data_ora_fine or servizio.data_ora) + MARGINE_SERVIZIO
    return inizio, fine


def durata_massima(servizio):
    """Un servizio su più giorni si può registrare con un'unica presenza."""
    if servizio is None:
        return DURATA_MASSIMA
    inizio, fine = finestra_servizio(servizio)
    return max(DURATA_MASSIMA, fine - inizio)


def limite_modifica():
    return timezone.now() - timedelta(days=GIORNI_MODIFICABILI)


def servizi_selezionabili():
    now = timezone.now()
    return Servizio.objects.filter(
        data_ora__lte=now, data_ora__gte=limite_modifica()
    ).order_by("-data_ora")


class ServizioChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.nome} — {timezone.localtime(obj.data_ora):%d/%m/%Y %H:%M}"


class DateTimeLocalInput(forms.DateTimeInput):
    input_type = "datetime-local"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%dT%H:%M", **kwargs)


class PresenzaForm(forms.ModelForm):
    """Presenza inserita o corretta dal volontario.

    Le nuove presenze devono essere collegate a un servizio o a un incarico
    assegnato al volontario; nella modifica si cambiano solo orari e note.
    """

    class Meta:
        model = Timbratura
        fields = ["fkservizio", "fkincarico", "clock_in", "clock_out", "notes"]
        labels = {
            "fkservizio": "Servizio",
            "fkincarico": "Incarico",
            "clock_in": "Entrata",
            "clock_out": "Uscita",
            "notes": "Note",
        }
        widgets = {
            "clock_in": DateTimeLocalInput(),
            "clock_out": DateTimeLocalInput(),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, volontario, **kwargs):
        super().__init__(*args, **kwargs)
        self.volontario = volontario
        self.nuova = self.instance._state.adding
        if self.nuova:
            self.instance.fkvolontario = volontario
            # Il modello propone "adesso": qui gli orari vengono dal servizio scelto.
            self.initial["clock_in"] = None

        incarichi = Incarico.per_volontario(volontario) if self.nuova else None
        if self.nuova:
            self.fields["fkservizio"] = ServizioChoiceField(
                queryset=servizi_selezionabili(),
                label="Servizio",
                empty_label="Scegli il servizio…",
            )
        else:
            del self.fields["fkservizio"]
        if incarichi is not None and incarichi.exists():
            # Chi ha un incarico può registrare la presenza su quello, senza servizio.
            self.fields["fkservizio"].required = False
            self.fields["fkservizio"].empty_label = "Nessun servizio"
            self.fields["fkincarico"] = forms.ModelChoiceField(
                queryset=incarichi,
                required=False,
                label="Oppure incarico",
                empty_label="Nessun incarico",
            )
        else:
            del self.fields["fkincarico"]

        # L'uscita si può lasciare vuota solo sul turno ancora aperto.
        self.fields["clock_out"].required = not (
            not self.nuova and self.instance.clock_out is None
        )
        for name in ("clock_in", "clock_out"):
            self.fields[name].widget.attrs["max"] = timezone.localtime().strftime(
                "%Y-%m-%dT%H:%M"
            )

    def clean(self):
        data = super().clean()
        clock_in, clock_out = data.get("clock_in"), data.get("clock_out")
        if clock_in is None:
            return data

        now = timezone.now()
        tolleranza = timedelta(minutes=5)
        if clock_in > now + tolleranza or (clock_out and clock_out > now + tolleranza):
            raise forms.ValidationError("Non puoi inserire orari nel futuro.")
        if clock_in < limite_modifica():
            raise forms.ValidationError(
                f"Puoi inserire o correggere solo presenze degli ultimi "
                f"{GIORNI_MODIFICABILI} giorni. Per quelle precedenti rivolgiti a "
                "un responsabile."
            )
        servizio = data.get("fkservizio")
        scelta_valida = not ({"fkservizio", "fkincarico"} & self.errors.keys())
        if (
            self.nuova
            and "fkincarico" in self.fields
            and scelta_valida
            and (servizio is None) == (data.get("fkincarico") is None)
        ):
            raise forms.ValidationError("Scegli un servizio o un incarico.")
        if clock_out is not None:
            if clock_out <= clock_in:
                self.add_error("clock_out", "L'uscita deve essere dopo l'entrata.")
                return data
            massimo = durata_massima(servizio or self.instance.fkservizio)
            if clock_out - clock_in > massimo:
                ore = int(massimo.total_seconds() // 3600)
                self.add_error(
                    "clock_out", f"Questa presenza non può superare {ore} ore."
                )
                return data

        if servizio is not None:
            inizio, fine = finestra_servizio(servizio)
            if clock_in > fine or (clock_out or clock_in) < inizio:
                iniziato = timezone.localtime(servizio.data_ora)
                raise forms.ValidationError(
                    "Gli orari non corrispondono al servizio scelto "
                    f"(iniziato il {iniziato:%d/%m/%Y alle %H:%M})."
                )

        self._check_overlap(clock_in, clock_out or now)
        return data

    def _check_overlap(self, start, end):
        """Nessuna sovrapposizione con le altre presenze (quelle aperte valgono fino ad ora)."""
        others = Timbratura.objects.filter(
            fkvolontario=self.volontario, clock_in__lt=end
        ).filter(Q(clock_out__gt=start) | Q(clock_out__isnull=True))
        if self.instance.pk:
            others = others.exclude(pk=self.instance.pk)
        conflitto = others.order_by("clock_in").first()
        if conflitto is not None:
            raise forms.ValidationError(
                "Si sovrappone a una presenza già registrata il "
                f"{timezone.localtime(conflitto.clock_in):%d/%m/%Y dalle %H:%M}."
            )

    def save(self, commit=True):
        entry = super().save(commit=False)
        entry.fkvolontario = self.volontario
        if self.nuova:
            entry.inserita_manualmente = True
        else:
            entry.modificata_at = timezone.now()
        if commit:
            entry.save()
        return entry


class ServizioForm(forms.ModelForm):
    """Nuovo servizio creato da un volontario: solo i campi che servono a chi lo organizza.

    Alla creazione il segnale di `Servizio` invia nel gruppo il sondaggio di disponibilità.
    Fine dopo l'inizio e niente sovrapposizioni con altri servizi: `Servizio.clean()`.
    """

    # Un servizio appena iniziato si può ancora creare (es. un'emergenza).
    TOLLERANZA_INIZIO = timedelta(hours=1)

    invia_ora = forms.BooleanField(
        label="Invia ora sondaggio", required=False, initial=True
    )
    chiusura_automatica = forms.BooleanField(
        label="Chiudi sondaggio 12 ore prima dell'inizio", required=False, initial=True
    )

    class Meta:
        model = Servizio
        fields = [
            "nome",
            "type",
            "data_ora",
            "data_ora_fine",
            "poll_send_date",
            "poll_close_date",
        ]
        labels = {
            "nome": "Nome",
            "type": "Tipo",
            "data_ora": "Inizio",
            "data_ora_fine": "Fine",
            "poll_send_date": "Invio sondaggio",
            "poll_close_date": "Chiusura sondaggio",
        }
        help_texts = {
            "poll_send_date": "Quando inviare il sondaggio in chat.",
            "poll_close_date": "Quando chiudere il sondaggio.",
        }
        widgets = {
            "nome": forms.TextInput(attrs={"placeholder": "Es. Pillola Taglio"}),
            "data_ora": DateTimeLocalInput(),
            "data_ora_fine": DateTimeLocalInput(),
            "poll_send_date": DateTimeLocalInput(),
            "poll_close_date": DateTimeLocalInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["nome"].widget.attrs.update(minlength=3, autofocus=True)
        self.fields["type"].queryset = self.fields["type"].queryset.order_by("nome")
        self.fields["type"].empty_label = "Nessun tipo"
        adesso = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        for name in ("data_ora", "data_ora_fine", "poll_send_date", "poll_close_date"):
            self.fields[name].widget.attrs["min"] = adesso

    def clean_nome(self):
        nome = " ".join(self.cleaned_data["nome"].split())
        if len(nome) < 3:
            raise forms.ValidationError("Il nome deve avere almeno 3 caratteri.")
        return nome

    def clean_data_ora(self):
        inizio = self.cleaned_data["data_ora"]
        if inizio < timezone.now() - self.TOLLERANZA_INIZIO:
            raise forms.ValidationError("L'inizio non può essere nel passato.")
        return inizio

    def clean(self):
        data = super().clean()
        inizio = data.get("data_ora")
        chiusura = data.get("poll_close_date")
        invio = data.get("poll_send_date")
        if inizio is None:
            return data
        adesso = timezone.now()
        if data.get("invia_ora"):
            # Adesso; un servizio già iniziato (emergenza) non ammette un invio
            # dopo l'inizio, ma senza data il sondaggio è comunque già dovuto.
            invio = adesso if inizio > adesso else None
            data["poll_send_date"] = invio
        elif "poll_send_date" in self.errors:
            invio = None
        elif invio is None:
            self.add_error("poll_send_date", "Indica quando inviare il sondaggio.")
        elif invio <= adesso:
            self.add_error(
                "poll_send_date",
                "Scegli un momento futuro, oppure spunta «Invia ora sondaggio».",
            )
            invio = None
        elif invio >= inizio:
            self.add_error(
                "poll_send_date",
                "Il sondaggio deve partire prima dell'inizio del servizio.",
            )
            invio = None
        if data.get("chiusura_automatica"):
            data["poll_close_date"] = None
        elif "poll_close_date" in self.errors:
            pass
        elif chiusura is None:
            self.add_error("poll_close_date", "Indica quando chiudere il sondaggio.")
        else:
            if chiusura <= adesso:
                self.add_error("poll_close_date", "Scegli un momento futuro.")
            elif chiusura > inizio:
                self.add_error(
                    "poll_close_date",
                    "Il sondaggio deve chiudersi prima dell'inizio del servizio.",
                )
            elif invio is not None and chiusura <= invio:
                self.add_error(
                    "poll_close_date",
                    "Il sondaggio deve chiudersi dopo essere stato inviato.",
                )
        return data
