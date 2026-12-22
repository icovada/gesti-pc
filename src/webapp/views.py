import csv
import json
import logging
import uuid
from datetime import date, timedelta
from functools import wraps
from io import BytesIO
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from magazzino.models import Prestito
from servizio.models import Incarico, Servizio
from servizio.timbrature import (
    TimbraturaError,
    registra_entrata,
    registra_uscita,
    servizio_in_corso,
    termina_servizio,
    turni_aperti_per_servizio,
)
from tg_bot.models import TelegramUser

from . import push
from .forms import ServizioForm
from .ical import calendario_volontario
from .models import CalendarioToken, PushSubscription
from .reports import CATEGORIE, hours_report, personal_hours, timbrature_periodo
from .telegram_auth import validate_init_data

logger = logging.getLogger(__name__)

PRESETS = [
    ("mese", "Mese corrente"),
    ("3m", "Ultimi 3 mesi"),
    ("12m", "Ultimi 12 mesi"),
    ("anno", "Anno corrente"),
]


def webapp_view(view):
    """Pagina della web app: incorporabile in Telegram e protetta da login.

    Gli utenti non autenticati vedono una pagina "gate" che, dentro Telegram,
    si autentica in automatico con initData; nel browser rimanda al login web.
    """

    @xframe_options_exempt
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return render(request, "webapp/gate.html", status=401)
        return view(request, *args, **kwargs)

    return wrapper


# Permesso per il report ore; si assegna a utenti o gruppi dall'admin.
PERM_REPORT_ORE = "servizio.view_report_ore"


def permission_required(perm: str):
    """Come il decoratore di Django, ma mostra la pagina "accesso negato" della web app."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.has_perm(perm):
                return render(request, "webapp/forbidden.html", status=403)
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


# I membri di questo gruppo possono terminare i servizi in corso.
GRUPPO_COORDINATORE = "Coordinatore"


def is_coordinatore(user) -> bool:
    return user.groups.filter(name=GRUPPO_COORDINATORE).exists()


@require_POST
def telegram_auth(request):
    """Login automatico da Telegram Mini App tramite initData firmato."""
    user_data = validate_init_data(
        request.POST.get("init_data", ""), settings.TELEGRAM_BOT_TOKEN or ""
    )
    if user_data is None:
        return JsonResponse(
            {"ok": False, "error": "Dati Telegram non validi."}, status=403
        )

    tg_user = (
        TelegramUser.objects.select_related("volontario__user")
        .filter(telegram_id=user_data["id"])
        .first()
    )
    volontario = tg_user.volontario if tg_user else None
    if volontario is None:
        return JsonResponse(
            {
                "ok": False,
                "error": "Account non collegato. Usa /start nel bot per collegarlo.",
            },
            status=403,
        )
    if volontario.user is None or not volontario.user.is_active:
        return JsonResponse(
            {
                "ok": False,
                "error": "Account non abilitato. Contatta un amministratore.",
            },
            status=403,
        )

    login(request, volontario.user)
    return JsonResponse({"ok": True})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("landing")


@require_GET
def landing(request):
    """Pagina iniziale pubblica: logo e pulsante "Accedi con Telegram".

    Chi ha già una sessione va direttamente all'app (o alla pagina ?next=).
    """
    next_url = request.GET.get("next", "")
    if request.user.is_authenticated:
        if not url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            next_url = reverse("webapp:home")
        return redirect(next_url)
    login_url = reverse("login")
    if next_url:
        login_url += "?" + urlencode({"next": next_url})
    return render(request, "webapp/landing.html", {"login_url": login_url})


@webapp_view
def home(request):
    volontario = getattr(request.user, "volontario", None)
    context = {
        "volontario": volontario,
        "vapid_public_key": settings.VAPID_PUBLIC_KEY if push.is_configured() else "",
    }
    if volontario is not None:
        context.update(personal_hours(volontario, timezone.localdate()))
        if context["turno_aperto"] is None:
            context["servizio_in_corso"] = servizio_in_corso()
            context["incarichi"] = list(Incarico.per_volontario(volontario))
        context["prestiti_aperti"] = list(
            Prestito.objects.aperti()
            .filter(volontario=volontario)
            .select_related("articolo")
        )
    if is_coordinatore(request.user):
        context["servizi_aperti"] = turni_aperti_per_servizio()
    return render(request, "webapp/home.html", context)


@require_GET
@never_cache
def calendario_feed(request, token):
    """Feed iCal personale: niente sessione, il token nell'URL fa da credenziale."""
    link = get_object_or_404(
        CalendarioToken.objects.select_related("volontario"), token=token
    )
    now = timezone.now()
    # Le app aggiornano spesso: registriamo l'accesso al massimo una volta l'ora.
    if link.last_access_at is None or now - link.last_access_at > timedelta(hours=1):
        CalendarioToken.objects.filter(pk=link.pk).update(last_access_at=now)
    response = HttpResponse(
        calendario_volontario(link.volontario),
        content_type="text/calendar; charset=utf-8",
    )
    response["Content-Disposition"] = 'inline; filename="impegni.ics"'
    return response


