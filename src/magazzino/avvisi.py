"""Testi per il bot: ricerca (/dove) e avvisi giornalieri (scadenze, scorte).

Funzioni sincrone: il bot le chiama con `sync_to_async`.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from html import escape

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from tg_bot.models import TelegramUser

from .models import Articolo, Giacenza, Oggetto, Prestito, articoli_sotto_scorta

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


def cerca_fuori(testo: str) -> list[Prestito]:
    """Prestiti aperti dell'articolo cercato: anche quello che non è sullo scaffale."""
    testo = testo.strip()
    return list(
        Prestito.objects.aperti()
        .filter(
            Q(articolo__nome__icontains=testo)
            | Q(articolo__categoria__nome__icontains=testo)
            | Q(matricola__icontains=testo)
        )
        .select_related("articolo", "volontario")[:LIMITE_RISULTATI]
    )


def cerca_oggetti(testo: str) -> list[Oggetto]:
    testo = testo.strip()
    return list(
        Oggetto.objects.filter(
            Q(articolo__nome__icontains=testo)
            | Q(articolo__categoria__nome__icontains=testo)
            | Q(matricola__icontains=testo)
            | Q(token__iexact=testo)
        )
        .select_related("articolo", "vano__mobile__locale")
        .prefetch_related("prestiti__volontario")[:LIMITE_RISULTATI]
    )


def riga_oggetto(o: Oggetto) -> str:
    if o.vano_id:
        dove = f"{o.vano.mobile.locale.nome} › {o.vano.etichetta}"
    else:
        aperti = [p for p in o.prestiti.all() if p.chiuso_at is None]
        if aperti:
            v = aperti[0].volontario
            dove = (
                f"in prestito a {v.nome} {v.cognome} dal {aperti[0].created_at:%d/%m}"
            )
        else:
            dove = "da collocare"
    stato = "" if o.pronto else f" ⚠️ {o.get_stato_display().lower()}"
    return f"• <b>{escape(o.nome)}</b> — {escape(dove)}{stato}"


def riga_fuori(p: Prestito) -> str:
    chi = f"{p.volontario.nome} {p.volontario.cognome}"
    return (
        f"• <b>{escape(p.descrizione)}</b> — in prestito a {escape(chi)} "
        f"dal {p.created_at:%d/%m}"
    )


def testo_dove(
    testo: str,
    righe: list[Giacenza],
    totale: int,
    fuori: list[Prestito] = (),
    oggetti: list[Oggetto] = (),
) -> str:
    # I prestiti di oggetti tracciati compaiono già tra gli oggetti.
    fuori = [p for p in fuori if not p.oggetto_id]
    if not righe and not fuori and not oggetti:
        return f"🔍 Nessun materiale trovato per «{escape(testo)}»."
    parti = [f"🔍 <b>{escape(testo)}</b>\n"]
    parti += [riga_oggetto(o) for o in oggetti]
    parti += [riga_dove(g) for g in righe]
    if totale > len(righe):
        parti.append(f"…e altri {totale - len(righe)}: cerca nell'app.")
    if fuori:
        parti.append("\n📤 <b>Fuori</b>")
        parti += [riga_fuori(p) for p in fuori]
    return "\n".join(parti)


def vani_distinti(righe: list[Giacenza]) -> list:
    """I vani delle righe trovate, senza ripetizioni (per i pulsanti)."""
    visti, vani = set(), []
    for g in righe:
        if g.vano_id and g.vano_id not in visti:
            visti.add(g.vano_id)
            vani.append(g.vano)
    return vani


def pulsanti_dove(righe: list[Giacenza], oggetti: list[Oggetto], massimo=5):
    """(testo, path) dei pulsanti della risposta a /dove: prima gli oggetti, poi i vani."""
    pulsanti = [(f"🏷️ {o.nome}", o.get_absolute_url()) for o in oggetti]
    pulsanti += [
        (f"📍 {v.etichetta}", v.get_absolute_url()) for v in vani_distinti(righe)
    ]
    return pulsanti[:massimo]


# --- Avvisi giornalieri ---------------------------------------------------------


