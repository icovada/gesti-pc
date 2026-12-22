from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.functions import Coalesce
from django.urls import reverse

from gesti_pc.tokens import nuovo_token
from volontario.models import Organizzazione, Volontario


class TipoDotazione(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    nome = models.CharField(max_length=100)
    descrizione = models.TextField(blank=True)

    class Meta:
        verbose_name = "Tipo Dotazione"
        verbose_name_plural = "Tipi Dotazione"
        ordering = ["nome"]

    def __str__(self) -> str:
        return str(self.nome)


class Dotazione(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    volontario = models.ForeignKey(
        Volontario,
        on_delete=models.CASCADE,
        related_name="dotazioni",
    )
    tipo = models.ForeignKey(
        TipoDotazione,
        on_delete=models.PROTECT,
        related_name="assegnazioni",
    )
    taglia = models.CharField(max_length=10, blank=True)
    data_assegnazione = models.DateField()
    data_restituzione = models.DateField(null=True, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        verbose_name = "Dotazione"
        verbose_name_plural = "Dotazioni"
        ordering = ["-data_assegnazione"]

    @property
    def is_attivo(self) -> bool:
        return self.data_restituzione is None

    def __str__(self) -> str:
        stato = "attivo" if self.is_attivo else "restituito"
        taglia_str = f" ({self.taglia})" if self.taglia else ""
        return f"{self.volontario} - {self.tipo}{taglia_str} ({stato})"


class RequisitoServizioType(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    servizio_type = models.ForeignKey(
        "servizio.ServizioType",
        on_delete=models.CASCADE,
        related_name="requisiti_dotazione",
    )
    tipo_dotazione = models.ForeignKey(
        TipoDotazione,
        on_delete=models.CASCADE,
        related_name="servizi_richiesti",
    )

    class Meta:
        verbose_name = "Requisito Dotazione Servizio"
        verbose_name_plural = "Requisiti Dotazione Servizio"
        unique_together = ["servizio_type", "tipo_dotazione"]

    def __str__(self) -> str:
        return f"{self.servizio_type} richiede {self.tipo_dotazione}"


def volontario_ha_dotazioni_per_servizio(volontario, servizio_type) -> bool:
    """Ritorna True se il volontario ha tutte le dotazioni richieste (attive) per il ServizioType."""
    requisiti = RequisitoServizioType.objects.filter(servizio_type=servizio_type)
    if not requisiti.exists():
        return True
    for req in requisiti:
        if not Dotazione.objects.filter(
            volontario=volontario,
            tipo=req.tipo_dotazione,
            data_restituzione__isnull=True,
        ).exists():
            return False
    return True


# ---------------------------------------------------------------------------
# Magazzino: locali, mobili divisi in vani, articoli e giacenze.
# ---------------------------------------------------------------------------

VANO_LUNGHEZZA_TOKEN = 8  # 40 bit: basta, la pagina del vano richiede il login


def _nuovo_vano_token() -> str:
    """Codice per l'etichetta QR: vani e oggetti condividono lo stesso URL (/M/…),
    quindi il codice è unico tra i due."""
    while True:
        token = nuovo_token(VANO_LUNGHEZZA_TOKEN)
        if not (
            Vano.objects.filter(token=token).exists()
            or Oggetto.objects.filter(token=token).exists()
        ):
            return token


def _misura(**kwargs) -> models.DecimalField:
    """Misura in metri, al centimetro."""
    return models.DecimalField(
        max_digits=6,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.10"))],
        **kwargs,
    )


class Locale(models.Model):
    """Una stanza del magazzino: un rettangolo con l'origine in un angolo.

    `larghezza` è lungo l'asse X, `profondita` lungo l'asse Y del pavimento.
    """

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    nome = models.CharField(max_length=100)
    fkorganizzazione = models.ForeignKey(
        Organizzazione,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Organizzazione",
    )
    larghezza = _misura(verbose_name="larghezza (m)")
    profondita = _misura(verbose_name="profondità (m)")
    altezza = _misura(verbose_name="altezza (m)", default=Decimal("3.00"))

    class Meta:
        verbose_name = "Locale"
        verbose_name_plural = "Locali"
        ordering = ["nome"]

    def __str__(self) -> str:
        return str(self.nome)

    def get_absolute_url(self) -> str:
        return reverse("magazzino:locale", args=[self.pk])


class Mobile(models.Model):
    """Un blocco di arredo (scaffale, armadio…) diviso in righe e colonne di vani.

    `x`, `y` sono la posizione del centro sul pavimento del locale; con rotazione 0
    il lato largo è parallelo all'asse X e il fronte guarda verso Y crescente; con 90
    guarda verso X crescente, con 270 verso X decrescente.
    """

    class Tipo(models.TextChoices):
        SCAFFALE = "scaffale", "Scaffale"
        ARMADIO = "armadio", "Armadio"
        CASSETTIERA = "cassettiera", "Cassettiera"
        AREA = "area", "Area a terra / bancale"

    class Rotazione(models.IntegerChoices):
        R0 = 0, "0°"
        R90 = 90, "90°"
        R180 = 180, "180°"
        R270 = 270, "270°"

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    locale = models.ForeignKey(Locale, on_delete=models.CASCADE, related_name="mobili")
    nome = models.CharField(max_length=50, help_text="Es. «Scaffale B».")
    tipo = models.CharField(max_length=20, choices=Tipo.choices, default=Tipo.SCAFFALE)
    x = models.DecimalField("x (m)", max_digits=6, decimal_places=2)
    y = models.DecimalField("y (m)", max_digits=6, decimal_places=2)
    rotazione = models.PositiveSmallIntegerField(
        choices=Rotazione.choices, default=Rotazione.R0
    )
    larghezza = _misura(verbose_name="larghezza (m)")
    profondita = _misura(verbose_name="profondità (m)")
    altezza = _misura(verbose_name="altezza (m)")
    righe = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(20)]
    )
    colonne = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(20)]
    )

    class Meta:
        verbose_name = "Mobile"
        verbose_name_plural = "Mobili"
        ordering = ["locale", "nome"]
        permissions = [
            ("gestisci_layout", "Può modificare locali e mobili del magazzino"),
        ]

    def __str__(self) -> str:
        return f"{self.nome} ({self.locale})"

    def ingombro(self) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Rettangolo occupato sul pavimento: (x_min, y_min, x_max, y_max)."""
        if self.rotazione in (90, 270):
            dx, dy = self.profondita / 2, self.larghezza / 2
        else:
            dx, dy = self.larghezza / 2, self.profondita / 2
        return (self.x - dx, self.y - dy, self.x + dx, self.y + dy)

    def clean(self):
        super().clean()
        misure = (self.x, self.y, self.larghezza, self.profondita, self.altezza)
        if any(m is None for m in misure) or not self.locale_id:
            return  # gli errori di campo sono già segnalati
        x0, y0, x1, y1 = self.ingombro()
        locale = self.locale
        if x0 < 0 or y0 < 0 or x1 > locale.larghezza or y1 > locale.profondita:
            raise ValidationError(f"«{self.nome}» esce dai muri del locale.")
        if self.altezza > locale.altezza:
            raise ValidationError(f"«{self.nome}» è più alto del locale.")
        for altro in Mobile.objects.filter(locale=locale).exclude(pk=self.pk):
            a0, b0, a1, b1 = altro.ingombro()
            if x0 < a1 and a0 < x1 and y0 < b1 and b0 < y1:
                raise ValidationError(f"«{self.nome}» si sovrappone a «{altro.nome}».")
        if self.righe and self.colonne and not self._state.adding:
            pieni = (
                self.vani.filter(
                    models.Q(riga__gt=self.righe) | models.Q(colonna__gt=self.colonne)
                )
                .filter(giacenze__isnull=False)
                .distinct()
            )
            if pieni:
                elenco = ", ".join(v.posizione for v in pieni)
                raise ValidationError(
                    f"Non puoi togliere righe o colonne: i vani {elenco} non sono vuoti."
                )

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        self.sincronizza_vani()

    def sincronizza_vani(self) -> None:
        """Crea i vani mancanti e toglie quelli fuori dalla griglia (se vuoti)."""
        self.vani.filter(
            models.Q(riga__gt=self.righe) | models.Q(colonna__gt=self.colonne)
        ).delete()
        esistenti = set(self.vani.values_list("riga", "colonna"))
        Vano.objects.bulk_create(
            Vano(mobile=self, riga=r, colonna=c)
            for r in range(1, self.righe + 1)
            for c in range(1, self.colonne + 1)
            if (r, c) not in esistenti
        )

    def is_vuoto(self) -> bool:
        return not Giacenza.objects.filter(vano__mobile=self).exists()


class Vano(models.Model):
    """Una cella di un mobile. La riga 1 è quella in basso, la colonna 1 a sinistra
    guardando il fronte."""

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    mobile = models.ForeignKey(Mobile, on_delete=models.CASCADE, related_name="vani")
    riga = models.PositiveSmallIntegerField()
    colonna = models.PositiveSmallIntegerField()
    token = models.CharField(
        max_length=VANO_LUNGHEZZA_TOKEN,
        unique=True,
        default=_nuovo_vano_token,
        editable=False,
    )

    class Meta:
        verbose_name = "Vano"
        verbose_name_plural = "Vani"
        ordering = ["mobile__locale__nome", "mobile__nome", "-riga", "colonna"]
        constraints = [
            models.UniqueConstraint(
                fields=["mobile", "riga", "colonna"], name="vano_unico_per_posizione"
            )
        ]

    def __str__(self) -> str:
        return f"{self.mobile.locale} › {self.etichetta}"

    @property
    def posizione(self) -> str:
        return f"{self.riga}-{self.colonna}"

    @property
    def etichetta(self) -> str:
        return f"{self.mobile.nome} · {self.posizione}"

    def get_absolute_url(self) -> str:
        return reverse("magazzino:vano", args=[self.token])

    def get_qr_url(self) -> str:
        """URL completo, in maiuscolo: è quello da codificare nell'etichetta."""
        path = reverse("vano_qr", args=[self.token])
        return f"{settings.SITE_URL.rstrip('/')}{path}".upper()

    def get_3d_url(self) -> str:
        return f"{self.mobile.locale.get_absolute_url()}#vano={self.token}"


