from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from volontario.models import Volontario

from .models import Incarico, Servizio, Timbratura


class ServizioPollSignalTests(TestCase):
    """Tests for the poll-management signals on the Servizio model."""

    def setUp(self):
        self.data_ora = timezone.now() + timedelta(days=1)

    @patch("servizio.signals.send_availability_poll")
    def test_create_with_send_message_sends_poll(self, mock_send):
        with self.captureOnCommitCallbacks(execute=True):
            servizio = Servizio.objects.create(
                nome="Servizio A", data_ora=self.data_ora, send_message=True
            )

        mock_send.assert_called_once_with(servizio)

    @patch("servizio.signals.send_availability_poll")
    def test_create_without_send_message_does_not_send(self, mock_send):
        with self.captureOnCommitCallbacks(execute=True):
            Servizio.objects.create(
                nome="Servizio A", data_ora=self.data_ora, send_message=False
            )

        mock_send.assert_not_called()

    @patch("servizio.signals.send_availability_poll")
    def test_create_with_existing_poll_id_does_not_send(self, mock_send):
        with self.captureOnCommitCallbacks(execute=True):
            Servizio.objects.create(
                nome="Servizio A",
                data_ora=self.data_ora,
                send_message=True,
                poll_id="poll-1",
            )

        mock_send.assert_not_called()

    @patch("servizio.signals.send_availability_poll")
    def test_enabling_send_message_sends_poll(self, mock_send):
        servizio = Servizio.objects.create(
            nome="Servizio A", data_ora=self.data_ora, send_message=False
        )
        mock_send.reset_mock()

        servizio.send_message = True
        with self.captureOnCommitCallbacks(execute=True):
            servizio.save()

        mock_send.assert_called_once_with(servizio)

    @patch("servizio.signals.notify_poll_update")
    def test_content_change_posts_poll_update(self, mock_notify):
        servizio = Servizio.objects.create(
            nome="Servizio A",
            data_ora=self.data_ora,
            send_message=True,
            poll_id="poll-1",
            poll_message_id=123,
        )

        servizio.nome = "Servizio B"
        with self.captureOnCommitCallbacks(execute=True):
            servizio.save()

        mock_notify.assert_called_once_with(servizio, 123)

    @patch("servizio.signals.notify_poll_update")
    def test_data_ora_change_posts_poll_update(self, mock_notify):
        servizio = Servizio.objects.create(
            nome="Servizio A",
            data_ora=self.data_ora,
            send_message=True,
            poll_id="poll-1",
            poll_message_id=123,
        )

        servizio.data_ora = self.data_ora + timedelta(hours=2)
        with self.captureOnCommitCallbacks(execute=True):
            servizio.save()

        mock_notify.assert_called_once_with(servizio, 123)

    @patch("servizio.signals.notify_poll_update")
    def test_content_change_on_closed_poll_does_not_update(self, mock_notify):
        servizio = Servizio.objects.create(
            nome="Servizio A",
            data_ora=self.data_ora,
            send_message=True,
            poll_id="poll-1",
            poll_message_id=123,
            poll_closed=True,
        )

        servizio.nome = "Servizio B"
        with self.captureOnCommitCallbacks(execute=True):
            servizio.save()

        mock_notify.assert_not_called()

    @patch("servizio.signals.notify_poll_update")
    def test_content_change_without_poll_does_not_update(self, mock_notify):
        servizio = Servizio.objects.create(
            nome="Servizio A", data_ora=self.data_ora, send_message=False
        )

        servizio.nome = "Servizio B"
        with self.captureOnCommitCallbacks(execute=True):
            servizio.save()

        mock_notify.assert_not_called()

    @patch("servizio.signals.notify_poll_update")
    @patch("servizio.signals.send_availability_poll")
    def test_unrelated_change_does_not_trigger_poll(self, mock_send, mock_notify):
        servizio = Servizio.objects.create(
            nome="Servizio A",
            data_ora=self.data_ora,
            send_message=True,
            poll_id="poll-1",
            poll_message_id=123,
        )
        mock_send.reset_mock()

        servizio.notification_sent = True
        with self.captureOnCommitCallbacks(execute=True):
            servizio.save()

        mock_send.assert_not_called()
        mock_notify.assert_not_called()


