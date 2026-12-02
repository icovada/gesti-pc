from django.contrib import admin

from .models import CalendarioToken, PushSubscription


@admin.register(PushSubscription)
class PushSubscriptionAdmin(admin.ModelAdmin):
    list_display = ("volontario", "user_agent", "created_at", "last_success_at")
    list_select_related = ("volontario",)
    search_fields = ("volontario__nome", "volontario__cognome", "user_agent")
    readonly_fields = ("endpoint", "p256dh", "auth", "user_agent", "created_at")


@admin.register(CalendarioToken)
class CalendarioTokenAdmin(admin.ModelAdmin):
    list_display = ("volontario", "created_at", "last_access_at")
    list_select_related = ("volontario",)
    search_fields = ("volontario__nome", "volontario__cognome")
    readonly_fields = ("token", "created_at", "last_access_at")