class Categoria(models.Model):
    pkid = models.UUIDField(default=uuid4, primary_key=True)
    nome = models.CharField(max_length=100, unique=True)

    class Meta:
        verbose_name = "Categoria"
        verbose_name_plural = "Categorie"
        ordering = ["nome"]

    def __str__(self) -> str:
        return str(self.nome)


class Articolo(models.Model):
    """Voce di catalogo: cosa si tiene in magazzino (le quantità sono in `Giacenza`)."""

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    nome = models.CharField(max_length=100)
    categoria = models.ForeignKey(
        Categoria,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="articoli",
    )
    descrizione = models.TextField(blank=True)
    unita = models.CharField("unità", max_length=10, default="pz")
    scorta_minima = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Sotto questa quantità totale chi gestisce il magazzino viene avvisato.",
    )
    tipo_dotazione = models.ForeignKey(
        TipoDotazione,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="articoli",
        help_text="Se è una dotazione personale, si può consegnare a un volontario.",
    )
    da_restituire = models.BooleanField(
        "si presta",
        default=False,
        help_text="Torna in magazzino dopo l'uso (tenda, radio…): il prelievo "
        "propone il prestito invece del consumo.",
    )
    tracciato = models.BooleanField(
        "tracciato singolarmente",
        default=False,
        help_text="Ogni pezzo è un Oggetto con la sua etichetta QR, il suo posto e "
        "la sua storia (tagliasiepi, generatore, radio). Per attivarlo su un "
        "articolo che ha già giacenze usa l'azione «Traccia singolarmente».",
    )
    manutenzione_dopo_uso = models.BooleanField(
        "manutenzione dopo l'uso",
        default=False,
        help_text="Al rientro da un prestito l'oggetto risulta «da sistemare».",
    )
    istruzioni_manutenzione = models.CharField(
        max_length=200,
        blank=True,
        help_text="Es. «Rifornire la miscela, affilare le lame».",
    )
    avviso_scorta_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "Articolo"
        verbose_name_plural = "Articoli"
        ordering = ["nome"]

    def __str__(self) -> str:
        return str(self.nome)

    def quantita_totale(self) -> int:
        return self.giacenze.aggregate(t=models.Sum("quantita"))["t"] or 0


