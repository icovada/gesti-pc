"""Pagine del magazzino nella web app (/app/magazzino/).

Le pagine si aprono da sole (QR, link del bot, browser senza WebGL) oppure dentro
il pannello della vista 3D: in quel caso la richiesta ha l'header `X-Frammento` e
il template usa `magazzino/_frammento.html` al posto della pagina completa.
"""

import json
from datetime import date

import segno
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Prefetch, Q, Sum
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_POST

from gesti_pc.tokens import normalizza_token
from webapp.views import permission_required, webapp_view

from . import operazioni
from .forms import (
    PERM_PRESTA_AD_ALTRI,
    CaricoForm,
    ConsegnaForm,
    LocaleForm,
    MobileForm,
    PrendiForm,
    RettificaForm,
    RientroForm,
    RientroPrestitoForm,
    SpostaForm,
    modi_prelievo,
)
from .models import (
    Articolo,
    Giacenza,
    Locale,
    Mobile,
    Movimento,
    Prestito,
    Vano,
    articoli_sotto_scorta,
)

PERM_MOVIMENTA = "magazzino.movimenta"
PERM_LAYOUT = "magazzino.gestisci_layout"


def _render(request, template, context=None, status=200):
    """Pagina completa, o solo il contenuto se richiesta dal pannello 3D."""
    context = dict(context or {})
    frammento = bool(request.headers.get("X-Frammento"))
    context["base_template"] = (
        "magazzino/_frammento.html" if frammento else "webapp/base.html"
    )
    context["frammento"] = frammento
    return render(request, template, context, status=status)


def _volontario(request):
    return getattr(request.user, "volontario", None)


def _vano_da_query(request) -> Vano | None:
    token = request.GET.get("vano")
    if not token:
        return None
    return Vano.objects.filter(token=normalizza_token(token)).first()


def _dopo(vano: Vano | None):
    if vano is not None:
        return redirect(vano.get_absolute_url())
    return redirect("magazzino:indice")


# --- Consultazione -------------------------------------------------------------


@webapp_view
def indice(request):
    q = request.GET.get("q", "").strip()
    risultati = None
    if q:
        risultati = (
            Giacenza.objects.cerca(q)
            .select_related("articolo", "vano__mobile__locale")
            .order_by("articolo__nome")[:100]
        )
    locali = Locale.objects.annotate(
        n_mobili=Count("mobili", distinct=True),
        pezzi=Sum("mobili__vani__giacenze__quantita"),
    )
    oggi = date.today()
    in_scadenza = (
        Giacenza.objects.in_scadenza(oggi)
        .select_related("articolo", "vano__mobile__locale")
        .order_by("scadenza")
    )
    return _render(
        request,
        "magazzino/indice.html",
        {
            "q": q,
            "risultati": risultati,
            "locali": locali,
            "da_collocare": Giacenza.objects.filter(vano__isnull=True).select_related(
                "articolo"
            ),
            "in_scadenza": in_scadenza,
            "sotto_scorta": articoli_sotto_scorta(),
            "n_fuori": Prestito.objects.aperti().count(),
            "miei_fuori": Prestito.objects.aperti()
            .filter(volontario=_volontario(request))
            .select_related("articolo")
            if _volontario(request)
            else [],
            "oggi": oggi,
        },
    )


@webapp_view
def locale_3d(request, pk):
    locale = get_object_or_404(Locale, pk=pk)
    # Elenco dei vani: alternativa testuale al 3D (e unica vista senza WebGL).
    mobili = locale.mobili.prefetch_related(
        Prefetch("vani", queryset=Vano.objects.annotate(n=Count("giacenze")))
    ).order_by("nome")
    return render(
        request, "magazzino/locale.html", {"locale": locale, "mobili": mobili}
    )


def _stato_vano(giacenze, sotto_scorta: set, oggi: date) -> str:
    if not giacenze:
        return "vuoto"
    stati = {g.stato_scadenza(oggi) for g in giacenze}
    if Giacenza.Avviso.SCADUTO in stati:
        return "scaduto"
    if Giacenza.Avviso.PREAVVISO in stati:
        return "scadenza"
    if any(g.articolo_id in sotto_scorta for g in giacenze):
        return "scorta"
    return "pieno"


