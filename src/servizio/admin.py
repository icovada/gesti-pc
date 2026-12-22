from datetime import timedelta

from django.contrib import admin
from django.db.models import Count, DurationField, ExpressionWrapper, F, Q
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from magazzino.models import RequisitoServizioType, volontario_ha_dotazioni_per_servizio
from volontario.models import Volontario

from .models import (
    ChecklistItem,
    ChecklistTemplateItem,
    Incarico,
    ScheduledTask,
    Servizio,
    ServizioType,
    Timbratura,
    VolontarioServizioMap,
)


class ChecklistTemplateItemInline(admin.TabularInline):
    model = ChecklistTemplateItem
    extra = 3
    fields = ["descrizione", "ordine"]


class RequisitoServizioTypeInline(admin.TabularInline):
    model = RequisitoServizioType
    extra = 1
    autocomplete_fields = ["tipo_dotazione"]
    verbose_name = "Dotazione richiesta"
    verbose_name_plural = "Dotazioni richieste"


@admin.register(ServizioType)
class ServizioTypeAdmin(admin.ModelAdmin):
    list_display = ["nome"]
    search_fields = ["nome"]
    inlines = [ChecklistTemplateItemInline, RequisitoServizioTypeInline]


@admin.register(Servizio)
class ServizioAdmin(admin.ModelAdmin):
    list_display = [
        "nome",
        "type",
        "data_ora",
        "data_ora_fine",
        "send_message",
        "invio_sondaggio_display",
        "volontari_link",
        "timbrature_link",
    ]
    list_filter = ["type", "data_ora", "send_message"]
    search_fields = ["nome"]
    date_hierarchy = "data_ora"
    readonly_fields = ["volontari_link", "timbrature_link"]

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(
                n_volontari=Count("volontarioserviziomap", distinct=True),
                n_timbrature=Count("timbratura", distinct=True),
            )
        )

    @staticmethod
    def _changelist_link(obj, model, count):
        if obj._state.adding:  # pylint: disable=protected-access
            return "—"
        url = reverse(
            f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist"  # pylint: disable=protected-access
        )
        return format_html(
            '<a href="{}?fkservizio__pkid__exact={}">{}</a>', url, obj.pk, count
        )

    @admin.display(description="Volontari", ordering="n_volontari")
    def volontari_link(self, obj):
        count = getattr(obj, "n_volontari", None)
        if count is None:
            count = obj.volontarioserviziomap_set.count()
        return self._changelist_link(obj, VolontarioServizioMap, count)

    @admin.display(description="Timbrature", ordering="n_timbrature")
    def timbrature_link(self, obj):
        count = getattr(obj, "n_timbrature", None)
        if count is None:
            count = obj.timbratura_set.count()
        return self._changelist_link(obj, Timbratura, count)

    @admin.display(description="Sondaggio")
    def invio_sondaggio_display(self, obj):
        if obj.poll_id:
            return "inviato"
        if not obj.send_message:
            return "—"
        return f"dal {timezone.localtime(obj.invio_sondaggio):%d/%m/%Y %H:%M}"


@admin.register(VolontarioServizioMap)
class VolontarioServizioMapAdmin(admin.ModelAdmin):
    list_display = [
        "fkvolontario",
        "fkservizio",
        "risposta",
        "risposta_at",
        "idoneo_display",
    ]
    list_filter = ["risposta", "fkservizio"]
    search_fields = ["fkvolontario__nome", "fkvolontario__cognome", "fkservizio__nome"]
    raw_id_fields = ["fkvolontario", "fkservizio"]

    @admin.display(description="Dotazioni idonee", boolean=True)
    def idoneo_display(self, obj):
        if obj.fkservizio.type is None:
            return True
        return volontario_ha_dotazioni_per_servizio(
            obj.fkvolontario, obj.fkservizio.type
        )


class DurataFilter(admin.SimpleListFilter):
    """Filtra le timbrature per durata (usa l'annotazione `durata` del queryset)."""

    title = "durata"
    parameter_name = "durata"

    # (valore, etichetta, minimo incluso, massimo escluso)
    FASCE = [
        ("lt10m", "Meno di 10 minuti", None, timedelta(minutes=10)),
        ("10m-1h", "Da 10 minuti a 1 ora", timedelta(minutes=10), timedelta(hours=1)),
        ("1h-4h", "Da 1 a 4 ore", timedelta(hours=1), timedelta(hours=4)),
        ("4h-12h", "Da 4 a 12 ore", timedelta(hours=4), timedelta(hours=12)),
        ("gt12h", "12 ore o più", timedelta(hours=12), None),
    ]

    def lookups(self, request, model_admin):
        return [(v, label) for v, label, _, _ in self.FASCE] + [("aperta", "In corso")]

    def queryset(self, request, queryset):
        if self.value() == "aperta":
            return queryset.filter(clock_out__isnull=True)
        for valore, _, minimo, massimo in self.FASCE:
            if self.value() == valore:
                if minimo is not None:
                    queryset = queryset.filter(durata__gte=minimo)
                if massimo is not None:
                    queryset = queryset.filter(durata__lt=massimo)
                return queryset
        return queryset