def articoli_sotto_scorta():
    """Articoli con una scorta minima e una quantità totale inferiore."""
    return (
        Articolo.objects.filter(scorta_minima__isnull=False)
        .annotate(totale=Coalesce(models.Sum("giacenze__quantita"), 0))
        .filter(totale__lt=models.F("scorta_minima"))
    )


def preavviso_scadenza() -> timedelta:
    return timedelta(days=settings.MAGAZZINO_PREAVVISO_SCADENZA_GIORNI)


class GiacenzaQuerySet(models.QuerySet):
    def in_scadenza(self, oggi: date | None = None):
        """Righe scadute o che scadono entro il preavviso."""
        oggi = oggi or date.today()
        return self.filter(scadenza__lte=oggi + preavviso_scadenza())

    def cerca(self, testo: str):
        testo = testo.strip()
        return self.filter(
            models.Q(articolo__nome__icontains=testo)
            | models.Q(articolo__categoria__nome__icontains=testo)
            | models.Q(articolo__descrizione__icontains=testo)
            | models.Q(matricola__icontains=testo)
        )


class Giacenza(models.Model):
    """Una quantità di un articolo in un vano. Un oggetto con matricola è una riga
    con quantità 1. Senza vano: «da collocare»."""

    class Avviso(models.TextChoices):
        NESSUNO = "", "Nessuno"
        PREAVVISO = "preavviso", "In scadenza"
        SCADUTO = "scaduto", "Scaduto"

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    articolo = models.ForeignKey(
        Articolo, on_delete=models.PROTECT, related_name="giacenze"
    )
    vano = models.ForeignKey(
        Vano,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="giacenze",
        help_text="Vuoto = da collocare.",
    )
    quantita = models.PositiveIntegerField("quantità", default=1)
    taglia = models.CharField(max_length=10, blank=True)
    matricola = models.CharField(max_length=50, blank=True)
    scadenza = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    # Ultimo avviso di scadenza inviato, e per quale data di scadenza: se la data
    # cambia l'avviso non vale più.
    avviso_scadenza = models.CharField(
        max_length=10, choices=Avviso.choices, blank=True, editable=False
    )
    avviso_scadenza_per = models.DateField(null=True, blank=True, editable=False)

    objects = GiacenzaQuerySet.as_manager()

    class Meta:
        verbose_name = "Giacenza"
        verbose_name_plural = "Giacenze"
        ordering = ["articolo__nome", "taglia", "scadenza"]
        permissions = [
            ("movimenta", "Può caricare, prelevare e spostare il materiale"),
        ]

    def __str__(self) -> str:
        return f"{self.descrizione} — {self.dove}"

    @property
    def descrizione(self) -> str:
        parti = [f"{self.articolo.nome}"]
        if self.taglia:
            parti.append(f"tg. {self.taglia}")
        if self.matricola:
            parti.append(f"#{self.matricola}")
        testo = " ".join(parti)
        if self.quantita != 1 or not self.matricola:
            testo += f" ×{self.quantita}"
        return testo

    @property
    def dove(self) -> str:
        return str(self.vano) if self.vano_id else "da collocare"

    def clean(self):
        super().clean()
        if self.matricola and self.quantita > 1:
            raise ValidationError("Un oggetto con matricola ha quantità 1.")

    def stato_scadenza(self, oggi: date | None = None) -> str:
        """'' (nessuna o lontana), 'preavviso' o 'scaduto'."""
        if not self.scadenza:
            return ""
        oggi = oggi or date.today()
        if self.scadenza < oggi:
            return self.Avviso.SCADUTO
        if self.scadenza <= oggi + preavviso_scadenza():
            return self.Avviso.PREAVVISO
        return ""


