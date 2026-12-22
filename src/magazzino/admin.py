from django.contrib import admin, messages
from django.db.models import Count, Sum
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html

from . import operazioni
from .models import (
    Articolo,
    Categoria,
    Dotazione,
    Giacenza,
    Locale,
    Mobile,
    Movimento,
    Oggetto,
    Prestito,
    RequisitoServizioType,
    TipoDotazione,
    Vano,
)


class ServizioRichiedenteDotazioneInline(admin.TabularInline):
    model = RequisitoServizioType
    extra = 0
    fields = ["servizio_type"]
    readonly_fields = ["servizio_type"]
    can_delete = False
    verbose_name = "Servizio che richiede questa dotazione"
    verbose_name_plural = "Servizi che richiedono questa dotazione"


@admin.register(TipoDotazione)
class TipoDotazioneAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    search_fields = ["nome"]
    inlines = [ServizioRichiedenteDotazioneInline]


class IsAttivoFilter(admin.SimpleListFilter):
    title = "stato"
    parameter_name = "attivo"

    def lookups(self, request, model_admin):
        return [
            ("si", "Attivo"),
            ("no", "Restituito"),
        ]

    def queryset(self, request, queryset):
        if self.value() == "si":
            return queryset.filter(data_restituzione__isnull=True)
        if self.value() == "no":
            return queryset.filter(data_restituzione__isnull=False)
        return queryset


@admin.register(Dotazione)
class DotazioneAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    list_display = [
        "volontario",
        "tipo",
        "taglia",
        "data_assegnazione",
        "data_restituzione",
        "is_attivo_display",
    ]
    list_filter = ["tipo", IsAttivoFilter]
    search_fields = [
        "volontario__nome",
        "volontario__cognome",
        "tipo__nome",
    ]
    autocomplete_fields = ["volontario", "tipo"]
    date_hierarchy = "data_assegnazione"

    @admin.display(description="Attivo", boolean=True)
    def is_attivo_display(self, obj):
        return obj.is_attivo


@admin.register(RequisitoServizioType)
class RequisitoServizioTypeAdmin(admin.ModelAdmin):
    exclude = ["pkid"]


# --- Magazzino ---------------------------------------------------------------


class MobileInline(admin.TabularInline):
    model = Mobile
    extra = 0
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
    show_change_link = True


@admin.register(Locale)
class LocaleAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    list_display = ["nome", "larghezza", "profondita", "altezza", "n_mobili", "vista"]
    search_fields = ["nome"]
    inlines = [MobileInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n_mobili_tot=Count("mobili"))

    @admin.display(description="Mobili", ordering="n_mobili_tot")
    def n_mobili(self, obj):
        return obj.n_mobili_tot

    @admin.display(description="Vista 3D")
    def vista(self, obj):
        return format_html('<a href="{}">Apri</a>', obj.get_absolute_url())


class VanoInline(admin.TabularInline):
    model = Vano
    extra = 0
    fields = ["posizione", "token", "contenuto"]
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False  # i vani seguono righe e colonne del mobile

    @admin.display(description="Contenuto")
    def contenuto(self, obj):
        return ", ".join(g.descrizione for g in obj.giacenze.select_related("articolo"))


@admin.register(Mobile)
class MobileAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    list_display = ["nome", "locale", "tipo", "righe", "colonne"]
    list_filter = ["locale", "tipo"]
    search_fields = ["nome", "locale__nome"]
    inlines = [VanoInline]
    actions = ["stampa_etichette"]

    @admin.action(description="Stampa le etichette QR dei vani")
    def stampa_etichette(self, request, queryset):
        ids = ",".join(str(pk) for pk in queryset.values_list("pk", flat=True))
        return redirect(f"{reverse('magazzino:etichette')}?mobili={ids}")


@admin.register(Categoria)
class CategoriaAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    search_fields = ["nome"]


class GiacenzaInline(admin.TabularInline):
    model = Giacenza
    extra = 0
    fields = ["vano", "quantita", "taglia", "matricola", "scadenza", "note"]
    autocomplete_fields = ["vano"]


@admin.register(Articolo)
class ArticoloAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    list_display = [
        "nome",
        "categoria",
        "totale",
        "unita",
        "scorta_minima",
        "tipo_dotazione",
    ]
    actions = ["traccia"]
    list_filter = [
        "categoria",
        "da_restituire",
        "tracciato",
        ("tipo_dotazione", admin.EmptyFieldListFilter),
    ]
    search_fields = ["nome", "descrizione", "categoria__nome"]
    autocomplete_fields = ["categoria", "tipo_dotazione"]
    inlines = [GiacenzaInline]

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .select_related("categoria", "tipo_dotazione")
            .annotate(quantita_tot=Sum("giacenze__quantita"))
        )

    @admin.display(description="Quantità", ordering="quantita_tot")
    def totale(self, obj):
        if obj.tracciato:
            return obj.oggetti.count()
        return obj.quantita_tot or 0

    @admin.action(
        description="Traccia singolarmente (ogni pezzo diventa un oggetto con QR)"
    )
    def traccia(self, request, queryset):
        totale = sum(operazioni.traccia_articolo(a) for a in queryset)
        self.message_user(
            request,
            f"Creati {totale} oggetti: stampa le loro etichette dall'elenco Oggetti.",
            messages.SUCCESS,
        )


