import segno
from django.contrib import admin, messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from magazzino.models import Dotazione

from .models import (
    Badge,
    Certificazione,
    CertificazioneVolontarioMap,
    Oggetto,
    Organizzazione,
    TipoOggetto,
    TipoVeicolo,
    Veicolo,
    Volontario,
)

# Register your models here.


@admin.register(TipoVeicolo)
class TipoVeicoloAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    search_fields = ["tipo"]


@admin.register(Veicolo)
class VeicoloAdmin(admin.ModelAdmin):
    search_fields = ["targa"]


class VeicoloInline(admin.TabularInline):
    model = Veicolo
    extra = 1
    autocomplete_fields = ["tipo"]


@admin.register(TipoOggetto)
class TipoOggettoAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    search_fields = ["tipo"]


@admin.register(Oggetto)
class OggettoAdmin(admin.ModelAdmin):
    exclude = ["pkid"]
    search_fields = ["descrizione", "tipo"]


class CertificazioneVolontarioMapInline(admin.TabularInline):
    model = CertificazioneVolontarioMap
    extra = 1
    autocomplete_fields = ["fkcertificazione"]


class DotazioneInline(admin.TabularInline):
    model = Dotazione
    extra = 1
    autocomplete_fields = ["tipo"]
    fields = ["tipo", "taglia", "data_assegnazione", "data_restituzione", "note"]
    verbose_name = "Dotazione assegnata"
    verbose_name_plural = "Dotazioni assegnate"


def badge_qr(badge: Badge) -> segno.QRCode:
    # Livello di correzione M; segno lo alza da solo se non serve un QR più grande.
    return segno.make_qr(badge.get_public_url(), error="m")


class BadgeInline(admin.TabularInline):
    model = Badge
    extra = 0
    can_delete = False
    fields = ["link", "attivo", "created_at", "revocato_at"]
    readonly_fields = fields
    show_change_link = True

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="Badge")
    def link(self, obj):
        return format_html('<a href="{}">{}</a>', obj.get_absolute_url(), obj.token)


@admin.register(Badge)
class BadgeAdmin(admin.ModelAdmin):
    list_display = ["token", "volontario", "attivo", "created_at", "revocato_at"]
    list_filter = ["attivo"]
    search_fields = ["token", "volontario__nome", "volontario__cognome"]
    list_select_related = ["volontario"]
    fields = ["token", "volontario", "attivo", "created_at", "revocato_at", "qr_code"]
    readonly_fields = fields
    actions = ["revoca_badge"]

    def has_add_permission(self, request):
        # Si crea dall'elenco volontari ("Genera nuovo badge").
        return False

    def get_urls(self):
        return [
            path(
                "<path:object_id>/qr.<str:formato>",
                self.admin_site.admin_view(self.scarica_qr),
                name="volontario_badge_qr",
            ),
        ] + super().get_urls()

    def scarica_qr(self, request, object_id, formato):
        if formato not in ("svg", "png") or not self.has_view_permission(request):
            return HttpResponse(status=404)
        badge = get_object_or_404(Badge, pk=object_id)
        response = HttpResponse(
            content_type="image/svg+xml" if formato == "svg" else "image/png"
        )
        badge_qr(badge).save(
            response, kind=formato, scale=20 if formato == "png" else 10
        )
        nome = f"badge-{badge.volontario.cognome}-{badge.volontario.nome}-{badge.token}"
        response["Content-Disposition"] = f'attachment; filename="{nome}.{formato}"'
        return response

    @admin.display(description="QR code")
    def qr_code(self, obj):
        if obj is None or obj.pk is None:
            return "-"
        qr = badge_qr(obj)
        svg = qr.svg_inline(scale=5)
        return format_html(
            '<div style="background:#fff;display:inline-block;padding:8px">{}</div>'
            '<p><a href="{}">{}</a><br>QR versione {}, correzione {}</p>'
            '<p><a class="button" href="{}">Scarica SVG</a> '
            '<a class="button" href="{}">Scarica PNG</a></p>',
            mark_safe(svg),
            obj.get_absolute_url(),
            obj.get_public_url(),
            qr.designator.split("-")[0],
            qr.error,
            reverse("admin:volontario_badge_qr", args=[obj.pk, "svg"]),
            reverse("admin:volontario_badge_qr", args=[obj.pk, "png"]),
        )

    @admin.action(description="Revoca i badge selezionati")
    def revoca_badge(self, request, queryset):
        n = 0
        for badge in queryset.filter(attivo=True):
            badge.revoca()
            n += 1
        self.message_user(request, f"Badge revocati: {n}.", messages.SUCCESS)


