from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from servizio.models import ScheduledTask, Servizio, VolontarioServizioMap
from volontario.models import Volontario

from .ical import _fold
from .models import CalendarioToken

User = get_user_model()


@override_settings(SITE_URL="https://pc.example.org")
class CalendarioTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="mario")
        self.mario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W",
            nome="Mario",
            cognome="Rossi",
            user=self.user,
        )
        self.link = CalendarioToken.objects.create(volontario=self.mario)
        self.now = timezone.now()

    def servizio(self, nome, giorni, **kwargs):
        kwargs.setdefault("send_message", False)  # niente sondaggi Telegram nei test
        return Servizio.objects.create(
            nome=nome, data_ora=self.now + timedelta(days=giorni), **kwargs
        )

    def feed(self, token=None):
        return self.client.get(
            reverse("webapp:calendario_feed", args=[token or self.link.token])
        )

    def test_feed_requires_valid_token(self):
        self.assertEqual(self.feed("sbagliato").status_code, 404)

    def test_feed_contents(self):
        si = self.servizio("Presidio sagra", 120)
        VolontarioServizioMap.objects.create(
            fkvolontario=self.mario, fkservizio=si, risposta="si"
        )
        no = self.servizio("Esercitazione", 30)
        VolontarioServizioMap.objects.create(
            fkvolontario=self.mario, fkservizio=no, risposta="no"
        )
        attesa = self.servizio("Corso radio", 60)
        Servizio.objects.filter(pk=attesa.pk).update(send_message=True)
        self.servizio("Interno, senza sondaggio", 10)
        vecchio = self.servizio("Alluvione 2020", -400)
        VolontarioServizioMap.objects.create(
            fkvolontario=self.mario, fkservizio=vecchio, risposta="si"
        )
        task = ScheduledTask.objects.create(
            nome="Controllo estintori", deadline=self.now + timedelta(days=200)
        )
        task.volontari.add(self.mario)

        response = self.feed()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/calendar; charset=utf-8")
        body = response.content.decode()
        self.assertTrue(body.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertIn(f"UID:servizio-{si.pk}@pc.example.org", body)
        self.assertIn("SUMMARY:Presidio sagra\r\n", body)
        self.assertIn("SUMMARY:❓ Corso radio", body)
        self.assertIn("STATUS:TENTATIVE", body)
        self.assertIn("SUMMARY:📋 Scadenza: Controllo estintori", body)
        self.assertNotIn("Esercitazione", body)
        self.assertNotIn("Interno", body)
        self.assertNotIn("Alluvione", body)
        self.assertEqual(body.count("BEGIN:VEVENT"), 3)
        for line in body.split("\r\n"):
            self.assertLessEqual(len(line.encode()), 75)

        self.link.refresh_from_db()
        self.assertIsNotNone(self.link.last_access_at)

    def test_escape_and_fold(self):
        s = self.servizio("Servizio; con, virgole " + "è" * 60, 5)
        VolontarioServizioMap.objects.create(
            fkvolontario=self.mario, fkservizio=s, risposta="si"
        )
        body = self.feed().content.decode()
        unfolded = body.replace("\r\n ", "")
        self.assertIn("SUMMARY:Servizio\\; con\\, virgole " + "è" * 60, unfolded)
        self.assertEqual(_fold("a" * 75), "a" * 75)

    def test_profilo_shows_link(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("webapp:profilo_sezione", args=["servizi"]))
        self.assertContains(
            response,
            f"webcal://pc.example.org/app/calendario/{self.link.token}.ics",
        )

    def test_profilo_creates_link(self):
        self.link.delete()
        self.client.force_login(self.user)
        self.client.get(reverse("webapp:profilo_sezione", args=["servizi"]))
        self.assertTrue(CalendarioToken.objects.filter(volontario=self.mario).exists())

    def test_rigenera(self):
        vecchio = self.link.token
        self.client.force_login(self.user)
        response = self.client.post(reverse("webapp:calendario_rigenera"))
        self.assertRedirects(
            response, reverse("webapp:profilo_sezione", args=["servizi"])
        )
        self.link.refresh_from_db()
        self.assertNotEqual(self.link.token, vecchio)
        self.assertEqual(self.feed(vecchio).status_code, 404)
        self.assertEqual(self.feed().status_code, 200)