class Movimento(models.Model):
    """Registro (solo aggiunte) di ogni operazione sulle giacenze."""

    class Tipo(models.TextChoices):
        CARICO = "carico", "Carico"
        PRELIEVO = "prelievo", "Prelievo"
        RESO = "reso", "Reso"
        SPOSTAMENTO = "spostamento", "Spostamento"
        RETTIFICA = "rettifica", "Rettifica inventario"
        CONSEGNA = "consegna", "Consegna dotazione"
        RESTITUZIONE = "restituzione", "Restituzione dotazione"
        PRESTITO = "prestito", "Prestito"
        RIENTRO = "rientro", "Rientro prestito"
        PERSO = "perso", "Non rientrato"
        SEGNALAZIONE = "segnalazione", "Da sistemare"
        MANUTENZIONE = "manutenzione", "Manutenzione"

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    articolo = models.ForeignKey(
        Articolo, on_delete=models.PROTECT, related_name="movimenti"
    )
    taglia = models.CharField(max_length=10, blank=True)
    matricola = models.CharField(max_length=50, blank=True)
    quantita = models.IntegerField(
        "quantità", help_text="Per le rettifiche: differenza (anche negativa)."
    )
    da_vano = models.ForeignKey(
        Vano,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    a_vano = models.ForeignKey(
        Vano,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    volontario = models.ForeignKey(
        Volontario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimenti_magazzino",
        help_text="Chi ha preso, reso o ricevuto il materiale.",
    )
    utente = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Chi ha registrato l'operazione.",
    )
    dotazione = models.ForeignKey(
        Dotazione,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimenti",
    )
    prestito = models.ForeignKey(
        "Prestito",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimenti",
    )
    oggetto = models.ForeignKey(
        "Oggetto",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="movimenti",
    )
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField("quando", auto_now_add=True)

    class Meta:
        verbose_name = "Movimento"
        verbose_name_plural = "Movimenti"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.get_tipo_display()} {self.articolo} ×{self.quantita}"