class ServizioDelayedPollTests(TestCase):
    """Polls of servizi loaded in advance go out 14 days before (or at poll_send_date)."""

    def _crea(self, inizio, **kwargs):
        return Servizio.objects.create(
            nome="Servizio",
            data_ora=inizio,
            data_ora_fine=inizio + timedelta(hours=2),
            **kwargs,
        )

    @patch("servizio.signals.send_availability_poll")
    def test_near_servizio_sends_poll_on_create(self, mock_send):
        servizio = self._crea(timezone.now() + timedelta(days=3))
        mock_send.assert_called_once_with(servizio)

    @patch("servizio.signals.send_availability_poll")
    def test_far_servizio_does_not_send_on_create(self, mock_send):
        servizio = self._crea(timezone.now() + timedelta(days=60))
        mock_send.assert_not_called()
        self.assertEqual(
            servizio.invio_sondaggio, servizio.data_ora - timedelta(days=14)
        )

    @patch("servizio.signals.send_availability_poll")
    def test_explicit_send_date_in_past_sends(self, mock_send):
        servizio = self._crea(
            timezone.now() + timedelta(days=60),
            poll_send_date=timezone.now() - timedelta(minutes=1),
        )
        mock_send.assert_called_once_with(servizio)

    @patch("servizio.signals.send_availability_poll")
    def test_moving_send_date_into_past_sends_on_save(self, mock_send):
        servizio = self._crea(timezone.now() + timedelta(days=60))
        mock_send.assert_not_called()
        servizio.poll_send_date = timezone.now() - timedelta(minutes=1)
        servizio.save()
        mock_send.assert_called_once_with(servizio)

    @patch("servizio.signals.send_availability_poll")
    def test_editing_started_servizio_does_not_send(self, mock_send):
        servizio = self._crea(timezone.now() - timedelta(hours=1), send_message=False)
        servizio.send_message = True
        servizio.save()
        mock_send.assert_not_called()

    @patch("servizio.signals.send_availability_poll")
    def test_sondaggi_da_inviare(self, mock_send):
        now = timezone.now()
        dovuto = self._crea(now + timedelta(days=60))
        Servizio.objects.filter(pk=dovuto.pk).update(
            poll_send_date=now - timedelta(minutes=1)
        )
        automatico = self._crea(now + timedelta(days=20))
        Servizio.objects.filter(pk=automatico.pk).update(
            data_ora=now + timedelta(days=13)
        )
        self._crea(now + timedelta(days=60))  # non ancora
        self._crea(now + timedelta(days=61), send_message=False)
        self._crea(now + timedelta(days=62), poll_id="gia-inviato")
        vicino = self._crea(now + timedelta(days=30))
        Servizio.objects.filter(pk=vicino.pk).update(data_ora=now + timedelta(hours=6))

        self.assertEqual(set(Servizio.sondaggi_da_inviare(now)), {dovuto, automatico})

    def test_clean_rejects_send_date_after_start(self):
        inizio = timezone.now() + timedelta(days=30)
        servizio = Servizio(
            nome="Servizio",
            data_ora=inizio,
            data_ora_fine=inizio + timedelta(hours=2),
            poll_send_date=inizio,
        )
        with self.assertRaises(ValidationError) as ctx:
            servizio.clean()
        self.assertIn("poll_send_date", ctx.exception.message_dict)

    def test_clean_rejects_close_before_send(self):
        inizio = timezone.now() + timedelta(days=30)
        servizio = Servizio(
            nome="Servizio",
            data_ora=inizio,
            data_ora_fine=inizio + timedelta(hours=2),
            poll_send_date=inizio - timedelta(days=5),
            poll_close_date=inizio - timedelta(days=6),
        )
        with self.assertRaises(ValidationError) as ctx:
            servizio.clean()
        self.assertIn("poll_close_date", ctx.exception.message_dict)


class TimbraturaLinkConstraintTests(TestCase):
    def test_at_most_one_link(self):
        volontario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W", nome="Mario", cognome="Rossi"
        )
        servizio = Servizio.objects.create(
            nome="Sagra", data_ora=timezone.now(), send_message=False
        )
        incarico = Incarico.objects.create(nome="Gestione magazzino")
        Timbratura.objects.create(fkvolontario=volontario, fkincarico=incarico)
        with self.assertRaises(IntegrityError):
            Timbratura.objects.create(
                fkvolontario=volontario, fkservizio=servizio, fkincarico=incarico
            )


