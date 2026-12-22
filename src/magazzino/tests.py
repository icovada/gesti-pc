import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from gesti_pc.tokens import ALFABETO
from servizio.models import Servizio
from tg_bot import bot
from tg_bot.models import TelegramUser
from volontario.models import Volontario

from . import avvisi, operazioni
from .models import (
    Articolo,
    Categoria,
    Dotazione,
    Giacenza,
    Locale,
    Mobile,
    Movimento,
    Oggetto,
    Prestito,
    TipoDotazione,
    Vano,
)

User = get_user_model()
D = Decimal


def crea_locale(**kw):
    dati = {"nome": "Magazzino", "larghezza": D("6"), "profondita": D("4")}
    dati.update(kw)
    return Locale.objects.create(**dati)


def crea_mobile(locale, **kw):
    dati = {
        "nome": "Scaffale A",
        "x": D("1"),
        "y": D("1"),
        "larghezza": D("1"),
        "profondita": D("0.5"),
        "altezza": D("2"),
        "righe": 3,
        "colonne": 2,
    }
    dati.update(kw)
    mobile = Mobile(locale=locale, **dati)
    mobile.full_clean()
    mobile.save()
    return mobile


def concedi(user, *codenames):
    for codename in codenames:
        user.user_permissions.add(
            Permission.objects.get(
                codename=codename, content_type__app_label="magazzino"
            )
        )


class LayoutTests(TestCase):
    def setUp(self):
        self.locale = crea_locale()

    def test_vani_creati_dalla_griglia(self):
        mobile = crea_mobile(self.locale)
        self.assertEqual(mobile.vani.count(), 6)
        vano = mobile.vani.get(riga=2, colonna=1)
        self.assertEqual(vano.etichetta, "Scaffale A · 2-1")
        self.assertEqual(len(vano.token), 8)
        self.assertTrue(vano.get_qr_url().endswith(f"/M/{vano.token}"))

    def test_crescere_e_ridurre_la_griglia(self):
        mobile = crea_mobile(self.locale)
        token = mobile.vani.get(riga=1, colonna=1).token
        mobile.righe, mobile.colonne = 4, 3
        mobile.save()
        self.assertEqual(mobile.vani.count(), 12)
        mobile.righe, mobile.colonne = 1, 1
        mobile.full_clean()
        mobile.save()
        self.assertEqual(list(mobile.vani.values_list("token", flat=True)), [token])

    def test_non_si_riduce_se_un_vano_tolto_e_pieno(self):
        mobile = crea_mobile(self.locale)
        vano = mobile.vani.get(riga=3, colonna=2)
        Giacenza.objects.create(
            articolo=Articolo.objects.create(nome="Torcia"), vano=vano
        )
        mobile.righe = 2
        with self.assertRaisesMessage(ValidationError, "3-2"):
            mobile.full_clean()
        with self.assertRaises(ProtectedError):
            mobile.save()  # anche senza clean il materiale non si perde

    def test_dentro_i_muri(self):
        with self.assertRaisesMessage(ValidationError, "esce dai muri"):
            crea_mobile(self.locale, x=D("0.3"))
        with self.assertRaisesMessage(ValidationError, "più alto"):
            crea_mobile(self.locale, altezza=D("3.5"))

    def test_sovrapposizione_con_rotazione(self):
        crea_mobile(self.locale)  # occupa x 0.5-1.5, y 0.75-1.25
        # Ruotato di 90° occupa x 1.55-2.05: non tocca.
        crea_mobile(self.locale, nome="B", x=D("1.80"), rotazione=90)
        with self.assertRaisesMessage(ValidationError, "si sovrappone"):
            crea_mobile(self.locale, nome="C", x=D("1.80"), y=D("1.6"), rotazione=0)

    def test_mobili_affiancati_si_toccano(self):
        crea_mobile(self.locale)
        crea_mobile(self.locale, nome="B", x=D("2"))


class OperazioniTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="magazziniere")
        locale = crea_locale()
        self.mobile = crea_mobile(locale)
        self.a1 = self.mobile.vani.get(riga=1, colonna=1)
        self.a2 = self.mobile.vani.get(riga=1, colonna=2)
        self.torcia = Articolo.objects.create(nome="Torcia")
        self.volontario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W", nome="Mario", cognome="Rossi"
        )

    def test_carico_somma_righe_identiche(self):
        operazioni.carica(self.torcia, self.a1, 3, self.user)
        operazioni.carica(self.torcia, self.a1, 2, self.user)
        operazioni.carica(self.torcia, self.a1, 1, self.user, scadenza=date(2030, 1, 1))
        self.assertEqual(self.torcia.giacenze.count(), 2)
        self.assertEqual(self.torcia.quantita_totale(), 6)
        self.assertEqual(Movimento.objects.filter(tipo="carico").count(), 3)

    def test_matricola_unica_e_quantita_uno(self):
        operazioni.carica(self.torcia, self.a1, 1, self.user, matricola="X1")
        with self.assertRaises(operazioni.OperazioneError):
            operazioni.carica(self.torcia, self.a2, 1, self.user, matricola="X1")
        with self.assertRaises(operazioni.OperazioneError):
            operazioni.carica(self.torcia, self.a2, 2, self.user, matricola="X2")

    def test_prelievo_non_va_sotto_zero(self):
        riga = operazioni.carica(self.torcia, self.a1, 2, self.user)
        with self.assertRaisesMessage(operazioni.OperazioneError, "solo 2"):
            operazioni.preleva(riga, 3, self.user)
        operazioni.preleva(
            riga, 2, self.user, volontario=self.volontario, note="Servizio"
        )
        self.assertFalse(Giacenza.objects.exists())  # riga a zero eliminata
        mov = Movimento.objects.get(tipo="prelievo")
        self.assertEqual(
            (mov.quantita, mov.da_vano, mov.volontario), (2, self.a1, self.volontario)
        )

    def test_spostamento_parziale_unisce_righe(self):
        riga = operazioni.carica(self.torcia, self.a1, 5, self.user)
        operazioni.carica(self.torcia, self.a2, 1, self.user)
        operazioni.sposta(riga, self.a2, 3, self.user)
        self.assertEqual(Giacenza.objects.get(vano=self.a1).quantita, 2)
        self.assertEqual(Giacenza.objects.get(vano=self.a2).quantita, 4)
        mov = Movimento.objects.get(tipo="spostamento")
        self.assertEqual((mov.da_vano, mov.a_vano, mov.quantita), (self.a1, self.a2, 3))

    def test_spostamento_oggetto_con_matricola(self):
        riga = operazioni.carica(self.torcia, None, 1, self.user, matricola="X1")
        operazioni.sposta(riga, self.a2, 1, self.user)
        riga.refresh_from_db()
        self.assertEqual(riga.vano, self.a2)
        with self.assertRaises(operazioni.OperazioneError):
            operazioni.sposta(riga, self.a2, 1, self.user)

    def test_rettifica(self):
        riga = operazioni.carica(self.torcia, self.a1, 5, self.user)
        operazioni.rettifica(riga, 3, self.user, note="Inventario")
        self.assertEqual(Movimento.objects.get(tipo="rettifica").quantita, -2)
        operazioni.rettifica(riga, 0, self.user, note="Perse")
        self.assertFalse(Giacenza.objects.exists())

    def test_consegna_e_ritiro_dotazione(self):
        tipo = TipoDotazione.objects.create(nome="Giacca")
        giacca = Articolo.objects.create(nome="Giacca AV", tipo_dotazione=tipo)
        riga = operazioni.carica(giacca, self.a1, 2, self.user, taglia="L")
        dotazione = operazioni.consegna_dotazione(riga, self.volontario, self.user)
        self.assertEqual((dotazione.tipo, dotazione.taglia), (tipo, "L"))
        self.assertTrue(dotazione.is_attivo)
        self.assertEqual(Giacenza.objects.get().quantita, 1)

        operazioni.ritira_dotazione(dotazione, self.a2, self.user)
        dotazione.refresh_from_db()
        self.assertFalse(dotazione.is_attivo)
        tornata = Giacenza.objects.get(vano=self.a2)
        self.assertEqual((tornata.articolo, tornata.taglia), (giacca, "L"))
        with self.assertRaises(operazioni.OperazioneError):
            operazioni.ritira_dotazione(dotazione, self.a2, self.user)
        self.assertEqual(
            list(
                Movimento.objects.order_by("created_at").values_list("tipo", flat=True)
            ),
            ["carico", "consegna", "restituzione"],
        )

    def test_consegna_solo_per_dotazioni(self):
        riga = operazioni.carica(self.torcia, self.a1, 1, self.user)
        with self.assertRaises(operazioni.OperazioneError):
            operazioni.consegna_dotazione(riga, self.volontario, self.user)

    def test_ritiro_senza_rimettere_e_articolo_creato(self):
        tipo = TipoDotazione.objects.create(nome="Stivali")
        dotazione = Dotazione.objects.create(
            volontario=self.volontario, tipo=tipo, data_assegnazione=date(2024, 1, 1)
        )
        operazioni.ritira_dotazione(
            dotazione, None, self.user, rimetti_in_magazzino=False
        )
        self.assertFalse(Giacenza.objects.exists())
        self.assertTrue(Articolo.objects.filter(tipo_dotazione=tipo).exists())


class ViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="mario")
        self.volontario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W",
            nome="Mario",
            cognome="Rossi",
            user=self.user,
        )
        self.locale = crea_locale()
        self.mobile = crea_mobile(self.locale)
        self.vano = self.mobile.vani.get(riga=1, colonna=1)
        self.torcia = Articolo.objects.create(
            nome="Torcia", categoria=Categoria.objects.create(nome="Illuminazione")
        )
        self.riga = operazioni.carica(self.torcia, self.vano, 4, self.user)
        self.client.force_login(self.user)

    def test_richiede_login(self):
        self.client.logout()
        response = self.client.get(reverse("magazzino:indice"))
        self.assertTemplateUsed(response, "webapp/gate.html")

    def test_ricerca(self):
        response = self.client.get(reverse("magazzino:indice"), {"q": "illumin"})
        self.assertContains(response, "Torcia ×4")
        self.assertContains(response, self.vano.get_3d_url())

    def test_pagina_vano_e_qr(self):
        response = self.client.get(self.vano.get_absolute_url())
        self.assertContains(response, "Torcia ×4")
        self.assertNotContains(response, "Preleva")  # senza permesso
        response = self.client.get(f"/m/{self.vano.token.lower()}")
        self.assertRedirects(response, self.vano.get_absolute_url())

    def test_frammento(self):
        response = self.client.get(
            self.vano.get_absolute_url(), headers={"X-Frammento": "1"}
        )
        self.assertTemplateUsed(response, "magazzino/_frammento.html")
        self.assertNotContains(response, "<html")

    def test_dati_json(self):
        dati = self.client.get(
            reverse("magazzino:locale_dati", args=[self.locale.pk])
        ).json()
        self.assertFalse(dati["modificabile"])
        vani = {v["token"]: v for v in dati["mobili"][0]["vani"]}
        self.assertEqual(len(vani), 6)
        self.assertEqual(vani[self.vano.token]["stato"], "pieno")
        self.assertIn("illuminazione", vani[self.vano.token]["contenuto"][0]["cerca"])

    def test_stato_scadenza_e_scorta(self):
        vano = self.mobile.vani.get(riga=2, colonna=1)
        kit = Articolo.objects.create(nome="Kit", scorta_minima=10)
        operazioni.carica(kit, vano, 1, self.user)
        vano2 = self.mobile.vani.get(riga=3, colonna=1)
        operazioni.carica(
            kit, vano2, 1, self.user, scadenza=date.today() - timedelta(days=1)
        )
        dati = self.client.get(
            reverse("magazzino:locale_dati", args=[self.locale.pk])
        ).json()
        stati = {v["token"]: v["stato"] for v in dati["mobili"][0]["vani"]}
        self.assertEqual(stati[vano.token], "scorta")
        self.assertEqual(stati[vano2.token], "scaduto")

    def test_operazioni_richiedono_permesso(self):
        url = reverse("magazzino:giacenza_azione", args=[self.riga.pk, "preleva"])
        self.assertEqual(self.client.post(url, {"quantita": 1}).status_code, 403)
        concedi(self.user, "movimenta")
        response = self.client.post(url, {"quantita": 5})
        self.assertContains(response, "minore o uguale a 4")
        response = self.client.post(url, {"quantita": 1, "note": "Servizio"})
        self.assertRedirects(response, self.vano.get_absolute_url())
        self.riga.refresh_from_db()
        self.assertEqual(self.riga.quantita, 3)
        self.assertEqual(
            Movimento.objects.get(tipo="prelievo").volontario, self.volontario
        )

    def test_sposta_dal_form(self):
        concedi(self.user, "movimenta")
        dest = self.mobile.vani.get(riga=3, colonna=2)
        url = reverse("magazzino:giacenza_azione", args=[self.riga.pk, "sposta"])
        response = self.client.post(url, {"vano": dest.token, "quantita": 4})
        self.assertRedirects(response, self.vano.get_absolute_url())
        self.assertEqual(Giacenza.objects.get().vano, dest)

    def test_carico_nuovo_articolo(self):
        concedi(self.user, "movimenta")
        response = self.client.post(
            reverse("magazzino:carico"),
            {"nuovo_articolo": "Estintore", "vano": self.vano.token, "quantita": 2},
        )
        self.assertRedirects(response, self.vano.get_absolute_url())
        self.assertEqual(Articolo.objects.get(nome="Estintore").quantita_totale(), 2)
        # Stesso nome: riusa l'articolo.
        self.client.post(
            reverse("magazzino:carico"),
            {"nuovo_articolo": "estintore", "quantita": 1},
        )
        self.assertEqual(Articolo.objects.filter(nome__iexact="estintore").count(), 1)

    def test_carico_articolo_o_nuovo(self):
        concedi(self.user, "movimenta")
        response = self.client.post(reverse("magazzino:carico"), {"quantita": 1})
        self.assertContains(response, "Scegli un articolo")

    def test_consegna_solo_dotazioni(self):
        concedi(self.user, "movimenta")
        url = reverse("magazzino:giacenza_azione", args=[self.riga.pk, "consegna"])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_editor_mobili(self):
        url = reverse("magazzino:mobile_nuovo", args=[self.locale.pk])
        corpo = {
            "nome": "B",
            "tipo": "armadio",
            "x": "4",
            "y": "2",
            "rotazione": 90,
            "larghezza": "1.2",
            "profondita": "0.6",
            "altezza": "2",
            "righe": 2,
            "colonne": 2,
        }

        def invia(u, c):
            return self.client.post(u, json.dumps(c), content_type="application/json")

        self.assertEqual(invia(url, corpo).status_code, 403)
        concedi(self.user, "gestisci_layout")
        risposta = invia(url, corpo).json()
        self.assertTrue(risposta["ok"])
        self.assertTrue(risposta["dati"]["modificabile"])
        nuovo = Mobile.objects.get(nome="B")
        self.assertEqual(nuovo.vani.count(), 4)

        # Sovrapposto all'altro mobile: errore leggibile.
        url_b = reverse("magazzino:mobile_salva", args=[self.locale.pk, nuovo.pk])
        risposta = invia(url_b, {**corpo, "x": "1", "y": "1"})
        self.assertEqual(risposta.status_code, 400)
        self.assertIn("si sovrappone", risposta.json()["errori"][0])

        # Non si elimina un mobile con materiale.
        url_el = reverse(
            "magazzino:mobile_elimina", args=[self.locale.pk, self.mobile.pk]
        )
        self.assertEqual(self.client.post(url_el).status_code, 400)
        url_el = reverse("magazzino:mobile_elimina", args=[self.locale.pk, nuovo.pk])
        self.assertTrue(self.client.post(url_el).json()["ok"])
        self.assertFalse(Mobile.objects.filter(pk=nuovo.pk).exists())

    def test_etichette(self):
        concedi(self.user, "gestisci_layout")
        response = self.client.get(
            reverse("magazzino:etichette"), {"mobili": str(self.mobile.pk)}
        )
        self.assertContains(response, "<svg", count=6)
        self.assertEqual(
            self.client.get(
                reverse("magazzino:etichette"), {"mobili": "x"}
            ).status_code,
            404,
        )

    def test_movimenti(self):
        response = self.client.get(reverse("magazzino:movimenti"), {"tipo": "carico"})
        self.assertContains(response, "Torcia")


