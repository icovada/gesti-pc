import secrets

from django.conf import settings
from django.db import models
from django.urls import reverse

from volontario.models import Volontario


class PushSubscription(models.Model):
    """Iscrizione Web Push di un dispositivo (browser o app installata)."""

    volontario = models.ForeignKey(
        Volontario, on_delete=models.CASCADE, related_name="push_subscriptions"
    )
    endpoint = models.URLField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_success_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Dispositivo per notifiche"
        verbose_name_plural = "Dispositivi per notifiche"

    def __str__(self) -> str:
        return f"{self.volontario} — {self.user_agent[:60] or self.endpoint[:60]}"

    def as_subscription_info(self) -> dict:
        return {
            "endpoint": self.endpoint,
            "keys": {"p256dh": self.p256dh, "auth": self.auth},
        }


def _nuovo_token() -> str:
    return secrets.token_urlsafe(24)


class CalendarioToken(models.Model):
    """Link segreto al calendario iCal personale di un volontario.

    Le app di calendario scaricano il feed senza sessione: il token nell'URL è
    l'unica autenticazione. Rigenerarlo invalida il link precedente.
    """

    volontario = models.OneToOneField(
        Volontario, on_delete=models.CASCADE, related_name="calendario_token"
    )
    token = models.CharField(max_length=64, unique=True, default=_nuovo_token)
    created_at = models.DateTimeField(auto_now_add=True)
    last_access_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Link calendario"
        verbose_name_plural = "Link calendario"

    def __str__(self) -> str:
        return f"Calendario di {self.volontario}"

    def get_feed_url(self) -> str:
        path = reverse("webapp:calendario_feed", args=[self.token])
        return f"{settings.SITE_URL.rstrip('/')}{path}"

    def get_webcal_url(self) -> str:
        """Stesso URL con schema webcal://: apre "abbonati" nell'app calendario."""
        return "webcal://" + self.get_feed_url().split("://", 1)[1]

    def rigenera(self) -> None:
        self.token = _nuovo_token()
        self.save(update_fields=["token"])