class ServizioOverlapTests(TestCase):
    def setUp(self):
        self.inizio = timezone.now() + timedelta(days=1)
        self.servizio = Servizio.objects.create(
            nome="Sagra",
            data_ora=self.inizio,
            data_ora_fine=self.inizio + timedelta(hours=4),
            send_message=False,
        )

    def test_overlapping_servizio_is_invalid(self):
        nuovo = Servizio(
            nome="Fiera",
            data_ora=self.inizio + timedelta(hours=2),
            data_ora_fine=self.inizio + timedelta(hours=6),
            send_message=False,
        )
        with self.assertRaises(ValidationError) as ctx:
            nuovo.full_clean()
        self.assertIn(self.servizio.get_admin_url(), str(ctx.exception))

    def test_editing_does_not_clash_with_itself(self):
        self.servizio.data_ora_fine = self.inizio + timedelta(hours=5)
        self.servizio.full_clean()

    def test_end_must_follow_start(self):
        self.servizio.data_ora_fine = self.inizio
        with self.assertRaises(ValidationError) as ctx:
            self.servizio.full_clean()
        self.assertIn("data_ora_fine", ctx.exception.message_dict)


class TimbraturaAdminDurataTests(TestCase):
    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_superuser(
                "admin", "admin@example.org", "pw"
            )
        )
        volontario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W", nome="Mario", cognome="Rossi"
        )
        inizio = timezone.now() - timedelta(days=1)
        self.breve, self.lunga, self.aperta = (
            Timbratura.objects.create(
                fkvolontario=volontario, clock_in=inizio, clock_out=fine
            )
            for fine in (
                inizio + timedelta(minutes=5),
                inizio + timedelta(hours=3),
                None,
            )
        )
        self.url = reverse("admin:servizio_timbratura_changelist")

    def risultati(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return list(response.context["cl"].result_list)

    def test_filtro_per_fascia_di_durata(self):
        for valore, attese in [
            ("lt10m", [self.breve]),
            ("1h-4h", [self.lunga]),
            ("gt12h", []),
            ("aperta", [self.aperta]),
        ]:
            with self.subTest(valore):
                self.assertEqual(self.risultati(durata=valore), attese)

    def test_colonna_durata_ordinabile(self):
        # Colonna 4 di list_display = durata; le timbrature aperte (NULL) vanno prima.
        self.assertEqual(self.risultati(o="4"), [self.aperta, self.breve, self.lunga])

    def test_durata_nella_pagina_di_modifica(self):
        response = self.client.get(
            reverse("admin:servizio_timbratura_change", args=[self.lunga.pk])
        )
        self.assertContains(response, "3h 0m")


class TimbraturaAdminFuoriOrarioTests(TestCase):
    def test_filtro_timbrature_fuori_orario_servizio(self):
        self.client.force_login(
            get_user_model().objects.create_superuser(
                "admin", "admin@example.org", "pw"
            )
        )
        volontario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W", nome="Mario", cognome="Rossi"
        )
        t0 = timezone.now() - timedelta(days=3)
        servizio = Servizio.objects.create(
            nome="Sagra",
            data_ora=t0,
            data_ora_fine=t0 + timedelta(hours=4),
            send_message=False,
        )

        def timbra(entrata, uscita, **link):
            return Timbratura.objects.create(
                fkvolontario=volontario,
                clock_in=t0 + timedelta(hours=entrata),
                clock_out=None if uscita is None else t0 + timedelta(hours=uscita),
                **link,
            )

        timbra(0, 4, fkservizio=servizio)  # puntuale
        timbra(-0.9, 4.9, fkservizio=servizio)  # entro il margine
        timbra(-2, -1.5)  # nessun servizio
        fuori = [
            timbra(-2, 4, fkservizio=servizio),  # entra 2 ore prima
            timbra(0, 6, fkservizio=servizio),  # esce 2 ore dopo
            timbra(6, None, fkservizio=servizio),  # aperta, dopo la fine
        ]

        response = self.client.get(
            reverse("admin:servizio_timbratura_changelist"), {"fuori_orario": "si"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.context["cl"].result_list, fuori)