class PrestitoQuerySet(models.QuerySet):
    def aperti(self):
        return self.filter(chiuso_at__isnull=True)


class Prestito(models.Model):
    """Materiale uscito dal magazzino che deve tornare: chi lo ha, per cosa, da dove.

    Il materiale è già tolto dalla giacenza; `quantita` è quanto manca ancora.
    Taglia, matricola e scadenza servono a ricreare la riga al rientro.
    """

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    articolo = models.ForeignKey(
        Articolo, on_delete=models.PROTECT, related_name="prestiti"
    )
    oggetto = models.ForeignKey(
        "Oggetto",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="prestiti",
    )
    taglia = models.CharField(max_length=10, blank=True)
    matricola = models.CharField(max_length=50, blank=True)
    scadenza = models.DateField(null=True, blank=True)
    quantita = models.PositiveIntegerField("quantità fuori")
    quantita_iniziale = models.PositiveIntegerField("quantità prestata")
    da_vano = models.ForeignKey(
        Vano,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="prestiti",
        help_text="Da dove è uscito: il rientro lo propone come destinazione.",
    )
    volontario = models.ForeignKey(
        Volontario, on_delete=models.PROTECT, related_name="prestiti"
    )
    servizio = models.ForeignKey(
        "servizio.Servizio",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="prestiti",
    )
    task = models.ForeignKey(
        "servizio.ScheduledTask",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="prestiti",
        verbose_name="attività",
    )
    incarico = models.ForeignKey(
        "servizio.Incarico",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="prestiti",
    )
    utente = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Chi ha registrato il prestito.",
    )
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField("uscito il", auto_now_add=True)
    chiuso_at = models.DateTimeField("chiuso il", null=True, blank=True)
    # Promemoria già inviati (a fine servizio/attività; ritardo ai magazzinieri).
    promemoria_at = models.DateTimeField(null=True, blank=True, editable=False)
    avviso_ritardo_at = models.DateTimeField(null=True, blank=True, editable=False)

    objects = PrestitoQuerySet.as_manager()

    class Meta:
        verbose_name = "Prestito"
        verbose_name_plural = "Prestiti"
        ordering = ["-created_at"]
        permissions = [
            ("presta_ad_altri", "Può prestare materiale ad altri volontari"),
        ]

    def __str__(self) -> str:
        return f"{self.descrizione} — {self.volontario.nome} {self.volontario.cognome}"

    @property
    def descrizione(self) -> str:
        parti = [self.articolo.nome]
        if self.taglia:
            parti.append(f"tg. {self.taglia}")
        if self.matricola:
            parti.append(f"#{self.matricola}")
        return " ".join(parti) + f" ×{self.quantita}"

    @property
    def attivita(self):
        return self.servizio or self.task or self.incarico

    @property
    def aperto(self) -> bool:
        return self.chiuso_at is None


