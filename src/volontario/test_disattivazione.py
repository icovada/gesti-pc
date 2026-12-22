from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from servizio.models import (
    Incarico,
    ScheduledTask,
    Servizio,
    Timbratura,
    VolontarioServizioMap,
)
from tg_bot.models import TelegramUser
from webapp.models import CalendarioToken, PushSubscription

from .models import Badge, Volontario

VALID_CF = "RSSMRA90A01H501W"

User = get_user_model()


class DisattivazioneTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="mario")
        self.mario = Volontario.objects.create(
            codice_fiscale=VALID_CF, nome="Mario", cognome="Rossi", user=self.user
        )
        TelegramUser.objects.create(telegram_id=42, volontario=self.mario)
        self.badge = Badge.objects.create(volontario=self.mario)
        CalendarioToken.objects.create(volontario=self.mario)
        PushSubscription.objects.create(
            volontario=self.mario,
            endpoint="https://push.example/1",
            p256dh="x",
            auth="y",
        )

        now = timezone.now()
        self.passato = Servizio.objects.create(
            nome="Fiera",
            data_ora=now - timedelta(days=3),
            data_ora_fine=now - timedelta(days=3) + timedelta(hours=4),
            send_message=False,
        )
        self.futuro = Servizio.objects.create(
            nome="Sagra",
            data_ora=now + timedelta(days=3),
            data_ora_fine=now + timedelta(days=3, hours=4),
            send_message=False,
        )
        for servizio in (self.passato, self.futuro):
            VolontarioServizioMap.objects.create(
                fkvolontario=self.mario, fkservizio=servizio, risposta="si"
            )
        self.timbratura = Timbratura.objects.create(
            fkvolontario=self.mario,
            fkservizio=self.passato,
            clock_in=self.passato.data_ora,
            clock_out=self.passato.data_ora + timedelta(hours=3),
        )
        self.incarico = Incarico.objects.create(nome="Magazzino")
        self.incarico.volontari.add(self.mario)
        self.task_aperto = ScheduledTask.objects.create(
            nome="Controllo", deadline=now + timedelta(days=1)
        )
        self.task_chiuso = ScheduledTask.objects.create(
            nome="Inventario", deadline=now - timedelta(days=1), completed=True
        )
        self.task_aperto.volontari.add(self.mario)
        self.task_chiuso.volontari.add(self.mario)

    def disattiva(self):
        with (
            mock.patch("tg_bot.notify.espelli_dal_gruppo_background") as espelli,
            self.captureOnCommitCallbacks(execute=True),
        ):
            volontario = Volontario.objects.get(pk=VALID_CF)
            volontario.attivo = False
            volontario.save()
        return espelli

    def test_disattivazione_toglie_accessi_e_tiene_le_ore(self):
        espelli = self.disattiva()

        self.mario.refresh_from_db()
        self.assertEqual(self.mario.data_uscita, timezone.localdate())
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.badge.refresh_from_db()
        self.assertFalse(self.badge.attivo)

        # Telegram: scollegato ed espulso dal gruppo.
        self.assertIsNone(TelegramUser.objects.get(telegram_id=42).volontario)
        espelli.assert_called_once_with([42])

        self.assertFalse(PushSubscription.objects.exists())
        self.assertFalse(CalendarioToken.objects.exists())
        self.assertFalse(self.incarico.volontari.exists())
        self.assertFalse(self.task_aperto.volontari.exists())

        # Lo storico resta: ore, servizi passati, attività completate.
        self.assertTrue(Timbratura.objects.filter(pk=self.timbratura.pk).exists())
        self.assertEqual(
            list(VolontarioServizioMap.objects.values_list("fkservizio", flat=True)),
            [self.passato.pk],
        )
        self.assertTrue(self.task_chiuso.volontari.filter(pk=VALID_CF).exists())

    def test_salvataggio_senza_cambio_non_rifa_la_pulizia(self):
        with mock.patch("tg_bot.notify.espelli_dal_gruppo_background") as espelli:
            volontario = Volontario.objects.get(pk=VALID_CF)
            volontario.nome = "Marco"
            volontario.save()
        espelli.assert_not_called()
        self.assertTrue(TelegramUser.objects.get(telegram_id=42).is_linked)

    def test_riattivazione(self):
        self.disattiva()
        volontario = Volontario.objects.get(pk=VALID_CF)
        volontario.attivo = True
        volontario.save()

        volontario.refresh_from_db()
        self.assertIsNone(volontario.data_uscita)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_azione_admin(self):
        admin = User.objects.create_superuser(username="admin", password="x")
        self.client.force_login(admin)
        with mock.patch("tg_bot.notify.espelli_dal_gruppo_background") as espelli:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    "/admin/volontario/volontario/",
                    {"action": "disattiva", "_selected_action": [VALID_CF]},
                )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Volontario.objects.get(pk=VALID_CF).attivo)
        espelli.assert_called_once_with([42])
