import secrets
from uuid import uuid4

from django.conf import settings
from django.contrib import admin
from django.db import models
from django.db.models.functions import Upper
from django.forms import ValidationError
from django.urls import reverse
from django.utils import timezone

from .codicefiscale import CodiceFiscale

# Create your models here.


class CodiceFiscaleField(models.CharField):
    description = "Codice Fiscale"

    def __init__(self, *args, **kwargs):
        kwargs["max_length"] = 16
        super().__init__(*args, **kwargs)

    def to_python(self, value):
        """Convert input value to Python object (for forms/deserialization)"""
        if isinstance(value, CodiceFiscale):
            return value

        try:
            return CodiceFiscale(value)
        except Exception as e:
            raise ValidationError(str(e)) from e

    def from_db_value(self, value, *args):
        """Convert database value to Python object (called when loading from DB)"""
        if value is None:
            return value
        return CodiceFiscale(value)

    def get_prep_value(self, value):
        """Convert Python object to database value"""
        if value is None:
            return value
        if isinstance(value, CodiceFiscale):
            return value.cf.upper()
        return value.upper()


class Organizzazione(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True, null=False)
    name = models.CharField(max_length=30)
    telefono = models.CharField(
        max_length=30,
        blank=True,
        help_text="Numero di contatto mostrato sulla pagina pubblica dei badge.",
    )

    class Meta:
        verbose_name = "Organizzazione"
        verbose_name_plural = "Organizzazioni"

    def __str__(self) -> str:
        return self.name


class Volontario(models.Model):
    codice_fiscale = CodiceFiscaleField(
        primary_key=True, unique=True, null=False, blank=False
    )
    nome = models.CharField(max_length=30)
    cognome = models.CharField(max_length=30)
    fkorganizzazione = models.ForeignKey(
        Organizzazione,
        on_delete=models.SET_NULL,
        blank=False,
        null=True,
        verbose_name="Organizzazione",
    )
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="volontario",
    )
    attivo = models.BooleanField(
        default=True,
        help_text=(
            "Togli la spunta quando il volontario lascia l'organizzazione: perde "
            "l'accesso al bot e al sito, viene tolto dal gruppo Telegram e dai "
            "servizi futuri. Le ore registrate restano nei report."
        ),
    )
    data_uscita = models.DateField(
        "data di uscita",
        null=True,
        blank=True,
        help_text="Compilata in automatico alla disattivazione, se vuota.",
    )

    class Meta:
        verbose_name = "Volontario"
        verbose_name_plural = "Volontari"
        constraints = [
            models.UniqueConstraint(
                Upper("codice_fiscale"),
                name="unique_codice_fiscale_case_insensitive",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.nome} {self.cognome} - {self.fkorganizzazione if self.fkorganizzazione else ''}"

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        # Valore in database, per riconoscere in save() il cambio di stato.
        instance._attivo_db = instance.__dict__.get("attivo")
        return instance

    def save(self, *args, **kwargs):
        from .signals import volontario_disattivato, volontario_riattivato

        update_fields = kwargs.get("update_fields")
        tocca_attivo = update_fields is None or "attivo" in update_fields
        precedente = getattr(self, "_attivo_db", None)
        cambiato = tocca_attivo and precedente is not None and precedente != self.attivo
        if cambiato or (self._state.adding and not self.attivo):
            if self.attivo:
                self.data_uscita = None
            elif self.data_uscita is None:
                self.data_uscita = timezone.localdate()
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "data_uscita"}

        super().save(*args, **kwargs)

        if tocca_attivo:
            self._attivo_db = self.attivo
        if cambiato:
            segnale = volontario_riattivato if self.attivo else volontario_disattivato
            segnale.send(sender=type(self), instance=self)

    @admin.display(description="Data di nascita")
    def data_di_nascita(self):
        from django.utils import formats

        cf: CodiceFiscale = self.codice_fiscale  # type: ignore
        return formats.date_format(cf.birth_date, "d F Y")

    @admin.display(description="Luogo di nascita")
    def luogo_di_nascita(self):
        cf: CodiceFiscale = self.codice_fiscale  # type: ignore
        return f"{cf.birth_place}, {cf.birth_province}"


# Alfabeto di Crockford (base32 senza I, L, O, U): niente caratteri ambigui se il
# codice va letto o digitato a mano, e tutto maiuscolo così l'URL nel QR code può
# usare la modalità alfanumerica (QR più piccolo e più facile da leggere).
BADGE_ALFABETO = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
BADGE_LUNGHEZZA = 10  # 50 bit casuali