@require_POST
@webapp_view
def calendario_rigenera(request):
    volontario = getattr(request.user, "volontario", None)
    if volontario is not None:
        link, created = CalendarioToken.objects.get_or_create(volontario=volontario)
        if not created:
            link.rigenera()
        messages.success(
            request,
            "Nuovo link creato: il vecchio non funziona più. "
            "Aggiorna l'abbonamento nella tua app calendario.",
        )
    return redirect("webapp:profilo_sezione", "servizi")


@require_POST
@webapp_view
def termina_servizio_view(request, pk):
    if not is_coordinatore(request.user):
        return render(request, "webapp/forbidden.html", status=403)
    servizio = get_object_or_404(Servizio, pk=pk)
    chiuse = termina_servizio(servizio)
    messages.success(
        request,
        f"Servizio {servizio.nome} terminato: registrata l'uscita di "
        f"{len(chiuse)} volontari.",
    )
    return redirect("webapp:home")


def _shift_months(d: date, months: int) -> date:
    total = d.year * 12 + (d.month - 1) + months
    return date(total // 12, total % 12 + 1, 1)


def _parse_range(params, today: date) -> tuple[date, date, str]:
    """Restituisce (inizio, fine, preset) dai parametri GET; default ultimi 12 mesi."""
    try:
        start = date.fromisoformat(params.get("da", ""))
        end = date.fromisoformat(params.get("a", ""))
        if start <= end:
            return start, end, ""
    except ValueError:
        pass

    preset = params.get("periodo", "12m")
    month_start = today.replace(day=1)
    if preset == "mese":
        return month_start, today, preset
    if preset == "3m":
        return _shift_months(month_start, -2), today, preset
    if preset == "anno":
        return today.replace(month=1, day=1), today, preset
    return _shift_months(month_start, -11), today, "12m"


@webapp_view
@permission_required(PERM_REPORT_ORE)
def report_ore(request):
    start, end, preset = _parse_range(request.GET, timezone.localdate())
    if request.GET.get("formato") == "xlsx":
        return _timbrature_xlsx(start, end)

    report = hours_report(start, end)

    if request.GET.get("formato") == "csv":
        return _report_csv(report)

    chart_data = {
        "categorie": [{"key": k, "label": label} for k, label in CATEGORIE],
        "mesi": report.mesi,
        "volontari": [
            {"nome": v.nome, "ore": round(v.ore, 2)} for v in report.per_volontario
        ],
    }
    return render(
        request,
        "webapp/report_ore.html",
        {
            "report": report,
            "presets": PRESETS,
            "preset": preset,
            "chart_data": chart_data,
            "categorie": CATEGORIE,
            "export_query": request.GET.urlencode(),
        },
    )


def _report_csv(report) -> HttpResponse:
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="ore_{report.start:%Y%m%d}_{report.end:%Y%m%d}.csv"'
    )
    response.write("﻿")  # BOM: Excel riconosce l'UTF-8
    writer = csv.writer(response, delimiter=";")
    writer.writerow(
        ["Codice fiscale", "Volontario", "Ore totali", "Turni"]
        + [label for _, label in CATEGORIE]
    )
    for v in report.per_volontario:
        writer.writerow(
            [v.codice_fiscale, v.nome, _fmt(v.ore), v.turni]
            + [_fmt(v.per_categoria[k]) for k, _ in CATEGORIE]
        )
    return response


def _fmt(hours: float) -> str:
    return f"{hours:.2f}".replace(".", ",")


XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _excel_datetime(dt):
    # Excel non gestisce i fusi orari: si scrive l'ora locale senza tzinfo.
    return timezone.localtime(dt).replace(tzinfo=None) if dt else None