@override_settings(
    MAGAZZINO_PREAVVISO_SCADENZA_GIORNI=30, SITE_URL="https://pc.example.org"
)
class AvvisiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="capo")
        concedi(self.user, "movimenta")
        volontario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W",
            nome="Mario",
            cognome="Rossi",
            user=self.user,
        )
        TelegramUser.objects.create(telegram_id=42, volontario=volontario)
        # Un utente senza permesso non riceve nulla.
        altro = Volontario.objects.create(
            codice_fiscale="VRDLGU85M01F205P",
            nome="Luigi",
            cognome="Verdi",
            user=User.objects.create_user(username="luigi"),
        )
        TelegramUser.objects.create(telegram_id=43, volontario=altro)
        self.oggi = date(2026, 6, 1)
        self.kit = Articolo.objects.create(nome="Kit primo soccorso", scorta_minima=3)
        self.riga = Giacenza.objects.create(
            articolo=self.kit, quantita=1, scadenza=self.oggi + timedelta(days=10)
        )

    def test_preavviso_poi_scaduto_senza_ripetere(self):
        a = avvisi.prepara_avvisi(self.oggi)
        self.assertEqual(a.destinatari, [42])
        self.assertIn("scade il 11/06/2026", a.testo)
        self.assertIn("Sotto la scorta minima", a.testo)
        avvisi.segna_inviati(a)
        self.assertEqual(avvisi.prepara_avvisi(self.oggi).testo, "")

        a = avvisi.prepara_avvisi(self.oggi + timedelta(days=11))
        self.assertIn("è scaduto il", a.testo)
        self.assertNotIn("scorta", a.testo)
        avvisi.segna_inviati(a)
        self.assertEqual(
            avvisi.prepara_avvisi(self.oggi + timedelta(days=40)).testo, ""
        )

    def test_nuova_scadenza_riapre_gli_avvisi(self):
        avvisi.segna_inviati(avvisi.prepara_avvisi(self.oggi))
        self.riga.scadenza = self.oggi + timedelta(days=20)
        self.riga.save()
        self.assertIn("scade il", avvisi.prepara_avvisi(self.oggi).testo)

    def test_scorta_torna_sopra_e_riscende(self):
        avvisi.segna_inviati(avvisi.prepara_avvisi(self.oggi))
        self.riga.quantita = 5
        self.riga.save()
        avvisi.prepara_avvisi(self.oggi)
        self.kit.refresh_from_db()
        self.assertIsNone(self.kit.avviso_scorta_at)
        self.riga.quantita = 1
        self.riga.save()
        self.assertIn("Sotto la scorta", avvisi.prepara_avvisi(self.oggi).testo)

    def test_testo_dove(self):
        locale = crea_locale()
        vano = crea_mobile(locale, nome="Scaffale B").vani.get(riga=2, colonna=1)
        Giacenza.objects.create(
            articolo=Articolo.objects.create(nome="Tenda PI88"), vano=vano, quantita=2
        )
        righe, totale = avvisi.cerca("tenda")
        self.assertEqual(totale, 1)
        self.assertIn(
            "<b>Tenda PI88 ×2</b> — Magazzino › Scaffale B · 2-1",
            avvisi.testo_dove("tenda", righe, totale),
        )
        self.assertEqual(avvisi.vani_distinti(righe), [vano])
        self.assertIn("Nessun materiale", avvisi.testo_dove("x", [], 0))