def _nuovo_badge_token() -> str:
    return "".join(secrets.choice(BADGE_ALFABETO) for _ in range(BADGE_LUNGHEZZA))


class Badge(models.Model):
    """Tesserino di un volontario, con un QR code verso una pagina pubblica.

    La pagina è accessibile senza login (la consultano i soccorritori): il token
    nell'URL non è indovinabile. Un badge perso si revoca; la pagina allora
    mostra che non è più valido.
    """

    token = models.CharField(
        max_length=BADGE_LUNGHEZZA,
        unique=True,
        default=_nuovo_badge_token,
        editable=False,
    )
    volontario = models.ForeignKey(
        Volontario, on_delete=models.CASCADE, related_name="badge"
    )
    attivo = models.BooleanField(default=True)
    created_at = models.DateTimeField("creato il", auto_now_add=True)
    revocato_at = models.DateTimeField("revocato il", null=True, blank=True)

    class Meta:
        verbose_name = "Badge"
        verbose_name_plural = "Badge"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.token} — {self.volontario.nome} {self.volontario.cognome}"

    def get_absolute_url(self) -> str:
        return reverse("badge_pubblico", args=[self.token])

    def get_public_url(self) -> str:
        """URL completo, in maiuscolo: è quello da codificare nel QR code."""
        return f"{settings.SITE_URL.rstrip('/')}{self.get_absolute_url()}".upper()

    def revoca(self) -> None:
        self.attivo = False
        self.revocato_at = timezone.now()
        self.save(update_fields=["attivo", "revocato_at"])


def normalizza_badge_token(token: str) -> str:
    """Corregge gli errori tipici di chi digita il codice a mano (O→0, I/L→1)."""
    return token.upper().translate(str.maketrans("OIL", "011"))


class TipoOggetto(models.Model):
    pkid = models.UUIDField(primary_key=True, null=False, default=uuid4)
    tipo = models.CharField(max_length=20)

    class Meta:
        verbose_name = "Tipo Oggetto"
        verbose_name_plural = "Tipi Oggetto"

    def __str__(self) -> str:
        return self.tipo


class Oggetto(models.Model):
    pkid = models.UUIDField(primary_key=True, null=False, default=uuid4)
    fkorganizzazione = models.ForeignKey(
        Organizzazione,
        on_delete=models.SET_NULL,
        blank=False,
        null=True,
        verbose_name="Organizzazione",
    )
    descrizione = models.TextField(blank=True)
    tipo = models.ForeignKey(TipoOggetto, on_delete=models.PROTECT, null=False)

    class Meta:
        verbose_name = "Oggetto"
        verbose_name_plural = "Oggetti"

    def __str__(self) -> str:
        return f"{self.descrizione} - {self.fkorganizzazione}"


class TipoVeicolo(models.Model):
    pkid = models.UUIDField(primary_key=True, null=False, default=uuid4)
    tipo = models.CharField(max_length=20)

    class Meta:
        verbose_name = "Tipo Veicolo"
        verbose_name_plural = "Tipi Veicolo"

    def __str__(self) -> str:
        return self.tipo


class Veicolo(models.Model):
    targa = models.CharField(max_length=12, primary_key=True)
    fkorganizzazione = models.ForeignKey(
        Organizzazione,
        on_delete=models.SET_NULL,
        blank=False,
        null=True,
        verbose_name="Organizzazione",
    )
    descrizione = models.TextField(blank=True)
    tipo = models.ForeignKey(TipoVeicolo, on_delete=models.PROTECT, null=False)

    class Meta:
        verbose_name = "Veicolo"
        verbose_name_plural = "Veicoli"

    def __str__(self) -> str:
        return str(self.targa)


class CertificazioneVolontarioMap(models.Model):
    data_conseguimento = models.DateField()
    fkcertificazione = models.ForeignKey("Certificazione", on_delete=models.CASCADE)
    fkvolontario = models.ForeignKey(Volontario, on_delete=models.CASCADE)

    class Meta:
        verbose_name = "Certificazione Volontario"
        verbose_name_plural = "Certificazioni Volontari"

    def __str__(self) -> str:
        return f"{self.fkvolontario} - {self.fkcertificazione}"


class Certificazione(models.Model):
    pkid = models.UUIDField(primary_key=True, null=False, default=uuid4)
    nome = models.CharField(max_length=50)
    volontari = models.ManyToManyField(
        to=Volontario, through=CertificazioneVolontarioMap
    )

    class Meta:
        verbose_name = "Certificazione"
        verbose_name_plural = "Certificazioni"

    def __str__(self) -> str:
        return self.nome
