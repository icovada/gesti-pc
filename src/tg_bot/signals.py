"""Un volontario disattivato perde il collegamento con Telegram ed esce dal gruppo."""

from django.db import transaction
from django.dispatch import receiver

from volontario.signals import volontario_disattivato

from . import notify
from .models import TelegramUser


@receiver(volontario_disattivato)
def _scollega_telegram(sender, instance, **kwargs):
    # Scollegato, il bot lo tratta come un utente sconosciuto: niente comandi,
    # promemoria, risposte ai sondaggi né login. /start con il suo codice
    # fiscale viene rifiutato finché non torna attivo.
    utenti = TelegramUser.objects.filter(volontario=instance)
    telegram_ids = list(utenti.values_list("telegram_id", flat=True))
    if not telegram_ids:
        return
    utenti.update(volontario=None)
    transaction.on_commit(lambda: notify.espelli_dal_gruppo_background(telegram_ids))