def dati_locale(locale: Locale, user) -> dict:
    """Tutto quello che serve alla vista 3D, in una richiesta."""
    oggi = date.today()
    sotto_scorta = set(articoli_sotto_scorta().values_list("pk", flat=True))
    giacenze = Giacenza.objects.select_related("articolo__categoria").order_by(
        "articolo__nome"
    )
    mobili = locale.mobili.prefetch_related(
        Prefetch("vani__giacenze", queryset=giacenze)
    ).order_by("nome")
    return {
        "locale": {
            "id": str(locale.pk),
            "nome": locale.nome,
            "larghezza": float(locale.larghezza),
            "profondita": float(locale.profondita),
            "altezza": float(locale.altezza),
        },
        "mobili": [
            {
                "id": str(m.pk),
                "nome": m.nome,
                "tipo": m.tipo,
                "x": float(m.x),
                "y": float(m.y),
                "rotazione": m.rotazione,
                "larghezza": float(m.larghezza),
                "profondita": float(m.profondita),
                "altezza": float(m.altezza),
                "righe": m.righe,
                "colonne": m.colonne,
                "vani": [
                    {
                        "token": v.token,
                        "riga": v.riga,
                        "colonna": v.colonna,
                        "etichetta": v.etichetta,
                        "url": v.get_absolute_url(),
                        "stato": _stato_vano(
                            list(v.giacenze.all()), sotto_scorta, oggi
                        ),
                        "contenuto": [
                            {
                                "testo": g.descrizione,
                                # Testo in cui cercare dal 3D (minuscolo).
                                "cerca": " ".join(
                                    filter(
                                        None,
                                        [
                                            g.articolo.nome,
                                            g.articolo.categoria.nome
                                            if g.articolo.categoria
                                            else "",
                                            g.matricola,
                                            g.taglia,
                                        ],
                                    )
                                ).lower(),
                            }
                            for g in v.giacenze.all()
                        ],
                    }
                    for v in m.vani.all()
                ],
            }
            for m in mobili
        ],
        "modificabile": user.has_perm(PERM_LAYOUT),
    }


@webapp_view
def locale_dati(request, pk):
    locale = get_object_or_404(Locale, pk=pk)
    return JsonResponse(dati_locale(locale, request.user))


@webapp_view
def vano_pagina(request, token):
    token = normalizza_token(token)
    vano = get_object_or_404(Vano.objects.select_related("mobile__locale"), token=token)
    giacenze = vano.giacenze.select_related("articolo__tipo_dotazione")
    oggi = date.today()
    return _render(
        request,
        "magazzino/vano.html",
        {
            "vano": vano,
            "giacenze": [(g, g.stato_scadenza(oggi)) for g in giacenze],
            "fuori": Prestito.objects.aperti()
            .filter(da_vano=vano)
            .select_related("articolo", "volontario"),
            "puo_prendere": puo_prendere(request.user),
            "movimenti": Movimento.objects.filter(Q(da_vano=vano) | Q(a_vano=vano))
            .select_related("articolo", "volontario")
            .order_by("-created_at")[:10],
        },
    )


def vano_qr(request, token):
    """Destinazione del QR sull'etichetta (URL breve e maiuscolo)."""
    return redirect("magazzino:vano", token=normalizza_token(token))