def _timbrature_xlsx(start: date, end: date) -> HttpResponse:
    """Tutte le timbrature del periodo, una per riga."""
    timbrature = (
        timbrature_periodo(start, end)
        .select_related("fkvolontario", "fkservizio", "fkscheduled_task", "fkincarico")
        .order_by("clock_in")
    )
    wb = Workbook()
    ws = wb.active
    ws.title = "Registrazioni ore"
    ws.append(
        [
            "Codice fiscale",
            "Cognome",
            "Nome",
            "Entrata",
            "Uscita",
            "Ore",
            "Servizio",
            "Attività programmata",
            "Incarico",
            "Note",
            "Inserita a mano",
            "Modificata a mano il",
        ]
    )
    for t in timbrature:
        ore = t.duration / 60 if t.clock_out else None
        ws.append(
            [
                str(t.fkvolontario.codice_fiscale),
                t.fkvolontario.cognome,
                t.fkvolontario.nome,
                _excel_datetime(t.clock_in),
                _excel_datetime(t.clock_out),
                round(ore, 2) if ore is not None else None,
                t.fkservizio.nome if t.fkservizio else "",
                t.fkscheduled_task.nome if t.fkscheduled_task else "",
                t.fkincarico.nome if t.fkincarico else "",
                t.notes,
                "Sì" if t.inserita_manualmente else "No",
                _excel_datetime(t.modificata_at),
            ]
        )

    for col in ("D", "E", "L"):
        for cell in ws[col][1:]:
            cell.number_format = "DD/MM/YYYY HH:MM"
    for cell in ws["F"][1:]:
        cell.number_format = "0.00"
    widths = [18, 16, 16, 17, 17, 8, 30, 30, 30, 40, 15, 20]
    for i, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    buffer = BytesIO()
    wb.save(buffer)
    response = HttpResponse(buffer.getvalue(), content_type=XLSX_CONTENT_TYPE)
    response["Content-Disposition"] = (
        f'attachment; filename="registrazioni_ore_{start:%Y%m%d}_{end:%Y%m%d}.xlsx"'
    )
    return response


# --- Nuovo servizio -------------------------------------------------------------


@webapp_view
def servizio_nuovo(request):
    """Lo staff crea un servizio; il sondaggio parte dal segnale di `Servizio`."""
    if not request.user.is_staff:
        return render(request, "webapp/forbidden.html", status=403)
    if getattr(request.user, "volontario", None) is None:
        messages.error(request, "Il tuo utente non è associato a un volontario.")
        return redirect("webapp:home")

    form = ServizioForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            # Il sondaggio parte durante il salvataggio: se Telegram fallisce,
            # il servizio non viene creato.
            with transaction.atomic():
                servizio = form.save()
        except Exception:
            logger.exception("Creazione servizio dall'app fallita")
            form.add_error(
                None,
                "Non è stato possibile inviare il sondaggio su Telegram, quindi il "
                "servizio non è stato creato. Riprova tra qualche minuto.",
            )
            return render(request, "webapp/servizio_nuovo.html", {"form": form})
        logger.info("Servizio %s creato dall'app da %s", servizio.pk, request.user)
        if servizio.poll_id:
            esito = "il sondaggio di disponibilità è stato inviato nel gruppo."
        else:
            invio = timezone.localtime(servizio.invio_sondaggio)
            esito = (
                "il sondaggio di disponibilità sarà inviato nel gruppo il "
                f"{invio:%d/%m/%Y alle %H:%M}."
            )
        messages.success(request, f"Servizio «{servizio.nome}» creato: {esito}")
        return redirect("webapp:home")
    return render(request, "webapp/servizio_nuovo.html", {"form": form})


# --- Timbratura dall'app ------------------------------------------------------


def _incarico_scelto(volontario, valore: str | None) -> Incarico | None:
    """L'incarico scelto nel modulo di entrata, se assegnato al volontario."""
    if not valore:
        return None
    try:
        pk = uuid.UUID(valore)
    except ValueError:
        pk = None
    incarico = Incarico.per_volontario(volontario).filter(pk=pk).first() if pk else None
    if incarico is None:
        raise TimbraturaError("Questo incarico non ti è assegnato.")
    return incarico


