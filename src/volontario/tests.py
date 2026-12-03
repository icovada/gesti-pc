from django.test import TestCase

from .codicefiscale import CodiceFiscale
from .models import Volontario

VALID_CF = "RSSMRA90A01H501W"
OTHER_CF = "VRDLGU85M01F205P"


class CodiceFiscaleEqualityTests(TestCase):
    def test_value_equality_and_hash(self):
        a, b = CodiceFiscale(VALID_CF), CodiceFiscale(VALID_CF.lower())
        self.assertEqual(a, b)
        self.assertEqual(hash(a), hash(b))
        self.assertNotEqual(a, CodiceFiscale(OTHER_CF))
        self.assertEqual(a, VALID_CF)
        self.assertEqual(hash(a), hash(VALID_CF))
        self.assertEqual(len({a, b, VALID_CF}), 1)
        self.assertNotEqual(a, 42)

    def test_model_instances_compare_by_codice_fiscale(self):
        Volontario.objects.create(
            codice_fiscale=VALID_CF, nome="Mario", cognome="Rossi"
        )
        loaded = Volontario.objects.get(pk=VALID_CF)
        again = Volontario.objects.get(pk=VALID_CF)
        self.assertEqual(loaded, again)
        self.assertEqual(len({loaded, again}), 1)
        # An unsaved instance with the same code (pk still a str) matches too.
        self.assertEqual(Volontario(codice_fiscale=VALID_CF), loaded)
        self.assertNotEqual(
            Volontario.objects.create(
                codice_fiscale=OTHER_CF, nome="Luigi", cognome="Verdi"
            ),
            loaded,
        )


class BadgePubblicoTests(TestCase):
    def setUp(self):
        from datetime import date

        from .models import (
            Badge,
            Certificazione,
            CertificazioneVolontarioMap,
            Organizzazione,
        )

        org = Organizzazione.objects.create(name="PC Roncello", telefono="039 123")
        self.volontario = Volontario.objects.create(
            codice_fiscale=VALID_CF, nome="Mario", cognome="Rossi", fkorganizzazione=org
        )
        cert = Certificazione.objects.create(nome="Antincendio boschivo")
        CertificazioneVolontarioMap.objects.create(
            fkvolontario=self.volontario,
            fkcertificazione=cert,
            data_conseguimento=date(2024, 3, 1),
        )
        self.badge = Badge.objects.create(volontario=self.volontario)

    def test_token_is_short_uppercase_crockford(self):
        from .models import BADGE_ALFABETO

        self.assertEqual(len(self.badge.token), 10)
        self.assertTrue(set(self.badge.token) <= set(BADGE_ALFABETO))

    def test_public_url_is_uppercase_for_alphanumeric_qr(self):
        url = self.badge.get_public_url()
        self.assertEqual(url, url.upper())
        self.assertTrue(url.endswith(f"/QR/{self.badge.token}"))

    def test_page_is_public_and_shows_basics_only(self):
        response = self.client.get(f"/QR/{self.badge.token}")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Badge valido")
        self.assertContains(response, "Mario Rossi")
        self.assertContains(response, "PC Roncello")
        self.assertContains(response, "Antincendio boschivo")
        self.assertContains(response, 'href="tel:039123"')
        self.assertNotContains(response, VALID_CF)
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")

    def test_lowercase_and_typos_are_accepted(self):
        typed = self.badge.token.lower().replace("0", "o").replace("1", "l")
        response = self.client.get(f"/qr/{typed}")
        self.assertEqual(response.status_code, 200)

    def test_revoked_badge_says_not_valid(self):
        self.badge.revoca()
        response = self.client.get(f"/QR/{self.badge.token}")
        self.assertEqual(response.status_code, 410)
        self.assertContains(response, "Badge non valido", status_code=410)
        self.assertNotContains(response, "Antincendio boschivo", status_code=410)

    def test_unknown_token_is_404(self):
        self.assertEqual(self.client.get("/QR/ZZZZZZZZZZ").status_code, 404)

    def test_admin_generates_badge_and_qr(self):
        from django.contrib.auth.models import User

        from .models import Badge

        admin_user = User.objects.create_superuser("admin", "a@example.org", "pw")
        self.client.force_login(admin_user)
        response = self.client.post(
            "/admin/volontario/volontario/",
            {"action": "genera_badge", "_selected_action": [VALID_CF]},
        )
        self.assertEqual(response.status_code, 302)
        self.badge.refresh_from_db()
        self.assertFalse(self.badge.attivo)
        nuovo = Badge.objects.get(volontario=self.volontario, attivo=True)

        response = self.client.get(f"/admin/volontario/badge/{nuovo.pk}/change/")
        self.assertContains(response, "<svg")
        response = self.client.get(f"/admin/volontario/badge/{nuovo.pk}/qr.png")
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertTrue(response.content.startswith(b"\x89PNG"))