@webapp_view
def movimenti(request):
    elenco = Movimento.objects.select_related(
        "articolo",
        "volontario",
        "utente",
        "da_vano__mobile__locale",
        "a_vano__mobile__locale",
    )
    q = request.GET.get("q", "").strip()
    if q:
        elenco = elenco.filter(
            Q(articolo__nome__icontains=q)
            | Q(volontario__nome__icontains=q)
            | Q(volontario__cognome__icontains=q)
            | Q(note__icontains=q)
            | Q(matricola__icontains=q)
        )
    tipo = request.GET.get("tipo", "")
    if tipo in Movimento.Tipo.values:
        elenco = elenco.filter(tipo=tipo)
    for campo, lookup in (
        ("dal", "created_at__date__gte"),
        ("al", "created_at__date__lte"),
    ):
        try:
            valore = date.fromisoformat(request.GET.get(campo, ""))
        except ValueError:
            continue
        elenco = elenco.filter(**{lookup: valore})
    pagina = Paginator(elenco, 50).get_page(request.GET.get("pagina"))
    return _render(
        request,
        "magazzino/movimenti.html",
        {"pagina": pagina, "q": q, "tipo": tipo, "tipi": Movimento.Tipo.choices},
    )


# --- Operazioni sulle giacenze ----------------------------------------------------


@webapp_view
@permission_required(PERM_MOVIMENTA)
def carico(request):
    vano = _vano_da_query(request)
    form = CaricoForm(request.POST or None, initial={"vano": vano})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            with transaction.atomic():
                articolo = d["articolo"] or Articolo.objects.create(
                    nome=d["nuovo_articolo"], categoria=d["categoria"]
                )
                riga = operazioni.carica(
                    articolo,
                    d["vano"],
                    d["quantita"],
                    request.user,
                    taglia=d["taglia"].strip(),
                    matricola=d["matricola"].strip(),
                    scadenza=d["scadenza"],
                    reso=d["reso"],
                    volontario=_volontario(request) if d["reso"] else None,
                    note=d["note"],
                )
        except operazioni.OperazioneError as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, f"Caricato: {riga.articolo} ×{d['quantita']}.")
            return _dopo(d["vano"])
    return _render(
        request,
        "magazzino/azione.html",
        {
            "form": form,
            "titolo": "Carico materiale",
            "pulsante": "Carica",
            "indietro": vano.get_absolute_url() if vano else None,
        },
    )


AZIONI = {
    "preleva": (PrendiForm, "Prendi materiale", "Prendi"),
    "sposta": (SpostaForm, "Sposta", "Sposta"),
    "rettifica": (RettificaForm, "Rettifica quantità", "Salva"),
    "consegna": (ConsegnaForm, "Consegna a un volontario", "Consegna"),
}


def puo_prendere(user) -> bool:
    """Prendere materiale richiede il permesso di prestito o di movimento."""
    return bool(modi_prelievo(user))


@webapp_view
def giacenza_azione(request, pk, azione):
    if azione not in AZIONI:
        raise Http404
    consentito = (
        puo_prendere(request.user)
        if azione == "preleva"
        else request.user.has_perm(PERM_MOVIMENTA)
    )
    if not consentito:
        return render(request, "webapp/forbidden.html", status=403)
    giacenza = get_object_or_404(
        Giacenza.objects.select_related("articolo", "vano__mobile__locale"), pk=pk
    )
    if azione == "consegna" and not giacenza.articolo.tipo_dotazione_id:
        raise Http404
    classe, titolo, pulsante = AZIONI[azione]
    if azione == "preleva":
        form = classe(giacenza, request.user, request.POST or None)
    else:
        form = classe(giacenza, request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            if azione == "preleva" and d["modo"] == "prestito":
                prestito = operazioni.presta(
                    giacenza,
                    d["quantita"],
                    d["volontario"],
                    request.user,
                    attivita=d["attivita"],
                    note=d["note"],
                )
                esito = (
                    f"In prestito a {prestito.volontario.nome} "
                    f"{prestito.volontario.cognome}: {giacenza.articolo} "
                    f"×{d['quantita']}. Ricordati di registrarne il rientro."
                )
            elif azione == "preleva":
                nota = d["note"]
                if d["attivita"]:
                    nota = f"{d['attivita']}" + (f" — {nota}" if nota else "")
                operazioni.preleva(
                    giacenza,
                    d["quantita"],
                    request.user,
                    volontario=d["volontario"],
                    note=nota[:200],
                )
                esito = f"Prelevato: {giacenza.articolo} ×{d['quantita']}."
            elif azione == "sposta":
                quantita = 1 if giacenza.matricola else d["quantita"]
                operazioni.sposta(
                    giacenza, d["vano"], quantita, request.user, note=d["note"]
                )
                dove = d["vano"] or "da collocare"
                esito = f"Spostato: {giacenza.articolo} ×{quantita} in {dove}."
            elif azione == "rettifica":
                operazioni.rettifica(
                    giacenza, d["quantita"], request.user, note=d["note"]
                )
                esito = f"Quantità di {giacenza.articolo} corretta a {d['quantita']}."
            else:
                operazioni.consegna_dotazione(
                    giacenza,
                    d["volontario"],
                    request.user,
                    data=d["data"],
                    note=d["note"],
                )
                esito = (
                    f"Consegnato {giacenza.articolo} a "
                    f"{d['volontario'].nome} {d['volontario'].cognome}."
                )
        except operazioni.OperazioneError as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, esito)
            return _dopo(giacenza.vano)
    return _render(
        request,
        "magazzino/azione.html",
        {
            "form": form,
            "giacenza": giacenza,
            "titolo": titolo,
            "pulsante": pulsante,
            "indietro": giacenza.vano.get_absolute_url() if giacenza.vano else None,
        },
    )