@override_settings(SITE_URL="https://pc.example.org")
class BotDoveTests(TestCase):
    def setUp(self):
        volontario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W", nome="Mario", cognome="Rossi"
        )
        TelegramUser.objects.create(telegram_id=42, volontario=volontario)
        vano = crea_mobile(crea_locale()).vani.first()
        Giacenza.objects.create(
            articolo=Articolo.objects.create(nome="Tenda"), vano=vano
        )
        self.vano = vano

    def _update(self, chat_type):
        update = MagicMock()
        update.effective_user.id = 42
        update.effective_chat.type = chat_type
        update.message.reply_text = AsyncMock()
        return update

    async def test_dove_privato_usa_mini_app(self):
        update = self._update("private")
        context = MagicMock(args=["tenda"])
        await bot.dove(update, context)
        kwargs = update.message.reply_text.call_args.kwargs
        pulsante = kwargs["reply_markup"].inline_keyboard[0][0]
        self.assertTrue(pulsante.web_app.url.endswith(self.vano.get_absolute_url()))
        self.assertIn("Tenda", update.message.reply_text.call_args.args[0])

    async def test_dove_gruppo_usa_link(self):
        update = self._update("supergroup")
        await bot.dove(update, MagicMock(args=["tenda"]))
        pulsante = update.message.reply_text.call_args.kwargs[
            "reply_markup"
        ].inline_keyboard[0][0]
        self.assertIsNone(pulsante.web_app)
        self.assertTrue(pulsante.url.endswith(self.vano.get_absolute_url()))

    async def test_dove_senza_testo(self):
        update = self._update("private")
        await bot.dove(update, MagicMock(args=[]))
        self.assertIn("/dove tenda", update.message.reply_text.call_args.args[0])


class TokenTests(TestCase):
    def test_vano_token_alfabeto(self):
        vano = crea_mobile(crea_locale()).vani.first()
        self.assertTrue(set(vano.token) <= set(ALFABETO))
        self.assertTrue(Vano.objects.filter(token=vano.token).exists())


class PrestitiTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group

        self.Group = Group
        self.locale = crea_locale()
        self.mobile = crea_mobile(self.locale)
        self.vano = self.mobile.vani.get(riga=1, colonna=1)
        self.tenda = Articolo.objects.create(nome="Tenda PI88", da_restituire=True)
        self.capo = User.objects.create_user(username="capo")
        self.riga = operazioni.carica(self.tenda, self.vano, 3, self.capo)
        self.user = User.objects.create_user(username="mario")
        self.mario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W",
            nome="Mario",
            cognome="Rossi",
            user=self.user,
        )
        self.luigi = Volontario.objects.create(
            codice_fiscale="VRDLGU85M01F205P", nome="Luigi", cognome="Verdi"
        )
        adesso = timezone.now()
        self.servizio = Servizio.objects.create(
            nome="Alluvione",
            data_ora=adesso - timedelta(hours=1),
            data_ora_fine=adesso + timedelta(hours=3),
        )
        self.url = reverse("magazzino:giacenza_azione", args=[self.riga.pk, "preleva"])
        self.client.force_login(self.user)

    def test_gruppo_magazziniere_creato(self):
        gruppo = self.Group.objects.get(name="Magazziniere")
        self.assertEqual(
            set(gruppo.permissions.values_list("codename", flat=True)),
            {
                "movimenta",
                "add_prestito",
                "change_prestito",
                "presta_ad_altri",
                "manutieni",
            },
        )

    def test_senza_permessi_non_si_prende(self):
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertNotContains(
            self.client.get(self.vano.get_absolute_url()), "Prendi in prestito"
        )

    def test_solo_prestito_per_se(self):
        concedi(self.user, "add_prestito")
        pagina = self.client.get(self.url)
        self.assertNotContains(pagina, "Per chi")  # niente prestiti ad altri
        self.assertNotContains(pagina, 'value="consumo"')  # né consumo
        self.assertContains(pagina, f'value="servizio:{self.servizio.pk}" selected')
        # Anche forzando i campi: va a nome suo e non può consumare.
        r = self.client.post(
            self.url,
            {"modo": "consumo", "quantita": 1, "volontario": self.luigi.pk},
        )
        self.assertContains(r, "opzione valida")
        self.assertFalse(Movimento.objects.filter(tipo="prelievo").exists())
        r = self.client.post(
            self.url,
            {
                "modo": "prestito",
                "quantita": 2,
                "volontario": self.luigi.pk,
                "attivita": f"servizio:{self.servizio.pk}",
            },
        )
        self.assertRedirects(r, self.vano.get_absolute_url())
        prestito = Prestito.objects.get()
        self.assertEqual(
            (
                prestito.volontario,
                prestito.servizio,
                prestito.quantita,
                prestito.da_vano,
            ),
            (self.mario, self.servizio, 2, self.vano),
        )
        self.riga.refresh_from_db()
        self.assertEqual(self.riga.quantita, 1)
        self.assertEqual(Movimento.objects.get(tipo="prestito").prestito, prestito)

    def test_solo_movimenta_consuma(self):
        concedi(self.user, "movimenta")
        r = self.client.post(self.url, {"quantita": 1})
        self.assertRedirects(r, self.vano.get_absolute_url())
        self.assertFalse(Prestito.objects.exists())
        self.assertEqual(Movimento.objects.get(tipo="prelievo").volontario, self.mario)

    def test_magazziniere_presta_ad_altri(self):
        self.user.groups.add(self.Group.objects.get(name="Magazziniere"))
        self.assertContains(self.client.get(self.url), "Per chi")
        r = self.client.post(
            self.url, {"modo": "prestito", "quantita": 1, "volontario": self.luigi.pk}
        )
        self.assertRedirects(r, self.vano.get_absolute_url())
        self.assertEqual(Prestito.objects.get().volontario, self.luigi)

    def test_rientro_parziale_e_persi(self):
        prestito = operazioni.presta(self.riga, 3, self.mario, self.capo)
        self.assertFalse(Giacenza.objects.exists())
        url = reverse("magazzino:prestito_rientro", args=[prestito.pk])
        # Chi ha il materiale registra il rientro senza permessi speciali.
        r = self.client.post(url, {"rientrati": 1, "persi": 0, "vano": self.vano.token})
        self.assertRedirects(r, self.vano.get_absolute_url())
        prestito.refresh_from_db()
        self.assertEqual(prestito.quantita, 2)
        self.assertTrue(prestito.aperto)
        r = self.client.post(url, {"rientrati": 1, "persi": 1, "vano": self.vano.token})
        self.assertContains(r, "Spiega cosa")
        altro = self.mobile.vani.get(riga=2, colonna=1)
        self.client.post(
            url, {"rientrati": 1, "persi": 1, "vano": altro.token, "note": "Strappata"}
        )
        prestito.refresh_from_db()
        self.assertFalse(prestito.aperto)
        self.assertEqual(Giacenza.objects.get(vano=self.vano).quantita, 1)
        self.assertEqual(Giacenza.objects.get(vano=altro).quantita, 1)
        self.assertEqual(Movimento.objects.get(tipo="perso").note, "Strappata")

    def test_rientro_di_altri_richiede_permesso(self):
        prestito = operazioni.presta(self.riga, 1, self.luigi, self.capo)
        url = reverse("magazzino:prestito_rientro", args=[prestito.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        concedi(self.user, "presta_ad_altri")
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_matricola_ricreata_al_rientro(self):
        radio = Articolo.objects.create(nome="Radio", da_restituire=True)
        riga = operazioni.carica(radio, self.vano, 1, self.capo, matricola="R-7")
        prestito = operazioni.presta(riga, 1, self.mario, self.capo)
        operazioni.rientra(prestito, 1, self.vano, self.capo)
        self.assertEqual(Giacenza.objects.get(articolo=radio).matricola, "R-7")
        with self.assertRaises(operazioni.OperazioneError):
            operazioni.rientra(prestito, 1, self.vano, self.capo)

    def test_elenchi(self):
        operazioni.presta(self.riga, 1, self.mario, self.capo, attivita=self.servizio)
        operazioni.presta(self.riga, 1, self.luigi, self.capo)
        r = self.client.get(reverse("magazzino:prestiti"))
        self.assertContains(r, "Luigi Verdi")
        self.assertContains(r, "Alluvione")
        r = self.client.get(reverse("magazzino:prestiti"), {"miei": "1"})
        self.assertNotContains(r, "Luigi Verdi")
        self.assertContains(self.client.get(reverse("webapp:home")), "Hai in prestito")
        self.assertContains(
            self.client.get(reverse("webapp:profilo_sezione", args=["dotazioni"])),
            "In prestito dal magazzino",
        )
        self.assertContains(
            self.client.get(self.vano.get_absolute_url()), "Fuori in prestito"
        )

    def test_dove_mostra_i_prestiti(self):
        operazioni.presta(self.riga, 3, self.mario, self.capo)
        righe, totale = avvisi.cerca("tenda")
        testo = avvisi.testo_dove("tenda", righe, totale, avvisi.cerca_fuori("tenda"))
        self.assertIn("in prestito a Mario Rossi", testo)

    def test_promemoria_a_fine_servizio(self):
        TelegramUser.objects.create(telegram_id=42, volontario=self.mario)
        operazioni.presta(self.riga, 1, self.mario, self.capo, attivita=self.servizio)
        self.assertEqual(avvisi.prepara_promemoria_prestiti(), [])
        dopo = self.servizio.data_ora_fine + timedelta(minutes=1)
        [(telegram_id, testo, pks)] = avvisi.prepara_promemoria_prestiti(dopo)
        self.assertEqual(telegram_id, 42)
        self.assertIn("Alluvione", testo)
        avvisi.segna_promemoria(pks)
        self.assertEqual(avvisi.prepara_promemoria_prestiti(dopo), [])

    @override_settings(MAGAZZINO_PRESTITO_GIORNI=14)
    def test_ritardo_ai_magazzinieri(self):
        self.user.groups.add(self.Group.objects.get(name="Magazziniere"))
        TelegramUser.objects.create(telegram_id=42, volontario=self.mario)
        prestito = operazioni.presta(self.riga, 1, self.luigi, self.capo)
        Prestito.objects.filter(pk=prestito.pk).update(
            created_at=timezone.now() - timedelta(days=15)
        )
        a = avvisi.prepara_avvisi()
        self.assertIn("da più di 14 giorni", a.testo)
        self.assertEqual(a.destinatari, [42])
        avvisi.segna_inviati(a)
        self.assertNotIn("prestito", avvisi.prepara_avvisi().testo)


class OggettiTests(TestCase):
    def setUp(self):
        self.locale = crea_locale()
        self.mobile = crea_mobile(self.locale)
        self.b23 = self.mobile.vani.get(riga=2, colonna=2)
        self.altro = self.mobile.vani.get(riga=1, colonna=1)
        self.capo = User.objects.create_user(username="capo")
        self.capo.groups.add(Group.objects.get(name="Magazziniere"))
        self.tagliasiepi = Articolo.objects.create(
            nome="Tagliasiepi",
            tracciato=True,
            da_restituire=True,
            manutenzione_dopo_uso=True,
            istruzioni_manutenzione="Rifornire la miscela, affilare le lame",
        )
        [self.ogg] = operazioni.carica(
            self.tagliasiepi, self.b23, 1, self.capo, matricola="TS-1"
        )
        self.user = User.objects.create_user(username="mario")
        self.mario = Volontario.objects.create(
            codice_fiscale="RSSMRA90A01H501W",
            nome="Mario",
            cognome="Rossi",
            user=self.user,
        )
        concedi(self.user, "add_prestito")
        self.client.force_login(self.user)

    def url(self, azione=None):
        if azione is None:
            return self.ogg.get_absolute_url()
        return reverse("magazzino:oggetto_azione", args=[self.ogg.token, azione])

    def test_carico_crea_oggetti_col_posto(self):
        self.assertEqual(
            (self.ogg.vano, self.ogg.posto, self.ogg.matricola),
            (self.b23, self.b23, "TS-1"),
        )
        self.assertFalse(Giacenza.objects.exists())
        altri = operazioni.carica(self.tagliasiepi, self.altro, 2, self.capo)
        self.assertEqual(len(altri), 2)
        self.assertNotEqual(altri[0].token, altri[1].token)

    def test_qr_porta_all_oggetto(self):
        r = self.client.get(f"/M/{self.ogg.token}")
        self.assertRedirects(r, self.url())
        r = self.client.get(f"/M/{self.b23.token}")
        self.assertRedirects(r, self.b23.get_absolute_url())

    def test_giro_completo_prendi_riponi_manutenzione(self):
        pagina = self.client.get(self.url())
        self.assertContains(pagina, "Prendilo")
        self.client.post(self.url("prendi"), {})
        self.ogg.refresh_from_db()
        self.assertIsNone(self.ogg.vano)
        prestito = self.ogg.prestito_aperto()
        self.assertEqual(prestito.volontario, self.mario)

        # Torno, scansiono: un tocco per rimetterlo al suo posto.
        pagina = self.client.get(self.url())
        self.assertContains(pagina, f"Rimettilo in {self.b23.etichetta}")
        r = self.client.post(self.url("riponi"), {"vano": self.b23.token})
        self.assertRedirects(r, self.url())
        self.ogg.refresh_from_db()
        self.assertEqual(self.ogg.vano, self.b23)
        self.assertFalse(self.ogg.prestito_aperto())
        # Manutenzione dopo l'uso: risulta da sistemare, con le istruzioni.
        self.assertEqual(self.ogg.stato, Oggetto.Stato.DA_SISTEMARE)
        pagina = self.client.get(self.url())
        self.assertContains(pagina, "affilare le lame")
        self.assertNotContains(pagina, "Manutenzione fatta")  # mario non può

        # Il magazziniere lo sistema.
        self.client.force_login(self.capo)
        self.assertEqual(
            self.client.post(self.url("manutenzione"), {"note": "Fatto"}).status_code,
            302,
        )
        self.ogg.refresh_from_db()
        self.assertTrue(self.ogg.pronto)
        self.assertEqual(
            list(
                self.ogg.movimenti.order_by("created_at").values_list("tipo", flat=True)
            ),
            ["carico", "prestito", "rientro", "segnalazione", "manutenzione"],
        )

    def test_da_sistemare_richiede_conferma_per_prenderlo(self):
        operazioni.segnala(self.ogg, self.capo, "Lama scheggiata")
        self.assertNotContains(self.client.get(self.url()), 'type="submit">Prendilo')
        r = self.client.post(self.url("prendi"), {})
        self.assertContains(r, "Lo prendo lo stesso")
        self.client.post(self.url("prendi"), {"consapevole": "on"})
        self.assertIsNotNone(self.ogg.prestito_aperto())

    def test_fuori_uso_non_si_presta(self):
        operazioni.segnala(self.ogg, self.capo, "Motore rotto", fuori_uso=True)
        with self.assertRaises(operazioni.OperazioneError):
            operazioni.presta_oggetto(self.ogg, self.mario, self.user)

    def test_riponi_altrove_con_problema(self):
        operazioni.presta_oggetto(self.ogg, self.mario, self.capo)
        self.tagliasiepi.manutenzione_dopo_uso = False
        self.tagliasiepi.save()
        self.client.post(
            self.url("riponi"), {"vano": self.altro.token, "problema": "Cavo rovinato"}
        )
        self.ogg.refresh_from_db()
        self.assertEqual(self.ogg.vano, self.altro)
        self.assertTrue(self.ogg.fuori_posto)
        self.assertEqual(self.ogg.nota_stato, "Cavo rovinato")

    def test_spostare_senza_prestito_richiede_movimenta(self):
        self.assertEqual(
            self.client.post(
                self.url("riponi"), {"vano": self.altro.token}
            ).status_code,
            403,
        )

    def test_metti_qui_da_scanner(self):
        operazioni.presta_oggetto(self.ogg, self.mario, self.capo)
        url = reverse("magazzino:vano_metti", args=[self.altro.token])
        r = self.client.post(
            url,
            {"codice": f"https://pc.example.org/M/{self.ogg.token}"},
            headers={"Accept": "application/json"},
        )
        self.assertEqual(
            r.json(),
            {"ok": True, "messaggio": f"{self.ogg.nome} → {self.altro.etichetta}"},
        )
        r = self.client.post(
            url, {"codice": "XXXXXXXX"}, headers={"Accept": "application/json"}
        )
        self.assertEqual(r.status_code, 400)
        # Ora è nel vano e non in prestito: mario non può spostarlo.
        r = self.client.post(
            reverse("magazzino:vano_metti", args=[self.b23.token]),
            {"codice": self.ogg.token},
            headers={"Accept": "application/json"},
        )
        self.assertIn("Non puoi spostare", r.json()["messaggio"])

    def test_vano_mostra_oggetti_e_assenti(self):
        operazioni.presta_oggetto(self.ogg, self.mario, self.capo)
        pagina = self.client.get(self.b23.get_absolute_url())
        self.assertContains(pagina, "con Mario Rossi")
        self.assertContains(pagina, "manca")

    def test_traccia_articolo_esistente(self):
        radio = Articolo.objects.create(nome="Radio")
        operazioni.carica(radio, self.altro, 2, self.capo)
        operazioni.carica(radio, self.b23, 1, self.capo, matricola="R-9")
        self.assertEqual(operazioni.traccia_articolo(radio), 3)
        self.assertFalse(Giacenza.objects.filter(articolo=radio).exists())
        self.assertEqual(radio.oggetti.get(matricola="R-9").posto, self.b23)
        self.assertEqual(operazioni.traccia_articolo(radio), 0)

    def test_dati_3d_e_avvisi(self):
        operazioni.segnala(self.ogg, self.capo)
        dati = self.client.get(
            reverse("magazzino:locale_dati", args=[self.locale.pk])
        ).json()
        vano = next(
            v for v in dati["mobili"][0]["vani"] if v["token"] == self.b23.token
        )
        self.assertEqual(vano["stato"], "manutenzione")
        self.assertIn(self.ogg.token.lower(), vano["contenuto"][0]["cerca"])
        TelegramUser.objects.create(
            telegram_id=7,
            volontario=Volontario.objects.create(
                codice_fiscale="VRDLGU85M01F205P",
                nome="Capo",
                cognome="Bianchi",
                user=self.capo,
            ),
        )
        a = avvisi.prepara_avvisi()
        self.assertIn("affilare le lame", a.testo)
        self.assertEqual(a.destinatari, [7])
        avvisi.segna_inviati(a)
        self.assertNotIn("Da sistemare", avvisi.prepara_avvisi().testo)

    def test_dove_e_etichette(self):
        operazioni.presta_oggetto(self.ogg, self.mario, self.capo)
        testo = avvisi.testo_dove(
            "tagliasiepi",
            [],
            0,
            avvisi.cerca_fuori("tagliasiepi"),
            avvisi.cerca_oggetti("tagliasiepi"),
        )
        self.assertIn("Tagliasiepi #TS-1</b> — in prestito a Mario Rossi", testo)
        self.assertEqual(testo.count("Tagliasiepi"), 1)  # non ripetuto tra i prestiti
        self.assertEqual(avvisi.pulsanti_dove([], [self.ogg])[0][1], self.url())
        url = reverse("magazzino:etichette")
        self.assertEqual(
            self.client.get(url, {"oggetti": str(self.ogg.pk)}).status_code, 403
        )
        self.client.force_login(self.capo)
        self.assertContains(
            self.client.get(url, {"oggetti": str(self.ogg.pk)}), self.ogg.token
        )
