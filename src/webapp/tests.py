import hashlib
import hmac
import json
import time
from datetime import date, datetime, timedelta
from io import BytesIO
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from servizio.models import (
    Incarico,
    ScheduledTask,
    Servizio,
    ServizioType,
    Timbratura,
)
from tg_bot.models import TelegramUser
from volontario.models import Volontario

from .forms import PresenzaForm
from .reports import _categoria, hours_report, month_range
from .telegram_auth import validate_init_data
from .views import XLSX_CONTENT_TYPE, _parse_range

BOT_TOKEN = "123456:TEST-TOKEN"
VALID_CF = "RSSMRA90A01H501W"
OTHER_CF = "VRDLGU85M01F205P"

User = get_user_model()


def sign_init_data(fields: dict, bot_token: str = BOT_TOKEN) -> str:
    """Build an initData query string signed the way Telegram does."""
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, data_check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


def init_data_for(telegram_id: int, auth_date: int | None = None) -> str:
    return sign_init_data(
        {
            "auth_date": str(auth_date or int(time.time())),
            "query_id": "AAH",
            "user": json.dumps({"id": telegram_id, "first_name": "Mario"}),
        }
    )


def aware(*args) -> datetime:
    return timezone.make_aware(datetime(*args))


class ValidateInitDataTests(TestCase):
    def test_valid(self):
        user = validate_init_data(init_data_for(42), BOT_TOKEN)
        self.assertEqual(user["id"], 42)

    def test_wrong_token(self):
        self.assertIsNone(validate_init_data(init_data_for(42), "other:token"))

    def test_tampered(self):
        tampered = init_data_for(42).replace("42", "43")
        self.assertIsNone(validate_init_data(tampered, BOT_TOKEN))

    def test_expired(self):
        old = int(time.time()) - 2 * 24 * 3600
        self.assertIsNone(validate_init_data(init_data_for(42, old), BOT_TOKEN))

    def test_missing_hash_or_garbage(self):
        self.assertIsNone(validate_init_data("user=%7B%7D&auth_date=1", BOT_TOKEN))
        self.assertIsNone(validate_init_data("not a query", BOT_TOKEN))
        self.assertIsNone(validate_init_data("", BOT_TOKEN))


class WebappTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="mario")
        self.volontario = Volontario.objects.create(
            codice_fiscale=VALID_CF, nome="Mario", cognome="Rossi", user=self.user
        )
        TelegramUser.objects.create(telegram_id=42, volontario=self.volontario)


@override_settings(TELEGRAM_BOT_TOKEN=BOT_TOKEN)
class TelegramAuthViewTests(WebappTestCase):
    url = reverse("webapp:telegram_auth")

    def test_logs_in_linked_user(self):
        response = self.client.post(self.url, {"init_data": init_data_for(42)})
        self.assertEqual(response.json(), {"ok": True})
        self.assertEqual(self.client.get(reverse("webapp:home")).status_code, 200)

    def test_rejects_invalid_signature(self):
        response = self.client.post(self.url, {"init_data": "auth_date=1&hash=abc"})
        self.assertEqual(response.status_code, 403)

    def test_rejects_unlinked_telegram_user(self):
        response = self.client.post(self.url, {"init_data": init_data_for(99)})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()["ok"])


