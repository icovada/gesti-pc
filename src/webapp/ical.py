"""Feed iCalendar (RFC 5545) con gli impegni di un volontario.

Il feed è pensato per l'abbonamento da Google Calendar, Apple Calendario,
Outlook, ecc.: contiene i servizi confermati, quelli ancora da confermare
(sondaggio aperto, nessuna risposta) e le attività programmate assegnate.
Gli orari sono in UTC: le app li convertono nel fuso del dispositivo.
"""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from servizio.models import ScheduledTask, Servizio, VolontarioServizioMap

# Quanto indietro nel tempo includere gli impegni passati.
STORICO = timedelta(days=90)
# Durata usata quando un servizio non ha un orario di fine.
DURATA_PREDEFINITA = timedelta(hours=2)
# Le attività programmate hanno solo una scadenza: la mostriamo come un blocco breve.
DURATA_SCADENZA = timedelta(minutes=30)


def _escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Spezza le righe oltre 75 byte (RFC 5545 §3.1) senza tagliare caratteri UTF-8."""
    parts, current, size = [], "", 0
    for char in line:
        n = len(char.encode())
        if size + n > 75:
            parts.append(current)
            current, size = " ", 1
        current += char
        size += n
    parts.append(current)
    return "\r\n".join(parts)


def _dt(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _site() -> str:
    return settings.SITE_URL.rstrip("/")


def _event(
    uid: str,
    start: datetime,
    end: datetime,
    summary: str,
    description: str,
    status: str,
    stamp: datetime,
) -> list[str]:
    return [
        "BEGIN:VEVENT",
        f"UID:{uid}@{urlsplit(_site()).hostname or 'gesti-pc'}",
        f"DTSTAMP:{_dt(stamp)}",
        f"DTSTART:{_dt(start)}",
        f"DTEND:{_dt(end)}",
        f"SUMMARY:{_escape(summary)}",
        f"DESCRIPTION:{_escape(description)}",
        f"STATUS:{status}",
        f"URL:{_site()}{reverse('webapp:profilo_sezione', args=['servizi'])}",
        "END:VEVENT",
    ]


def _servizi(volontario, now: datetime) -> list[list[str]]:
    risposte = dict(
        VolontarioServizioMap.objects.filter(fkvolontario=volontario).values_list(
            "fkservizio_id", "risposta"
        )
    )
    eventi = []
    for s in Servizio.objects.filter(data_ora__gte=now - STORICO).select_related(
        "type"
    ):
        risposta = risposte.get(s.pk)
        if risposta == VolontarioServizioMap.Risposta.SI:
            summary, status = s.nome, "CONFIRMED"
            nota = "Hai dato la tua disponibilità."
        elif (
            risposta is None
            and s.data_ora >= now
            and s.send_message
            and not s.poll_closed
        ):
            summary, status = f"❓ {s.nome}", "TENTATIVE"
            if s.poll_id:
                nota = "Non hai ancora risposto: rispondi al sondaggio su Telegram."
            else:
                invio = timezone.localtime(max(s.invio_sondaggio, now))
                nota = (
                    "Il sondaggio di disponibilità arriverà su Telegram "
                    f"il {invio:%d/%m}."
                )
        else:
            continue  # ha risposto No, oppure non ha partecipato
        fine = (
            s.data_ora_fine
            if s.data_ora_fine and s.data_ora_fine > s.data_ora
            else None
        )
        righe = [f"Tipo: {s.type.nome}"] if s.type else []
        if fine is None:
            righe.append("Orario di fine non indicato.")
        righe.append(nota)
        eventi.append(
            _event(
                f"servizio-{s.pk}",
                s.data_ora,
                fine or s.data_ora + DURATA_PREDEFINITA,
                summary,
                "\n".join(righe),
                status,
                now,
            )
        )
    return eventi


def _attivita(volontario, now: datetime) -> list[list[str]]:
    eventi = []
    for t in ScheduledTask.objects.filter(
        volontari=volontario, deadline__gte=now - STORICO
    ):
        prefisso = "✅" if t.completed else "📋"
        descrizione = "\n".join(
            filter(None, [t.descrizione, "Attività programmata: questa è la scadenza."])
        )
        eventi.append(
            _event(
                f"attivita-{t.pk}",
                t.deadline - DURATA_SCADENZA,
                t.deadline,
                f"{prefisso} Scadenza: {t.nome}",
                descrizione,
                "CONFIRMED",
                now,
            )
        )
    return eventi


def calendario_volontario(volontario) -> str:
    now = timezone.now()
    righe = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//gesti-pc//Calendario volontario//IT",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(f'Protezione Civile — {volontario.nome}')}",
        "X-WR-TIMEZONE:Europe/Rome",
        "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    for evento in _servizi(volontario, now) + _attivita(volontario, now):
        righe.extend(evento)
    righe.append("END:VCALENDAR")
    return "\r\n".join(_fold(r) for r in righe) + "\r\n"
