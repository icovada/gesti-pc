"""Testi per il bot: ricerca (/dove) e avvisi giornalieri (scadenze, scorte).

Funzioni sincrone: il bot le chiama con `sync_to_async`.
"""

from dataclasses import dataclass, field
from datetime import date
from html import escape

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from tg_bot.models import TelegramUser

from .models import Articolo, Giacenza, articoli_sotto_scorta

LIMITE_RISULTATI = 10


def url_completo(path: str) -> str:
    return f"{settings.SITE_URL.rstrip('/')}{path}"


def cerca(testo: str) -> tuple[list[Giacenza], int]:
    """Le prime righe che corrispondono e il totale."""
    qs = (
        Giacenza.objects.cerca(testo)
        .select_related("articolo", "vano__mobile__locale")
        .order_by("articolo__nome", "vano__mobile__locale__nome", "vano__mobile__nome")
    )
    return list(qs[:LIMITE_RISULTATI]), qs.count()


def riga_dove(g: Giacenza) -> str:
    """«Tenda PI88 ×2 — Magazzino › Scaffale B · 2-3» (HTML)."""
    if g.vano_id:
        dove = f"{g.vano.mobile.locale.nome} › {g.vano.etichetta}"
    else:
        dove = "da collocare"
    return f"• <b>{escape(g.descrizione)}</b> — {escape(dove)}"


def testo_dove(testo: str, righe: list[Giacenza], totale: int) -> str:
    if not righe:
        return f"🔍 Nessun materiale trovato per «{escape(testo)}»."
    parti = [f"🔍 <b>{escape(testo)}</b>\n"]
    parti += [riga_dove(g) for g in righe]
    if totale > len(righe):
        parti.append(f"\n…e altri {totale - len(righe)}: cerca nell'app.")
    return "\n".join(parti)


def vani_distinti(righe: list[Giacenza]) -> list:
    """I vani delle righe trovate, senza ripetizioni (per i pulsanti)."""
    visti, vani = set(), []
    for g in righe:
        if g.vano_id and g.vano_id not in visti:
            visti.add(g.vano_id)
            vani.append(g.vano)
    return vani


# --- Avvisi giornalieri ---------------------------------------------------------


@dataclass
class Avvisi:
    testo: str = ""
    destinatari: list[int] = field(default_factory=list)
    scadenze: list[tuple[str, str]] = field(default_factory=list)  # (pk, stato)
    scorte: list[str] = field(default_factory=list)  # pk degli articoli


def destinatari() -> list[int]:
    """Telegram ID di chi può movimentare il magazzino (gruppi, permessi o superuser)."""
    utenti = (
        get_user_model()
        .objects.with_perm("magazzino.movimenta", include_superusers=True)
        .filter(is_active=True)
    )
    return list(
        TelegramUser.objects.filter(
            volontario__user__in=utenti, volontario__attivo=True
        ).values_list("telegram_id", flat=True)
    )


def prepara_avvisi(oggi: date | None = None) -> Avvisi:
    """Cosa c'è da segnalare oggi, senza ripetere avvisi già inviati.

    Per ogni riga con scadenza: un avviso quando entra nel preavviso, uno quando
    scade. Per ogni articolo: un avviso quando scende sotto la scorta minima.
    """
    oggi = oggi or timezone.localdate()
    avvisi = Avvisi()
    righe_scadenza = []
    for g in (
        Giacenza.objects.in_scadenza(oggi)
        .select_related("articolo", "vano__mobile__locale")
        .order_by("scadenza")
    ):
        stato = g.stato_scadenza(oggi)
        gia = g.avviso_scadenza if g.avviso_scadenza_per == g.scadenza else ""
        if gia in (stato, Giacenza.Avviso.SCADUTO):
            continue
        avvisi.scadenze.append((g.pk, stato))
        verbo = "è scaduto il" if stato == Giacenza.Avviso.SCADUTO else "scade il"
        dove = (
            f"{g.vano.mobile.locale.nome} › {g.vano.etichetta}"
            if g.vano_id
            else "da collocare"
        )
        righe_scadenza.append(
            f"• <b>{escape(g.descrizione)}</b> {verbo} {g.scadenza:%d/%m/%Y} "
            f"— {escape(dove)}"
        )

    righe_scorta = []
    sotto = list(articoli_sotto_scorta())
    for a in sotto:
        if a.avviso_scorta_at:
            continue
        avvisi.scorte.append(a.pk)
        righe_scorta.append(
            f"• <b>{escape(a.nome)}</b>: {a.totale} {escape(a.unita)} "
            f"(minimo {a.scorta_minima})"
        )
    # Chi è tornato sopra la scorta minima potrà essere avvisato di nuovo.
    Articolo.objects.filter(avviso_scorta_at__isnull=False).exclude(
        pk__in=[a.pk for a in sotto]
    ).update(avviso_scorta_at=None)

    parti = []
    if righe_scadenza:
        parti.append("⏳ <b>Materiale in scadenza</b>\n" + "\n".join(righe_scadenza))
    if righe_scorta:
        parti.append("📉 <b>Sotto la scorta minima</b>\n" + "\n".join(righe_scorta))
    if parti:
        avvisi.testo = "📦 <b>Magazzino</b>\n\n" + "\n\n".join(parti)
        avvisi.destinatari = destinatari()
    return avvisi


@transaction.atomic
def segna_inviati(avvisi: Avvisi) -> None:
    for pk, stato in avvisi.scadenze:
        g = Giacenza.objects.filter(pk=pk).first()
        if g:
            g.avviso_scadenza = stato
            g.avviso_scadenza_per = g.scadenza
            g.save(update_fields=["avviso_scadenza", "avviso_scadenza_per"])
    Articolo.objects.filter(pk__in=avvisi.scorte).update(
        avviso_scorta_at=timezone.now()
    )