class FuoriOrarioServizioFilter(admin.SimpleListFilter):
    """Timbrature di un servizio che cadono oltre un'ora prima dell'inizio o dopo la fine."""

    title = "orario rispetto al servizio"
    parameter_name = "fuori_orario"
    MARGINE = timedelta(hours=1)

    def lookups(self, request, model_admin):
        return [("si", "Più di 1 ora fuori dall'orario del servizio")]

    def queryset(self, request, queryset):
        if self.value() != "si":
            return queryset
        # I servizi senza fine (righe vecchie) usano l'inizio come fine.
        inizio = F("fkservizio__data_ora") - self.MARGINE
        fine = (
            Coalesce("fkservizio__data_ora_fine", "fkservizio__data_ora") + self.MARGINE
        )
        return queryset.filter(fkservizio__isnull=False).filter(
            Q(clock_in__lt=inizio) | Q(clock_in__gt=fine) | Q(clock_out__gt=fine)
        )


@admin.register(Timbratura)
class TimbraturaAdmin(admin.ModelAdmin):
    list_display = [
        "fkvolontario",
        "clock_in",
        "clock_out",
        "duration_display",
        "fkservizio",
        "fkscheduled_task",
        "fkincarico",
        "inserita_manualmente",
        "modificata_at",
    ]
    list_filter = [
        "clock_in",
        DurataFilter,
        FuoriOrarioServizioFilter,
        "inserita_manualmente",
        ("modificata_at", admin.EmptyFieldListFilter),
        "fkservizio",
        "fkscheduled_task",
        "fkincarico",
    ]
    list_select_related = [
        "fkvolontario",
        "fkservizio",
        "fkscheduled_task",
        "fkincarico",
    ]
    search_fields = ["fkvolontario__nome", "fkvolontario__cognome"]
    raw_id_fields = ["fkvolontario", "fkservizio", "fkscheduled_task"]
    date_hierarchy = "clock_in"
    readonly_fields = ["duration_display"]

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(
                durata=ExpressionWrapper(
                    F("clock_out") - F("clock_in"), output_field=DurationField()
                )
            )
        )

    @admin.display(description="Durata", ordering="durata")
    def duration_display(self, obj):
        if obj._state.adding:
            return "-"
        if obj.duration is None:
            return "In corso"
        hours = int(obj.duration // 60)
        minutes = int(obj.duration % 60)
        return f"{hours}h {minutes}m"


def solo_volontari_attivi(form, obj):
    """Nella scelta dei volontari, nasconde chi ha lasciato l'organizzazione.

    Restano quelli già assegnati, così modificare un'attività passata non li toglie.
    """
    field = form.base_fields.get("volontari")
    if field is None:
        return form
    filtro = Q(attivo=True)
    if obj is not None and obj.pk:
        filtro |= Q(pk__in=obj.volontari.values("pk"))
    field.queryset = Volontario.objects.filter(filtro)
    return form


@admin.register(Incarico)
class IncaricoAdmin(admin.ModelAdmin):
    list_display = ["nome", "attivo"]
    list_filter = ["attivo"]
    search_fields = ["nome"]
    filter_horizontal = ["volontari", "gruppi"]

    def get_form(self, request, obj=None, **kwargs):
        return solo_volontari_attivi(super().get_form(request, obj, **kwargs), obj)


class ChecklistItemInline(admin.TabularInline):
    model = ChecklistItem
    extra = 0
    fields = ["descrizione", "ordine", "completato", "completato_da", "completato_at"]
    readonly_fields = ["completato", "completato_da", "completato_at"]


@admin.register(ScheduledTask)
class ScheduledTaskAdmin(admin.ModelAdmin):
    list_display = ["nome", "type", "deadline", "completed", "volontari_count"]
    list_filter = ["type", "completed", "deadline"]
    search_fields = ["nome"]
    filter_horizontal = ["volontari"]
    date_hierarchy = "deadline"
    inlines = [ChecklistItemInline]
    readonly_fields = ["completed", "completed_at", "notification_sent"]

    def get_form(self, request, obj=None, **kwargs):
        return solo_volontari_attivi(super().get_form(request, obj, **kwargs), obj)

    def volontari_count(self, obj):
        return obj.volontari.count()

    volontari_count.short_description = "Volontari"