class AccessTests(WebappTestCase):
    def test_anonymous_gets_gate(self):
        response = self.client.get(reverse("webapp:home"))
        self.assertEqual(response.status_code, 401)
        self.assertTemplateUsed(response, "webapp/gate.html")
        # Embeddable inside Telegram Web's iframe.
        self.assertNotIn("X-Frame-Options", response.headers)

    def test_home_for_volunteer(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("webapp:home"))
        self.assertContains(response, "Ciao Mario")
        self.assertNotContains(response, "Report ore")

    def test_report_forbidden_without_permission(self):
        # Being staff is not enough: the report needs its own permission.
        self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        response = self.client.get(reverse("webapp:report_ore"))
        self.assertEqual(response.status_code, 403)
        home = self.client.get(reverse("webapp:home"))
        self.assertNotContains(home, reverse("webapp:report_ore"))

    def test_report_with_permission(self):
        self.user.user_permissions.add(
            Permission.objects.get(
                codename="view_report_ore", content_type__app_label="servizio"
            )
        )
        self.client.force_login(self.user)
        home = self.client.get(reverse("webapp:home"))
        self.assertContains(home, reverse("webapp:report_ore"))
        self.assertNotContains(home, "Admin</a>")  # admin link still needs is_staff
        Timbratura.objects.create(
            fkvolontario=self.volontario,
            clock_in=timezone.now() - timedelta(hours=3),
            clock_out=timezone.now() - timedelta(hours=1),
        )
        response = self.client.get(reverse("webapp:report_ore"))
        self.assertContains(response, "Mario Rossi")
        self.assertContains(response, "2h")

        csv_response = self.client.get(reverse("webapp:report_ore"), {"formato": "csv"})
        self.assertEqual(csv_response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("Mario Rossi;2,00;1", csv_response.content.decode())

        xlsx_response = self.client.get(
            reverse("webapp:report_ore"), {"formato": "xlsx"}
        )
        self.assertEqual(xlsx_response["Content-Type"], XLSX_CONTENT_TYPE)
        rows = list(
            load_workbook(BytesIO(xlsx_response.content)).active.iter_rows(
                values_only=True
            )
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][:3], (VALID_CF, "Rossi", "Mario"))
        self.assertEqual(rows[1][5], 2)


@patch("servizio.timbrature.invia_messaggi_servizio_terminato_background")
class TerminaServizioTests(WebappTestCase):
    def setUp(self):
        super().setUp()
        now = timezone.now()
        self.servizio = Servizio.objects.create(
            nome="Sagra",
            data_ora=now - timedelta(hours=3),
            data_ora_fine=now + timedelta(hours=2),
            send_message=False,
        )
        self.altro = Servizio.objects.create(
            nome="Fiera", data_ora=now - timedelta(hours=1), send_message=False
        )
        luigi = Volontario.objects.create(
            codice_fiscale=OTHER_CF, nome="Luigi", cognome="Verdi"
        )
        self.aperte = [
            Timbratura.objects.create(
                fkvolontario=vol,
                fkservizio=self.servizio,
                clock_in=now - timedelta(hours=2),
            )
            for vol in (self.volontario, luigi)
        ]
        self.altro_turno = Timbratura.objects.create(
            fkvolontario=Volontario.objects.create(
                codice_fiscale="BNCGNN80A01F205W", nome="Gianni", cognome="Bianchi"
            ),
            fkservizio=self.altro,
            clock_in=now - timedelta(minutes=30),
        )
        self.url = reverse("webapp:termina_servizio", args=[self.servizio.pk])
        self.client.force_login(self.user)

    def make_coordinatore(self):
        self.user.groups.add(Group.objects.create(name="Coordinatore"))

    def test_coordinatore_sees_open_servizi_and_volunteers(self, notify):
        self.make_coordinatore()
        response = self.client.get(reverse("webapp:home"))
        self.assertContains(response, "Termina servizio", count=2)
        self.assertContains(response, "Luigi Verdi")
        self.assertContains(response, "Gianni Bianchi")

    def test_termina_servizio_clocks_out_its_volunteers(self, notify):
        self.make_coordinatore()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.url)
        self.assertRedirects(response, reverse("webapp:home"))

        for t in self.aperte:
            t.refresh_from_db()
            self.assertIsNotNone(t.clock_out)
        self.altro_turno.refresh_from_db()
        self.assertIsNone(self.altro_turno.clock_out)
        self.servizio.refresh_from_db()
        self.assertEqual(self.servizio.data_ora_fine, self.aperte[0].clock_out)
        notify.assert_called_once_with([t.pk for t in self.aperte])

    def test_volunteer_cannot_terminate(self, notify):
        response = self.client.get(reverse("webapp:home"))
        self.assertNotContains(response, "Termina servizio")
        self.assertEqual(self.client.post(self.url).status_code, 403)
        self.assertFalse(Timbratura.objects.filter(clock_out__isnull=False).exists())