@admin.register(Volontario)
class VolontarioAdmin(admin.ModelAdmin):
    list_display = [
        "codice_fiscale",
        "nome",
        "cognome",
        "fkorganizzazione",
        "data_di_nascita",
        "luogo_di_nascita",
        "attivo",
    ]
    readonly_fields = ["data_di_nascita", "luogo_di_nascita"]
    inlines = [CertificazioneVolontarioMapInline, DotazioneInline, BadgeInline]
    actions = ["genera_badge", "disattiva", "riattiva"]
    autocomplete_fields = ["fkorganizzazione"]
    search_fields = ["nome", "cognome", "codice_fiscale"]
    list_filter = ["attivo", "fkorganizzazione"]

    def get_fields(self, request, obj=None):
        fields = [
            "codice_fiscale",
            "nome",
            "cognome",
            "fkorganizzazione",
            "data_di_nascita",
            "luogo_di_nascita",
            "attivo",
            "data_uscita",
        ]
        # Only superusers can see/edit user link
        if request.user.is_superuser:
            fields.append("user")
        return fields

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change and "attivo" in form.changed_data and not obj.attivo:
            self._avvisa_dotazioni(request, [obj])

    def _avvisa_dotazioni(self, request, volontari):
        da_restituire = [
            str(v)
            for v in volontari
            if v.dotazioni.filter(data_restituzione__isnull=True).exists()
        ]
        if da_restituire:
            self.message_user(
                request,
                "Hanno ancora dotazioni da restituire: " + "; ".join(da_restituire),
                messages.WARNING,
            )

    @admin.action(description="Disattiva (ha lasciato l'organizzazione)")
    def disattiva(self, request, queryset):
        # save() su ogni volontario, non update(): serve a far partire la pulizia
        # (accesso web, gruppo Telegram, servizi futuri, ...).
        volontari = list(queryset.filter(attivo=True))
        for volontario in volontari:
            volontario.attivo = False
            volontario.save()
        self.message_user(
            request,
            f"Volontari disattivati: {len(volontari)}. Le ore registrate restano "
            "nei report.",
            messages.SUCCESS,
        )
        self._avvisa_dotazioni(request, volontari)

    @admin.action(description="Riattiva")
    def riattiva(self, request, queryset):
        volontari = list(queryset.filter(attivo=False))
        for volontario in volontari:
            volontario.attivo = True
            volontario.save()
        self.message_user(
            request,
            f"Volontari riattivati: {len(volontari)}. Per usare di nuovo il bot "
            "devono scrivere /start e il proprio codice fiscale.",
            messages.SUCCESS,
        )

    @admin.action(description="Genera nuovo badge (revoca i precedenti)")
    def genera_badge(self, request, queryset):
        for volontario in queryset:
            for vecchio in volontario.badge.filter(attivo=True):
                vecchio.revoca()
            Badge.objects.create(volontario=volontario)
        self.message_user(
            request,
            f"Badge generati: {queryset.count()}. Il QR code si scarica da "
            "Volontario › Badge.",
            messages.SUCCESS,
        )


@admin.register(Certificazione)
class CertificazioneAdmin(admin.ModelAdmin):
    search_fields = ["nome"]
    exclude = ["pkid"]


@admin.register(Organizzazione)
class OrganizzazioneAdmin(admin.ModelAdmin):
    search_fields = ["name"]
    exclude = ["pkid"]
    inlines = [VeicoloInline]