class Oggetto(models.Model):
    """Un pezzo tracciato singolarmente: ha un'etichetta QR, un posto abituale, una
    posizione attuale (un vano, oppure fuori in prestito) e uno stato."""

    class Stato(models.TextChoices):
        PRONTO = "pronto", "Pronto"
        DA_SISTEMARE = "da_sistemare", "Da sistemare"
        FUORI_USO = "fuori_uso", "Fuori uso"

    pkid = models.UUIDField(default=uuid4, primary_key=True)
    articolo = models.ForeignKey(
        Articolo, on_delete=models.PROTECT, related_name="oggetti"
    )
    token = models.CharField(
        max_length=VANO_LUNGHEZZA_TOKEN,
        unique=True,
        default=_nuovo_vano_token,
        editable=False,
    )
    matricola = models.CharField(max_length=50, blank=True)
    posto = models.ForeignKey(
        Vano,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="oggetti_di_casa",
        verbose_name="posto abituale",
        help_text="Dove va rimesso: il rientro lo propone.",
    )
    vano = models.ForeignKey(
        Vano,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="oggetti",
        verbose_name="dove si trova",
        help_text="Vuoto: in prestito o da collocare.",
    )
    stato = models.CharField(max_length=20, choices=Stato.choices, default=Stato.PRONTO)
    nota_stato = models.CharField(
        "cosa c'è da fare",
        max_length=200,
        blank=True,
        help_text="Per gli oggetti da sistemare o fuori uso.",
    )
    data_acquisto = models.DateField(null=True, blank=True)
    note = models.TextField(blank=True)
    avviso_stato_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "Oggetto"
        verbose_name_plural = "Oggetti"
        ordering = ["articolo__nome", "matricola"]
        permissions = [
            ("manutieni", "Può registrare la manutenzione degli oggetti"),
        ]

    def __str__(self) -> str:
        return self.nome

    @property
    def nome(self) -> str:
        return f"{self.articolo.nome} #{self.matricola or self.token}"

    @property
    def pronto(self) -> bool:
        return self.stato == self.Stato.PRONTO

    @property
    def cosa_fare(self) -> str:
        return self.nota_stato or self.articolo.istruzioni_manutenzione

    def prestito_aperto(self) -> "Prestito | None":
        return (
            self.prestiti.filter(chiuso_at__isnull=True)
            .select_related("volontario")
            .first()
        )

    @property
    def fuori_posto(self) -> bool:
        return bool(self.vano_id and self.posto_id and self.vano_id != self.posto_id)

    def get_absolute_url(self) -> str:
        return reverse("magazzino:oggetto", args=[self.token])

    def get_qr_url(self) -> str:
        path = reverse("vano_qr", args=[self.token])
        return f"{settings.SITE_URL.rstrip('/')}{path}".upper()