class HoursReportTests(TestCase):
    def setUp(self):
        self.mario = Volontario.objects.create(
            codice_fiscale=VALID_CF, nome="Mario", cognome="Rossi"
        )
        self.luigi = Volontario.objects.create(
            codice_fiscale=OTHER_CF, nome="Luigi", cognome="Verdi"
        )
        servizio = Servizio.objects.create(
            nome="Fiera", data_ora=aware(2026, 3, 1, 9), send_message=False
        )
        task = ScheduledTask.objects.create(
            nome="Controllo mezzi", deadline=aware(2026, 4, 30, 18)
        )
        entries = [
            (self.mario, aware(2026, 3, 1, 9), aware(2026, 3, 1, 13), servizio, None),
            (self.mario, aware(2026, 4, 2, 18), aware(2026, 4, 2, 19, 30), None, task),
            (self.luigi, aware(2026, 4, 5, 10), aware(2026, 4, 5, 11), None, None),
            # Outside the range.
            (self.luigi, aware(2026, 6, 1, 10), aware(2026, 6, 1, 20), None, None),
        ]
        for vol, cin, cout, srv, tsk in entries:
            Timbratura.objects.create(
                fkvolontario=vol,
                clock_in=cin,
                clock_out=cout,
                fkservizio=srv,
                fkscheduled_task=tsk,
            )
        # Still open: counted as open, not as hours.
        Timbratura.objects.create(fkvolontario=self.luigi, clock_in=aware(2026, 4, 9))

    def test_totals_and_breakdowns(self):
        report = hours_report(date(2026, 3, 1), date(2026, 5, 31))

        self.assertAlmostEqual(report.ore_totali, 6.5)
        self.assertEqual(report.turni, 3)
        self.assertEqual(report.volontari_attivi, 2)
        self.assertEqual(report.turni_aperti, 1)

        self.assertEqual(
            [m["label"] for m in report.mesi], ["mar 26", "apr 26", "mag 26"]
        )
        self.assertEqual(report.mesi[0]["servizio"], 4)
        self.assertEqual(report.mesi[1]["attivita"], 1.5)
        self.assertEqual(report.mesi[1]["altro"], 1)
        self.assertEqual(report.mesi[2]["servizio"], 0)

        mario, luigi = report.per_volontario
        self.assertEqual(mario.nome, "Mario Rossi")
        self.assertAlmostEqual(mario.ore, 5.5)
        self.assertEqual(mario.turni, 2)
        self.assertAlmostEqual(luigi.ore, 1)

    def test_end_date_is_inclusive(self):
        report = hours_report(date(2026, 4, 5), date(2026, 4, 5))
        self.assertAlmostEqual(report.ore_totali, 1)

    def test_month_range_crosses_year(self):
        self.assertEqual(
            month_range(date(2025, 11, 15), date(2026, 2, 1)),
            [(2025, 11), (2025, 12), (2026, 1), (2026, 2)],
        )


class ParseRangeTests(TestCase):
    today = date(2026, 10, 9)

    def test_default_last_12_months(self):
        self.assertEqual(
            _parse_range({}, self.today), (date(2025, 11, 1), self.today, "12m")
        )

    def test_presets(self):
        self.assertEqual(
            _parse_range({"periodo": "mese"}, self.today)[0], date(2026, 10, 1)
        )
        self.assertEqual(
            _parse_range({"periodo": "3m"}, self.today)[0], date(2026, 8, 1)
        )
        self.assertEqual(
            _parse_range({"periodo": "anno"}, self.today)[0], date(2026, 1, 1)
        )

    def test_custom_range_and_invalid(self):
        self.assertEqual(
            _parse_range({"da": "2026-01-10", "a": "2026-02-20"}, self.today),
            (date(2026, 1, 10), date(2026, 2, 20), ""),
        )
        # Reversed or malformed dates fall back to the default.
        self.assertEqual(
            _parse_range({"da": "2026-03-01", "a": "2026-01-01"}, self.today)[2], "12m"
        )
        self.assertEqual(_parse_range({"da": "x", "a": "y"}, self.today)[2], "12m")


