from datetime import datetime, time, timedelta
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from volontario.models import Volontario

# Il sondaggio di disponibilità parte di norma 14 giorni prima del servizio...
ANTICIPO_SONDAGGIO = timedelta(days=14)
# ...e il bot lo chiude 12 ore prima dell'inizio.
CHIUSURA_SONDAGGIO_PRIMA = timedelta(hours=12)


class VolontarioServizioMap(models.Model):
    class Risposta(models.TextChoices):
        SI = "si", "Sì"
        NO = "no", "No"

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    fkvolontario = models.ForeignKey(Volontario, on_delete=models.CASCADE, null=False)
    fkservizio = models.ForeignKey("Servizio", on_delete=models.CASCADE, null=False)
    risposta = models.CharField(
        max_length=10, choices=Risposta.choices, null=True, blank=True
    )
    risposta_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        unique_together = ["fkvolontario", "fkservizio"]
        verbose_name = "Disponibilità Volontario"
        verbose_name_plural = "Disponibilità Volontari"

    def __str__(self) -> str:
        risposta_display = self.get_risposta_display() if self.risposta else "In attesa"
        return f"{self.fkvolontario} - {self.fkservizio.nome} ({risposta_display})"


class ServizioType(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    nome = models.CharField(max_length=150, unique=True)

    class Meta:
        verbose_name = "Tipo Servizio"
        verbose_name_plural = "Tipi Servizio"

    def __str__(self) -> str:
        return self.nome


class ChecklistTemplateItem(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    servizio_type = models.ForeignKey(
        ServizioType,
        on_delete=models.CASCADE,
        related_name="checklist_template_items",
    )
    descrizione = models.CharField(max_length=300)
    ordine = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "Elemento Checklist Template"
        verbose_name_plural = "Elementi Checklist Template"
        ordering = ["ordine", "descrizione"]

    def __str__(self) -> str:
        return f"{self.servizio_type.nome} - {self.descrizione}"


class Servizio(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    data_ora = models.DateTimeField()
    nome = models.CharField(max_length=150)
    type = models.ForeignKey(
        ServizioType, on_delete=models.PROTECT, null=True, blank=True
    )
    volontari = models.ManyToManyField(to=Volontario, through=VolontarioServizioMap)
    # Obbligatoria (serve a escludere le sovrapposizioni); nullable solo per i
    # servizi creati prima che lo fosse.
    data_ora_fine = models.DateTimeField(null=True)
    poll_id = models.CharField(max_length=100, null=True, blank=True, unique=True)
    poll_message_id = models.BigIntegerField(null=True, blank=True)
    poll_send_date = models.DateTimeField(
        "invio sondaggio",
        null=True,
        blank=True,
        help_text="Vuoto = 14 giorni prima dell'inizio.",
    )
    poll_close_date = models.DateTimeField(
        null=True, blank=True, help_text="When to close the poll (optional)"
    )
    send_message = models.BooleanField(default=True)
    poll_closed = models.BooleanField(default=False)
    notification_sent = models.BooleanField(default=False)
    end_reminder_sent = models.BooleanField(default=False)

    class Meta:
        verbose_name = "Servizio"
        verbose_name_plural = "Servizi"
        ordering = ["-data_ora"]

    def __str__(self) -> str:
        return f"{self.nome} - {timezone.localtime(self.data_ora):%d/%m/%Y %H:%M}"

    def get_admin_url(self) -> str:
        return reverse("admin:servizio_servizio_change", args=[self.pk])

    @property
    def invio_sondaggio(self) -> datetime:
        """Quando parte il sondaggio: la data scelta o 14 giorni prima dell'inizio."""
        return self.poll_send_date or self.data_ora - ANTICIPO_SONDAGGIO

    def sondaggio_dovuto(self, now=None) -> bool:
        return self.invio_sondaggio <= (now or timezone.now())

    @classmethod
    def sondaggi_da_inviare(cls, now=None) -> models.QuerySet["Servizio"]:
        """Servizi il cui sondaggio è da inviare ora (per il job del bot).

        Esclusi quelli che iniziano entro `CHIUSURA_SONDAGGIO_PRIMA`: il
        sondaggio verrebbe chiuso subito.
        """
        now = now or timezone.now()
        return (
            cls.objects.filter(
                send_message=True,
                poll_id__isnull=True,
                poll_closed=False,
                data_ora__gt=now + CHIUSURA_SONDAGGIO_PRIMA,
            )
            .filter(
                models.Q(poll_send_date__lte=now)
                | models.Q(
                    poll_send_date__isnull=True,
                    data_ora__lte=now + ANTICIPO_SONDAGGIO,
                )
            )
            .order_by("data_ora")
        )

    @classmethod
    def sovrapposti(cls, inizio, fine, escludi=None) -> models.QuerySet["Servizio"]:
        """Servizi che occupano almeno in parte l'intervallo [inizio, fine).

        Due servizi uno di seguito all'altro non si sovrappongono. Un vecchio
        servizio senza fine occupa il resto del suo giorno.
        """
        mezzanotte = timezone.make_aware(
            datetime.combine(timezone.localtime(inizio).date(), time.min)
        )
        qs = cls.objects.filter(data_ora__lt=fine).filter(
            models.Q(data_ora_fine__gt=inizio)
            | models.Q(data_ora_fine__isnull=True, data_ora__gte=mezzanotte)
        )
        if escludi is not None:
            qs = qs.exclude(pk=escludi)
        return qs.order_by("data_ora")

    def clean(self):
        super().clean()
        if self.data_ora is None or self.data_ora_fine is None:
            return
        if self.data_ora_fine <= self.data_ora:
            raise ValidationError(
                {"data_ora_fine": "La fine deve essere dopo l'inizio."}
            )
        altro = Servizio.sovrapposti(
            self.data_ora, self.data_ora_fine, escludi=self.pk
        ).first()
        if altro is not None:
            raise ValidationError(messaggio_sovrapposizione(altro))
        if self.poll_send_date is not None:
            if self.poll_send_date >= self.data_ora:
                raise ValidationError(
                    {
                        "poll_send_date": "Il sondaggio deve partire prima "
                        "dell'inizio del servizio."
                    }
                )
            if self.poll_close_date and self.poll_close_date <= self.poll_send_date:
                raise ValidationError(
                    {
                        "poll_close_date": "Il sondaggio deve chiudersi dopo "
                        "essere stato inviato."
                    }
                )


def descrivi_orario(servizio: Servizio) -> str:
    """Es. "25/01/2026 09:00–13:00" (con la data anche sulla fine se cambia giorno)."""
    inizio = timezone.localtime(servizio.data_ora)
    if servizio.data_ora_fine is None:
        return f"{inizio:%d/%m/%Y %H:%M}"
    fine = timezone.localtime(servizio.data_ora_fine)
    formato = "%H:%M" if fine.date() == inizio.date() else "%d/%m/%Y %H:%M"
    return f"{inizio:%d/%m/%Y %H:%M}–{fine.strftime(formato)}"


def messaggio_sovrapposizione(altro: Servizio):
    """Errore (HTML sicuro) con il link al servizio già presente nella fascia oraria."""
    return format_html(
        'In questa fascia oraria c\'è già il servizio <a href="{}">{}</a> ({}).',
        altro.get_admin_url(),
        altro.nome,
        descrivi_orario(altro),
    )


class ScheduledTask(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    nome = models.CharField(max_length=150)
    descrizione = models.TextField(blank=True)
    type = models.ForeignKey(
        ServizioType, on_delete=models.PROTECT, null=True, blank=True
    )
    deadline = models.DateTimeField()
    volontari = models.ManyToManyField(
        to=Volontario, blank=True, related_name="scheduled_tasks"
    )
    notification_sent = models.BooleanField(default=False)
    completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Attivita Programmata"
        verbose_name_plural = "Attivita Programmate"
        ordering = ["deadline"]

    def __str__(self) -> str:
        return (
            f"{self.nome} - scadenza {timezone.localtime(self.deadline):%d/%m/%Y %H:%M}"
        )


class ChecklistItem(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    scheduled_task = models.ForeignKey(
        ScheduledTask,
        on_delete=models.CASCADE,
        related_name="checklist_items",
    )
    descrizione = models.CharField(max_length=300)
    ordine = models.PositiveIntegerField(default=0)
    completato = models.BooleanField(default=False)
    completato_da = models.ForeignKey(
        Volontario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    completato_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Elemento Checklist"
        verbose_name_plural = "Elementi Checklist"
        ordering = ["ordine", "descrizione"]

    def __str__(self) -> str:
        status = "fatto" if self.completato else "da fare"
        return f"{self.descrizione} ({status})"


class Incarico(models.Model):
    """Incarico permanente (es. gestione magazzino) su cui registrare ore in ogni momento."""

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    nome = models.CharField(max_length=150, unique=True)
    descrizione = models.TextField(blank=True)
    attivo = models.BooleanField(default=True)
    volontari = models.ManyToManyField(
        to=Volontario, blank=True, related_name="incarichi"
    )
    gruppi = models.ManyToManyField(
        to="auth.Group",
        blank=True,
        related_name="incarichi",
        help_text="Tutti i volontari i cui utenti appartengono a questi gruppi.",
    )

    class Meta:
        verbose_name = "Incarico"
        verbose_name_plural = "Incarichi"
        ordering = ["nome"]

    def __str__(self) -> str:
        return str(self.nome)

    @classmethod
    def per_volontario(cls, volontario: Volontario) -> models.QuerySet["Incarico"]:
        """Incarichi attivi assegnati al volontario, direttamente o tramite gruppo."""
        assegnato = models.Q(volontari=volontario)
        if volontario.user_id is not None:
            assegnato |= models.Q(gruppi__user=volontario.user_id)
        return cls.objects.filter(assegnato, attivo=True).distinct()


class Timbratura(models.Model):
    """Tracks volunteer clock in/out times."""

    pkid = models.UUIDField(primary_key=True, default=uuid4)
    fkvolontario = models.ForeignKey(
        Volontario,
        on_delete=models.CASCADE,
        related_name="time_entries",
    )
    clock_in = models.DateTimeField(default=timezone.now)
    clock_out = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    fkservizio = models.ForeignKey(
        Servizio, on_delete=models.PROTECT, null=True, blank=True
    )
    fkscheduled_task = models.ForeignKey(
        ScheduledTask,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="timbrature",
    )
    fkincarico = models.ForeignKey(
        Incarico,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="timbrature",
        verbose_name="Incarico",
    )
    checklist_message_id = models.BigIntegerField(null=True, blank=True)
    # Presenze inserite o corrette dal volontario dall'app, da poter verificare.
    inserita_manualmente = models.BooleanField("Inserita a mano", default=False)
    modificata_at = models.DateTimeField("Modificata a mano il", null=True, blank=True)

    class Meta:
        verbose_name = "Registrazione Ore"
        verbose_name_plural = "Registrazioni Ore"
        ordering = ["fkservizio__data_ora", "-clock_in"]
        permissions = [
            ("view_report_ore", "Può vedere il report ore dei volontari"),
        ]
        constraints = [
            # Al massimo uno tra servizio, attività programmata e incarico.
            models.CheckConstraint(
                condition=(
                    models.Q(fkservizio__isnull=True, fkscheduled_task__isnull=True)
                    | models.Q(fkservizio__isnull=True, fkincarico__isnull=True)
                    | models.Q(fkscheduled_task__isnull=True, fkincarico__isnull=True)
                ),
                name="timbratura_un_solo_collegamento",
            ),
        ]

    def __str__(self) -> str:
        status = "in corso" if self.clock_out is None else "completato"
        return f"{self.fkvolontario} - {timezone.localtime(self.clock_in):%d/%m/%Y %H:%M} ({status})"

    @property
    def attivita(self) -> str | None:
        """Nome del servizio, attività programmata o incarico collegato."""
        for link in (self.fkservizio, self.fkscheduled_task, self.fkincarico):
            if link is not None:
                return link.nome
        return None

    @property
    def is_open(self) -> bool:
        return self.clock_out is None

    @property
    def duration(self):
        """Returns duration in minutes, or None if still open."""
        if self.clock_out is None:
            return None
        delta = self.clock_out - self.clock_in
        return delta.total_seconds() / 60
