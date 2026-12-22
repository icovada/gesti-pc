"""Segnali emessi quando un volontario lascia l'organizzazione o rientra.

`Volontario.save()` li invia quando il campo `attivo` cambia (dall'admin, dal
pulsante "Disattiva" o da codice): ogni app collega qui la propria pulizia
(account web, gruppo Telegram, notifiche, ...). Le timbrature non si toccano mai,
così le ore svolte restano nei report.
"""

from django.dispatch import Signal

# kwargs: instance (il Volontario, già salvato)
volontario_disattivato = Signal()
volontario_riattivato = Signal()


def _disattiva_account(sender, instance, **kwargs):
    """Blocca l'accesso al sito (anche le sessioni aperte) e revoca i badge."""
    if instance.user_id is not None:
        type(instance.user).objects.filter(pk=instance.user_id).update(is_active=False)
    for badge in instance.badge.filter(attivo=True):
        badge.revoca()


def _riattiva_account(sender, instance, **kwargs):
    if instance.user_id is not None:
        type(instance.user).objects.filter(pk=instance.user_id).update(is_active=True)


volontario_disattivato.connect(_disattiva_account, dispatch_uid="volontario_account")
volontario_riattivato.connect(_riattiva_account, dispatch_uid="volontario_account")