class IncaricoTests(WebappTestCase):
    def setUp(self):
        super().setUp()
        self.magazzino = Incarico.objects.create(nome="Gestione magazzino")
        self.client.force_login(self.user)

    def form(self, **data):
        return PresenzaForm(data, volontario=self.volontario)

    def test_per_volontario_direct_group_and_inactive(self):
        self.assertFalse(Incarico.per_volontario(self.volontario).exists())
        self.magazzino.volontari.add(self.volontario)
        self.assertEqual(
            list(Incarico.per_volontario(self.volontario)), [self.magazzino]
        )

        gruppo = Group.objects.create(name="Magazzinieri")
        self.user.groups.add(gruppo)
        radio = Incarico.objects.create(nome="Radio")
        radio.gruppi.add(gruppo)
        # Assegnato sia direttamente sia tramite gruppo: compare una volta sola.
        self.magazzino.gruppi.add(gruppo)
        self.assertEqual(
            list(Incarico.per_volontario(self.volontario)), [self.magazzino, radio]
        )

        radio.attivo = False
        radio.save()
        self.assertEqual(
            list(Incarico.per_volontario(self.volontario)), [self.magazzino]
        )

    def test_per_volontario_without_user(self):
        senza_utente = Volontario.objects.create(
            codice_fiscale=OTHER_CF, nome="Luigi", cognome="Verdi"
        )
        self.magazzino.volontari.add(senza_utente)
        self.assertEqual(list(Incarico.per_volontario(senza_utente)), [self.magazzino])

    def test_form_hides_incarico_without_assignment(self):
        form = self.form()
        self.assertNotIn("fkincarico", form.fields)
        self.assertTrue(form.fields["fkservizio"].required)

    def test_form_accepts_incarico_without_servizio(self):
        self.magazzino.volontari.add(self.volontario)
        inizio = timezone.localtime() - timedelta(days=3)
        form = self.form(
            fkincarico=self.magazzino.pk,
            clock_in=inizio.strftime("%Y-%m-%dT%H:%M"),
            clock_out=(inizio + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
        )
        self.assertTrue(form.is_valid(), form.errors)
        entry = form.save()
        self.assertEqual(entry.fkincarico, self.magazzino)
        self.assertIsNone(entry.fkservizio)
        self.assertTrue(entry.inserita_manualmente)
        self.assertEqual(entry.attivita, "Gestione magazzino")

    def test_form_requires_exactly_one_link(self):
        self.magazzino.volontari.add(self.volontario)
        now = timezone.now()
        servizio = Servizio.objects.create(
            nome="Sagra", data_ora=now - timedelta(hours=3), send_message=False
        )
        orari = {
            "clock_in": timezone.localtime(now - timedelta(hours=3)).strftime(
                "%Y-%m-%dT%H:%M"
            ),
            "clock_out": timezone.localtime(now - timedelta(hours=1)).strftime(
                "%Y-%m-%dT%H:%M"
            ),
        }
        for scelta in (
            {},
            {"fkincarico": self.magazzino.pk, "fkservizio": servizio.pk},
        ):
            form = self.form(**orari, **scelta)
            self.assertFalse(form.is_valid())
            self.assertIn("Scegli un servizio o un incarico.", form.non_field_errors())

    def test_form_rejects_unassigned_incarico(self):
        self.magazzino.volontari.add(self.volontario)
        altro = Incarico.objects.create(nome="Radio")
        inizio = timezone.localtime() - timedelta(days=1)
        form = self.form(
            fkincarico=altro.pk,
            clock_in=inizio.strftime("%Y-%m-%dT%H:%M"),
            clock_out=(inizio + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"),
        )
        self.assertFalse(form.is_valid())
        self.assertIn("fkincarico", form.errors)

    def test_timbra_with_incarico(self):
        self.magazzino.volontari.add(self.volontario)
        home = self.client.get(reverse("webapp:home"))
        self.assertContains(home, "Gestione magazzino")

        self.client.post(
            reverse("webapp:timbra"),
            {"azione": "entrata", "incarico": str(self.magazzino.pk)},
        )
        entry = Timbratura.objects.get(fkvolontario=self.volontario)
        self.assertEqual(entry.fkincarico, self.magazzino)
        self.assertIsNone(entry.fkservizio)
        self.assertEqual(_categoria(entry), "incarico")

    def test_timbra_rejects_unassigned_incarico(self):
        for valore in (str(self.magazzino.pk), "non-un-uuid"):
            response = self.client.post(
                reverse("webapp:timbra"), {"azione": "entrata", "incarico": valore}
            )
            self.assertRedirects(response, reverse("webapp:home"))
        self.assertFalse(Timbratura.objects.exists())


class ServizioNuovoTests(WebappTestCase):
    url = reverse("webapp:servizio_nuovo")

    def setUp(self):
        super().setUp()
        self.user.is_staff = True
        self.user.save()
        self.client.force_login(self.user)
        self.inizio = timezone.localtime().replace(second=0, microsecond=0) + timedelta(
            days=2
        )

    def test_requires_staff(self):
        self.user.is_staff = False
        self.user.save()
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        home = self.client.get(reverse("webapp:home"))
        self.assertNotContains(home, reverse("webapp:servizio_nuovo"))

    def post(self, **extra):
        data = {
            "nome": "  Sagra   di paese ",
            "data_ora": self.inizio.strftime("%Y-%m-%dT%H:%M"),
            "data_ora_fine": (self.inizio + timedelta(hours=4)).strftime(
                "%Y-%m-%dT%H:%M"
            ),
            "invia_ora": "on",
            "chiusura_automatica": "on",
            **extra,
        }
        data = {k: v for k, v in data.items() if v is not None}
        return self.client.post(self.url, data)

    @patch("servizio.signals.send_availability_poll")
    def test_scheduled_send_defers_poll(self, mock_send):
        self.inizio += timedelta(days=60)
        invio = self.inizio - timedelta(days=10)
        response = self.post(
            invia_ora=None, poll_send_date=invio.strftime("%Y-%m-%dT%H:%M")
        )
        self.assertRedirects(response, reverse("webapp:home"))
        servizio = Servizio.objects.get()
        self.assertEqual(servizio.poll_send_date, invio)
        mock_send.assert_not_called()

    @patch("servizio.signals.send_availability_poll")
    def test_send_now_far_servizio_sends_poll(self, mock_send):
        self.inizio += timedelta(days=60)
        self.post()
        mock_send.assert_called_once_with(Servizio.objects.get())

    @patch("servizio.signals.send_availability_poll")
    def test_manual_close_date_is_stored(self, mock_send):
        chiusura = self.inizio - timedelta(days=1)
        response = self.post(
            chiusura_automatica=None,
            poll_close_date=chiusura.strftime("%Y-%m-%dT%H:%M"),
        )
        self.assertRedirects(response, reverse("webapp:home"))
        self.assertEqual(Servizio.objects.get().poll_close_date, chiusura)

    def test_close_date_ignored_when_automatic(self):
        with patch("servizio.signals.send_availability_poll"):
            self.post(
                poll_close_date=(self.inizio - timedelta(days=1)).strftime(
                    "%Y-%m-%dT%H:%M"
                )
            )
        self.assertIsNone(Servizio.objects.get().poll_close_date)

    def test_unchecked_send_now_requires_valid_time(self):
        fmt = "%Y-%m-%dT%H:%M"
        casi = [
            "",
            (timezone.localtime() - timedelta(hours=1)).strftime(fmt),
            (self.inizio + timedelta(hours=1)).strftime(fmt),
        ]
        for valore in casi:
            with self.subTest(valore=valore):
                response = self.post(invia_ora=None, poll_send_date=valore)
                self.assertIn("poll_send_date", response.context["form"].errors)
        self.assertFalse(Servizio.objects.exists())

    def altro(self, inizio, fine=None, nome="Fiera"):
        return Servizio.objects.create(
            nome=nome, data_ora=inizio, data_ora_fine=fine, send_message=False
        )

    def test_end_time_required(self):
        response = self.post(data_ora_fine="")
        self.assertIn("data_ora_fine", response.context["form"].errors)
        self.assertFalse(Servizio.objects.exists())

    def test_rejects_overlap_with_link(self):
        altro = self.altro(
            self.inizio + timedelta(hours=3), self.inizio + timedelta(hours=6)
        )
        response = self.post()
        self.assertContains(response, "già il servizio")
        self.assertContains(response, f'<a href="{altro.get_admin_url()}">Fiera</a>')
        self.assertEqual(Servizio.objects.count(), 1)

    def test_rejects_servizio_inside_another(self):
        self.altro(self.inizio - timedelta(hours=1), self.inizio + timedelta(hours=8))
        self.post()
        self.assertEqual(Servizio.objects.count(), 1)

    @patch("servizio.signals.send_availability_poll")
    def test_back_to_back_is_allowed(self, mock_send):
        self.altro(self.inizio - timedelta(hours=2), self.inizio)
        self.altro(
            self.inizio + timedelta(hours=4),
            self.inizio + timedelta(hours=6),
            nome="Dopo",
        )
        response = self.post()
        self.assertRedirects(response, reverse("webapp:home"))
        self.assertEqual(Servizio.objects.count(), 3)

    def test_legacy_servizio_without_end_blocks_its_day(self):
        self.altro(self.inizio - timedelta(minutes=30))
        self.post()
        self.assertEqual(Servizio.objects.count(), 1)

    def test_page_renders(self):
        ServizioType.objects.create(nome="Assistenza")
        response = self.client.get(self.url)
        self.assertContains(response, "Nuovo servizio")
        self.assertContains(response, "Assistenza")
        self.assertNotContains(response, "send_message")

    @patch("servizio.signals.send_availability_poll")
    def test_creates_servizio_and_sends_poll(self, mock_send):
        tipo = ServizioType.objects.create(nome="Assistenza")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post(type=tipo.pk)
        self.assertRedirects(response, reverse("webapp:home"))
        servizio = Servizio.objects.get()
        self.assertEqual(servizio.nome, "Sagra di paese")
        self.assertEqual(servizio.type, tipo)
        self.assertTrue(servizio.send_message)
        self.assertIsNone(servizio.poll_close_date)
        mock_send.assert_called_once_with(servizio)

    @patch("servizio.signals._send_poll", side_effect=RuntimeError("Telegram giù"))
    def test_telegram_failure_creates_nothing(self, mock_send):
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "servizio non è stato creato")
        self.assertFalse(Servizio.objects.exists())

    @patch("servizio.signals._send_poll")
    def test_stores_poll_ids(self, mock_send):
        mock_send.return_value = ("poll-9", 77)
        self.post()
        servizio = Servizio.objects.get()
        self.assertEqual((servizio.poll_id, servizio.poll_message_id), ("poll-9", 77))

    def test_rejects_invalid_times(self):
        fmt = "%Y-%m-%dT%H:%M"
        casi = [
            {"data_ora": (timezone.localtime() - timedelta(days=1)).strftime(fmt)},
            {"data_ora_fine": (self.inizio - timedelta(hours=1)).strftime(fmt)},
            {
                "chiusura_automatica": None,
                "poll_close_date": (self.inizio + timedelta(hours=1)).strftime(fmt),
            },
            {
                "chiusura_automatica": None,
                "poll_close_date": (timezone.localtime() - timedelta(hours=1)).strftime(
                    fmt
                ),
            },
            {"chiusura_automatica": None, "poll_close_date": ""},
            {"nome": "ab"},
        ]
        for extra in casi:
            with self.subTest(extra=extra):
                response = self.post(**extra)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].errors)
        self.assertFalse(Servizio.objects.exists())

    def test_requires_volontario(self):
        senza = User.objects.create_user(username="admin2", is_staff=True)
        self.client.force_login(senza)
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("webapp:home"))