@webapp_view
@permission_required(PERM_MOVIMENTA)
def rientro(request):
    """Un volontario riporta una dotazione personale."""
    vano = _vano_da_query(request)
    form = RientroForm(request.POST or None, initial={"vano": vano})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            operazioni.ritira_dotazione(
                d["dotazione"],
                d["vano"],
                request.user,
                data=d["data"],
                rimetti_in_magazzino=d["rimetti"],
                note=d["note"],
            )
        except operazioni.OperazioneError as e:
            form.add_error(None, str(e))
        else:
            messages.success(
                request, f"Restituzione registrata: {d['dotazione'].tipo}."
            )
            return _dopo(d["vano"] if d["rimetti"] else None)
    return _render(
        request,
        "magazzino/azione.html",
        {
            "form": form,
            "titolo": "Restituzione dotazione",
            "pulsante": "Registra",
            "indietro": vano.get_absolute_url() if vano else None,
        },
    )


# --- Prestiti ------------------------------------------------------------------------


def puo_gestire_prestito(user, prestito) -> bool:
    """Il rientro lo registra chi ha il materiale, o chi gestisce il magazzino."""
    proprio = getattr(user, "volontario", None)
    return (
        (proprio is not None and prestito.volontario_id == proprio.pk)
        or user.has_perm(PERM_MOVIMENTA)
        or user.has_perm(PERM_PRESTA_AD_ALTRI)
    )


@webapp_view
def prestiti(request):
    """Materiale fuori: tutti i prestiti aperti, o solo i miei."""
    elenco = Prestito.objects.aperti().select_related(
        "articolo",
        "volontario",
        "servizio",
        "task",
        "incarico",
        "da_vano__mobile__locale",
    )
    miei = request.GET.get("miei") == "1"
    proprio = _volontario(request)
    if miei:
        elenco = elenco.filter(volontario=proprio) if proprio else elenco.none()
    q = request.GET.get("q", "").strip()
    if q:
        elenco = elenco.filter(
            Q(articolo__nome__icontains=q)
            | Q(volontario__nome__icontains=q)
            | Q(volontario__cognome__icontains=q)
            | Q(servizio__nome__icontains=q)
            | Q(task__nome__icontains=q)
            | Q(incarico__nome__icontains=q)
        )
    return _render(
        request,
        "magazzino/prestiti.html",
        {
            "prestiti": [(p, puo_gestire_prestito(request.user, p)) for p in elenco],
            "miei": miei,
            "q": q,
        },
    )