@require_POST
@webapp_view
def timbra(request):
    volontario = getattr(request.user, "volontario", None)
    if volontario is None:
        messages.error(request, "Il tuo utente non è associato a un volontario.")
        return redirect("webapp:home")

    try:
        if request.POST.get("azione") == "uscita":
            entry = registra_uscita(volontario)
            minutes = int(entry.duration)
            messages.success(
                request,
                f"Uscita registrata alle {timezone.localtime(entry.clock_out):%H:%M} "
                f"· durata {minutes // 60}h {minutes % 60:02d}m. Grazie!",
            )
        else:
            incarico = _incarico_scelto(volontario, request.POST.get("incarico"))
            entry = registra_entrata(volontario, incarico=incarico)
            dove = f" per «{entry.attivita}»" if entry.attivita else ""
            messages.success(
                request,
                f"Entrata registrata alle {timezone.localtime(entry.clock_in):%H:%M}"
                f"{dove}. Buon lavoro!",
            )
    except TimbraturaError as e:
        messages.error(request, str(e))
    return redirect("webapp:home")


# --- PWA: manifest, service worker, notifiche push ----------------------------


@require_GET
def manifest(request):
    data = {
        "name": "GestiPC",
        "short_name": "GestiPC",
        "description": "Turni, timbrature e servizi dei volontari",
        "lang": "it",
        "start_url": "/app/",
        "scope": "/",
        "id": "/app/",
        "display": "standalone",
        "background_color": "#f4f4f2",
        "theme_color": "#2a78d6",
        "icons": [
            {
                "src": static("webapp/icons/icon-192.png"),
                "sizes": "192x192",
                "type": "image/png",
            },
            {
                "src": static("webapp/icons/icon-512.png"),
                "sizes": "512x512",
                "type": "image/png",
            },
            {
                "src": static("webapp/icons/maskable-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }
    return JsonResponse(data, content_type="application/manifest+json")


@require_GET
@never_cache
def service_worker(request):
    response = render(
        request,
        "webapp/sw.js",
        {
            "icon": static("webapp/icons/icon-192.png"),
            "badge": static("webapp/icons/badge-96.png"),
        },
        content_type="application/javascript",
    )
    # Servito da /app/ ma con scope sull'intero sito, così anche il login resta nell'app.
    response["Service-Worker-Allowed"] = "/"
    return response


def _json_body(request) -> dict:
    try:
        data = json.loads(request.body)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@require_POST
def push_subscribe(request):
    volontario = (
        getattr(request.user, "volontario", None)
        if request.user.is_authenticated
        else None
    )
    if volontario is None:
        return JsonResponse({"ok": False, "error": "Accesso richiesto."}, status=403)

    data = _json_body(request)
    keys = data.get("keys") or {}
    endpoint = data.get("endpoint", "")
    if not (
        endpoint.startswith("https://") and keys.get("p256dh") and keys.get("auth")
    ):
        return JsonResponse(
            {"ok": False, "error": "Iscrizione non valida."}, status=400
        )

    PushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={
            "volontario": volontario,
            "p256dh": keys["p256dh"],
            "auth": keys["auth"],
            "user_agent": request.headers.get("User-Agent", "")[:300],
        },
    )
    return JsonResponse({"ok": True})


@require_POST
def push_unsubscribe(request):
    if not request.user.is_authenticated:
        return JsonResponse({"ok": False}, status=403)
    PushSubscription.objects.filter(
        endpoint=_json_body(request).get("endpoint", ""),
        volontario__user=request.user,
    ).delete()
    return JsonResponse({"ok": True})


@require_POST
def push_test(request):
    """Invia una notifica di prova ai dispositivi dell'utente."""
    volontario = (
        getattr(request.user, "volontario", None)
        if request.user.is_authenticated
        else None
    )
    if volontario is None:
        return JsonResponse({"ok": False}, status=403)
    sent = push.send_push(
        str(volontario.pk),
        {
            "title": "🔔 Notifiche attive",
            "body": "Riceverai qui i promemoria di GestiPC.",
            "url": "/app/",
        },
        ttl=300,
    )
    return JsonResponse({"ok": sent > 0, "sent": sent})


@csrf_exempt
@require_POST
def push_action(request):
    """Pulsante di una notifica (dal service worker). Autorizzato dal token firmato."""
    return JsonResponse(push.esegui_azione(_json_body(request).get("token", "")))