@dataclass
class Avvisi:
    testo: str = ""
    destinatari: list[int] = field(default_factory=list)
    scadenze: list[tuple[str, str]] = field(default_factory=list)  # (pk, stato)
    scorte: list[str] = field(default_factory=list)  # pk degli articoli
    ritardi: list[str] = field(default_factory=list)  # pk dei prestiti
    da_sistemare: list[str] = field(default_factory=list)  # pk degli oggetti


def destinatari() -> list[int]:
    """Telegram ID di chi può movimentare il magazzino (gruppi, permessi o superuser)."""
    utenti_attivi = get_user_model().objects
    utenti = (
        utenti_attivi.with_perm("magazzino.movimenta", include_superusers=True)
        | utenti_attivi.with_perm("magazzino.manutieni", include_superusers=True)
    ).filter(is_active=True)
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

    righe_ritardo = []
    limite = timezone.now() - timedelta(days=settings.MAGAZZINO_PRESTITO_GIORNI)
    for p in (
        Prestito.objects.aperti()
        .filter(created_at__lte=limite, avviso_ritardo_at__isnull=True)
        .select_related("articolo", "volontario")
        .order_by("created_at")
    ):
        avvisi.ritardi.append(p.pk)
        righe_ritardo.append(riga_fuori(p))

    righe_sistemare = []
    for o in (
        Oggetto.objects.exclude(stato=Oggetto.Stato.PRONTO)
        .filter(avviso_stato_at__isnull=True)
        .select_related("articolo", "vano__mobile")
        .order_by("articolo__nome")
    ):
        avvisi.da_sistemare.append(o.pk)
        cosa = o.cosa_fare or "vedi la segnalazione"
        stato = "fuori uso" if o.stato == Oggetto.Stato.FUORI_USO else "da sistemare"
        righe_sistemare.append(f"• <b>{escape(o.nome)}</b> ({stato}): {escape(cosa)}")

    parti = []
    if righe_sistemare:
        parti.append("🔧 <b>Da sistemare</b>\n" + "\n".join(righe_sistemare))
    if righe_scadenza:
        parti.append("⏳ <b>Materiale in scadenza</b>\n" + "\n".join(righe_scadenza))
    if righe_scorta:
        parti.append("📉 <b>Sotto la scorta minima</b>\n" + "\n".join(righe_scorta))
    if righe_ritardo:
        parti.append(
            f"📤 <b>In prestito da più di {settings.MAGAZZINO_PRESTITO_GIORNI} "
            "giorni</b>\n" + "\n".join(righe_ritardo)
        )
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
    Prestito.objects.filter(pk__in=avvisi.ritardi).update(
        avviso_ritardo_at=timezone.now()
    )
    Oggetto.objects.filter(pk__in=avvisi.da_sistemare).update(
        avviso_stato_at=timezone.now()
    )


# --- Promemoria di rientro a fine servizio/attività ---------------------------------


def prepara_promemoria_prestiti(adesso=None) -> list[tuple[int, str, list]]:
    """(telegram_id, testo, pk dei prestiti) per chi ha ancora materiale preso per
    un servizio finito o un'attività scaduta o completata. Un promemoria per prestito."""
    adesso = adesso or timezone.now()
    finiti = (
        Prestito.objects.aperti()
        .filter(promemoria_at__isnull=True)
        .filter(
            Q(servizio__data_ora_fine__lte=adesso)
            | Q(task__deadline__lte=adesso)
            | Q(task__completed=True)
        )
        .select_related("articolo", "volontario__telegram_user", "servizio", "task")
        .order_by("volontario", "created_at")
    )
    per_volontario: dict = {}
    for p in finiti:
        per_volontario.setdefault(p.volontario, []).append(p)
    messaggi = []
    for volontario, elenco in per_volontario.items():
        tg_user = getattr(volontario, "telegram_user", None)
        if tg_user is None or not tg_user.is_linked:
            continue
        righe = [
            f"• <b>{escape(p.descrizione)}</b> ({escape(str(p.attivita))})"
            for p in elenco
        ]
        testo = (
            "📦 <b>Materiale da riportare in magazzino</b>\n\n"
            + "\n".join(righe)
            + "\n\nQuando lo rimetti a posto, registra il rientro dall'app."
        )
        messaggi.append((tg_user.telegram_id, testo, [p.pk for p in elenco]))
    return messaggi


def segna_promemoria(pks: list) -> None:
    Prestito.objects.filter(pk__in=pks).update(promemoria_at=timezone.now())