@webapp_view
def prestito_rientro(request, pk):
    prestito = get_object_or_404(
        Prestito.objects.select_related("articolo", "volontario", "da_vano"), pk=pk
    )
    if not puo_gestire_prestito(request.user, prestito):
        return render(request, "webapp/forbidden.html", status=403)
    if not prestito.aperto:
        messages.info(request, "Questo prestito è già chiuso.")
        return redirect("magazzino:prestiti")
    form = RientroPrestitoForm(prestito, request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            operazioni.rientra(
                prestito,
                d["rientrati"],
                d["vano"],
                request.user,
                persi=d["persi"],
                note=d["note"],
            )
        except operazioni.OperazioneError as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, f"Rientro registrato: {prestito.articolo}.")
            return _dopo(d["vano"] if d["rientrati"] else None)
    return _render(
        request,
        "magazzino/azione.html",
        {
            "form": form,
            "prestito": prestito,
            "titolo": "Rientro dal prestito",
            "pulsante": "Registra rientro",
            "indietro": reverse("magazzino:prestiti"),
        },
    )


# --- Layout: locali e mobili ---------------------------------------------------------


@webapp_view
@permission_required(PERM_LAYOUT)
def locale_form(request, pk=None):
    istanza = get_object_or_404(Locale, pk=pk) if pk else None
    form = LocaleForm(request.POST or None, instance=istanza)
    if request.method == "POST" and form.is_valid():
        locale = form.save()
        messages.success(request, f"Locale «{locale}» salvato.")
        return redirect(locale.get_absolute_url())
    return _render(
        request,
        "magazzino/azione.html",
        {
            "form": form,
            "titolo": "Modifica locale" if istanza else "Nuovo locale",
            "pulsante": "Salva",
            "indietro": istanza.get_absolute_url() if istanza else None,
        },
    )


def _errori_json(form) -> JsonResponse:
    errori = [str(e) for e in form.non_field_errors()]
    errori += [
        f"{form.fields[campo].label}: {e}"
        for campo, lista in form.errors.items()
        if campo != "__all__"
        for e in lista
    ]
    return JsonResponse({"ok": False, "errori": errori}, status=400)


@require_POST
@webapp_view
@permission_required(PERM_LAYOUT)
def mobile_salva(request, locale_pk, pk=None):
    """Crea o modifica un mobile dall'editor 3D (corpo JSON)."""
    locale = get_object_or_404(Locale, pk=locale_pk)
    istanza = (
        get_object_or_404(Mobile, pk=pk, locale=locale) if pk else Mobile(locale=locale)
    )
    try:
        dati = json.loads(request.body)
    except ValueError:
        return HttpResponseBadRequest("JSON non valido")
    form = MobileForm(dati, instance=istanza)
    if not form.is_valid():
        return _errori_json(form)
    form.save()
    return JsonResponse({"ok": True, "dati": dati_locale(locale, request.user)})


@require_POST
@webapp_view
@permission_required(PERM_LAYOUT)
def mobile_elimina(request, locale_pk, pk):
    mobile = get_object_or_404(Mobile, pk=pk, locale_id=locale_pk)
    if not mobile.is_vuoto():
        return JsonResponse(
            {
                "ok": False,
                "errori": [f"«{mobile.nome}» non è vuoto: sposta prima il materiale."],
            },
            status=400,
        )
    mobile.delete()
    return JsonResponse({"ok": True, "dati": dati_locale(mobile.locale, request.user)})


@webapp_view
@permission_required(PERM_LAYOUT)
def etichette_stampa(request):
    """Foglio da stampare: un'etichetta con QR code per ogni vano dei mobili scelti."""
    ids = [i for i in request.GET.get("mobili", "").split(",") if i]
    try:
        mobili = list(
            Mobile.objects.filter(pk__in=ids)
            .select_related("locale")
            .prefetch_related("vani")
            .order_by("locale__nome", "nome")
        )
    except ValidationError as e:  # pk non validi
        raise Http404 from e
    if not mobili:
        raise Http404
    etichette = [
        {
            "vano": v,
            "svg": mark_safe(
                segno.make_qr(v.get_qr_url(), error="m").svg_inline(scale=4, border=1)
            ),
        }
        for m in mobili
        for v in m.vani.all()
    ]
    return render(
        request, "magazzino/etichette.html", {"mobili": mobili, "etichette": etichette}
    )