@admin.register(Vano)
class VanoAdmin(admin.ModelAdmin):
    # Serve all'autocompletamento delle giacenze; i vani si gestiscono dal mobile.
    list_display = ["__str__", "token"]
    search_fields = ["token", "mobile__nome", "mobile__locale__nome"]
    list_select_related = ["mobile__locale"]

    def has_add_permission(self, request):
        return False

    def has_module_permission(self, request):
        return False


@admin.register(Giacenza)
class GiacenzaAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    list_display = ["articolo", "quantita", "taglia", "matricola", "scadenza", "dove"]
    list_filter = ["articolo__categoria", "vano__mobile__locale"]
    search_fields = ["articolo__nome", "matricola"]
    autocomplete_fields = ["articolo", "vano"]
    list_select_related = ["articolo", "vano__mobile__locale"]
    date_hierarchy = "scadenza"


@admin.register(Movimento)
class MovimentoAdmin(admin.ModelAdmin):
    list_display = [
        "created_at",
        "tipo",
        "articolo",
        "taglia",
        "quantita",
        "da_vano",
        "a_vano",
        "volontario",
        "utente",
    ]
    list_filter = ["tipo", "articolo__categoria"]
    search_fields = [
        "articolo__nome",
        "volontario__nome",
        "volontario__cognome",
        "note",
    ]
    list_select_related = [
        "articolo",
        "volontario",
        "utente",
        "da_vano__mobile__locale",
        "a_vano__mobile__locale",
    ]
    date_hierarchy = "created_at"

    # Il registro non si modifica: le correzioni sono nuove rettifiche.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Prestito)
class PrestitoAdmin(admin.ModelAdmin):
    list_display = [
        "created_at",
        "articolo",
        "quantita",
        "quantita_iniziale",
        "volontario",
        "attivita",
        "chiuso_at",
    ]
    list_filter = [("chiuso_at", admin.EmptyFieldListFilter), "articolo__categoria"]
    search_fields = ["articolo__nome", "volontario__nome", "volontario__cognome"]
    list_select_related = ["articolo", "volontario", "servizio", "task", "incarico"]
    date_hierarchy = "created_at"
    readonly_fields = [f.name for f in Prestito._meta.fields]

    # Prestiti e rientri si registrano dall'app, così il registro resta coerente.
    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Per")
    def attivita(self, obj):
        return obj.attivita or ""


@admin.register(Oggetto)
class OggettoAdmin(admin.ModelAdmin):
    list_display = ["nome", "token", "stato", "dove", "posto", "data_acquisto"]
    list_filter = ["stato", "articolo", "posto__mobile__locale"]
    search_fields = ["token", "matricola", "articolo__nome"]
    list_select_related = ["articolo", "vano__mobile__locale", "posto__mobile__locale"]
    autocomplete_fields = ["articolo", "posto"]
    readonly_fields = ["token", "vano", "stato", "link"]
    fields = [
        "articolo",
        "matricola",
        "token",
        "link",
        "posto",
        "vano",
        "stato",
        "nota_stato",
        "data_acquisto",
        "note",
    ]
    actions = ["stampa_etichette"]

    @admin.display(description="Dove")
    def dove(self, obj):
        if obj.vano_id:
            return str(obj.vano)
        prestito = obj.prestito_aperto()
        if prestito:
            return f"In prestito a {prestito.volontario.nome} {prestito.volontario.cognome}"
        return "Da collocare"

    @admin.display(description="Pagina")
    def link(self, obj):
        if obj.pk is None:
            return "-"
        return format_html('<a href="{}">Apri nell\'app</a>', obj.get_absolute_url())

    @admin.action(description="Stampa le etichette QR")
    def stampa_etichette(self, request, queryset):
        ids = ",".join(str(pk) for pk in queryset.values_list("pk", flat=True))
        return redirect(f"{reverse('magazzino:etichette')}?oggetti={ids}")

    def save_model(self, request, obj, form, change):
        # Un oggetto nuovo creato dall'admin parte dal suo posto.
        if not change and obj.vano_id is None:
            obj.vano = obj.posto
        super().save_model(request, obj, form, change)
