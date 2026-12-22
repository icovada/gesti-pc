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
from servizio.timbrature import servizio_in_corso
from webapp.views import permission_required, webapp_view

from . import operazioni
from .forms import (
    PERM_PRESTA_AD_ALTRI,
    CaricoForm,
    ConsegnaForm,
    LocaleForm,
    ManutenzioneForm,
    MobileForm,
    PrendiForm,
    PrendiOggettoForm,
    RettificaForm,
    RientroForm,
    RientroPrestitoForm,
    RiponiForm,
    SegnalaForm,
    SpostaForm,
    modi_prelievo,
)
from .models import (
    Articolo,
    Giacenza,
    Locale,
    Mobile,
    Movimento,
    Oggetto,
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
    oggetti_trovati = []
    if q:
        oggetti_trovati = Oggetto.objects.filter(
            Q(articolo__nome__icontains=q)
            | Q(articolo__categoria__nome__icontains=q)
            | Q(matricola__icontains=q)
            | Q(token__iexact=q)
        ).select_related("articolo", "vano__mobile__locale")[:50]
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
            "oggetti_trovati": oggetti_trovati,
            "da_sistemare": Oggetto.objects.exclude(stato=Oggetto.Stato.PRONTO)
            .select_related("articolo")
            .order_by("stato", "articolo__nome"),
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


def _stato_vano(giacenze, oggetti, sotto_scorta: set, oggi: date) -> str:
    """Il colore del vano nel 3D: la condizione più urgente vince."""
    if not giacenze and not oggetti:
        return "vuoto"
    stati = {g.stato_scadenza(oggi) for g in giacenze}
    if Giacenza.Avviso.SCADUTO in stati:
        return "scaduto"
    if any(not o.pronto for o in oggetti):
        return "manutenzione"
    if Giacenza.Avviso.PREAVVISO in stati:
        return "scadenza"
    if any(g.articolo_id in sotto_scorta for g in giacenze):
        return "scorta"
    return "pieno"


def _cerca(*parti) -> str:
    """Testo in cui cercare dal 3D (minuscolo)."""
    return " ".join(p for p in parti if p).lower()


def _dati_vano(v: Vano, sotto_scorta: set, oggi: date) -> dict:
    giacenze = list(v.giacenze.all())
    oggetti = list(v.oggetti.all())
    contenuto = [
        {
            "testo": g.descrizione,
            "cerca": _cerca(
                g.articolo.nome,
                g.articolo.categoria.nome if g.articolo.categoria else "",
                g.matricola,
                g.taglia,
            ),
        }
        for g in giacenze
    ] + [
        {
            "testo": o.nome
            + ("" if o.pronto else f" ({o.get_stato_display().lower()})"),
            "cerca": _cerca(
                o.articolo.nome,
                o.articolo.categoria.nome if o.articolo.categoria else "",
                o.matricola,
                o.token,
            ),
        }
        for o in oggetti
    ]
    return {
        "token": v.token,
        "riga": v.riga,
        "colonna": v.colonna,
        "etichetta": v.etichetta,
        "url": v.get_absolute_url(),
        "stato": _stato_vano(giacenze, oggetti, sotto_scorta, oggi),
        "contenuto": contenuto,
    }


def dati_locale(locale: Locale, user) -> dict:
    """Tutto quello che serve alla vista 3D, in una richiesta."""
    oggi = date.today()
    sotto_scorta = set(articoli_sotto_scorta().values_list("pk", flat=True))
    giacenze = Giacenza.objects.select_related("articolo__categoria").order_by(
        "articolo__nome"
    )
    oggetti = Oggetto.objects.select_related("articolo__categoria")
    mobili = locale.mobili.prefetch_related(
        Prefetch("vani__giacenze", queryset=giacenze),
        Prefetch("vani__oggetti", queryset=oggetti),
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
                "vani": [_dati_vano(v, sotto_scorta, oggi) for v in m.vani.all()],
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
            .filter(da_vano=vano, oggetto__isnull=True)
            .select_related("articolo", "volontario"),
            "oggetti": vano.oggetti.select_related("articolo", "posto__mobile"),
            "di_casa_altrove": Oggetto.objects.filter(posto=vano)
            .exclude(vano=vano)
            .select_related("articolo", "vano__mobile")
            .prefetch_related("prestiti__volontario"),
            "puo_prendere": puo_prendere(request.user),
            "movimenti": Movimento.objects.filter(Q(da_vano=vano) | Q(a_vano=vano))
            .select_related("articolo", "volontario")
            .order_by("-created_at")[:10],
        },
    )


def vano_qr(request, token):
    """Destinazione del QR sull'etichetta (URL breve e maiuscolo): un vano o un
    oggetto, che condividono i codici."""
    token = normalizza_token(token)
    if Oggetto.objects.filter(token=token).exists():
        return redirect("magazzino:oggetto", token=token)
    return redirect("magazzino:vano", token=token)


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
            if isinstance(riga, list):
                esito = (
                    f"Creati {len(riga)} oggetti «{articolo}»: stampa le etichette "
                    "dalla pagina del vano."
                )
            else:
                esito = f"Caricato: {articolo} ×{d['quantita']}."
            messages.success(request, esito)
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
    if prestito.oggetto_id:
        return redirect(prestito.oggetto.get_absolute_url())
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


# --- Oggetti tracciati ---------------------------------------------------------------

PERM_MANUTIENI = "magazzino.manutieni"
PERM_PRESTITO = "magazzino.add_prestito"


def puo_riporre(user, prestito) -> bool:
    """Riporre chiude il prestito (chi lo ha, o chi gestisce) oppure sposta
    l'oggetto (serve il permesso di movimento)."""
    if prestito is not None:
        return puo_gestire_prestito(user, prestito)
    return user.has_perm(PERM_MOVIMENTA)


def _oggetto(token):
    return get_object_or_404(
        Oggetto.objects.select_related(
            "articolo", "vano__mobile__locale", "posto__mobile__locale"
        ),
        token=normalizza_token(token),
    )


@webapp_view
def oggetto_pagina(request, token):
    ogg = _oggetto(token)
    prestito = ogg.prestito_aperto()
    user = request.user
    return _render(
        request,
        "magazzino/oggetto.html",
        {
            "oggetto": ogg,
            "prestito": prestito,
            "puo_prendere": prestito is None
            and ogg.vano_id is not None
            and ogg.stato != Oggetto.Stato.FUORI_USO
            and user.has_perm(PERM_PRESTITO),
            "puo_riporre": puo_riporre(user, prestito),
            "puo_manutenere": user.has_perm(PERM_MANUTIENI),
            "puo_etichetta": user.has_perm(PERM_MOVIMENTA),
            "servizio_in_corso": servizio_in_corso(),
            "storia": ogg.movimenti.select_related(
                "volontario", "da_vano__mobile", "a_vano__mobile"
            ).order_by("-created_at")[:15],
        },
    )


@webapp_view
def oggetto_azione(request, token, azione):
    ogg = _oggetto(token)
    prestito = ogg.prestito_aperto()
    user = request.user
    dati = request.POST if request.method == "POST" else None
    if azione == "prendi":
        if not user.has_perm(PERM_PRESTITO):
            return render(request, "webapp/forbidden.html", status=403)
        form = PrendiOggettoForm(ogg, user, dati)
        titolo, pulsante = f"Prendi {ogg.nome}", "Prendilo"
    elif azione == "riponi":
        if not puo_riporre(user, prestito):
            return render(request, "webapp/forbidden.html", status=403)
        form = RiponiForm(ogg, dati)
        titolo = "Rimettilo in magazzino" if prestito else f"Sposta {ogg.nome}"
        pulsante = "Mettilo qui"
    elif azione == "segnala":
        form = SegnalaForm(dati)
        titolo, pulsante = "Segnala un problema", "Segnala"
    elif azione == "manutenzione":
        if not user.has_perm(PERM_MANUTIENI):
            return render(request, "webapp/forbidden.html", status=403)
        form = ManutenzioneForm(dati)
        titolo, pulsante = "Manutenzione fatta", "Registra"
    else:
        raise Http404

    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            esito = _esegui_azione_oggetto(azione, ogg, user, d)
        except operazioni.OperazioneError as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, esito)
            return redirect(ogg.get_absolute_url())
    return _render(
        request,
        "magazzino/azione.html",
        {
            "form": form,
            "oggetto": ogg,
            "titolo": titolo,
            "pulsante": pulsante,
            "indietro": ogg.get_absolute_url(),
        },
    )


def _esegui_azione_oggetto(azione, ogg, user, d) -> str:
    if azione == "prendi":
        p = operazioni.presta_oggetto(
            ogg, d["volontario"], user, attivita=d["attivita"], note=d["note"]
        )
        return (
            f"{ogg.nome} è in prestito a {p.volontario.nome} {p.volontario.cognome}. "
            "Quando torni, scansionalo e rimettilo a posto."
        )
    if azione == "riponi":
        fatto = operazioni.riponi_oggetto(
            ogg, d["vano"], user, problema=d["problema"], note=d["note"]
        )
        ogg.refresh_from_db()
        esito = f"{ogg.nome} è in {d['vano'].etichetta}."
        if fatto == Movimento.Tipo.RIENTRO:
            esito = f"Rientrato: {esito}"
        if not ogg.pronto:
            esito += f" Da sistemare: {ogg.cosa_fare or 'vedi segnalazione'}."
        return esito
    if azione == "segnala":
        operazioni.segnala(ogg, user, d["nota"], fuori_uso=d["fuori_uso"])
        return "Segnalazione registrata: grazie."
    operazioni.registra_manutenzione(
        ogg, user, note=d["note"], fuori_uso=d["fuori_uso"]
    )
    if d["fuori_uso"]:
        return f"{ogg.nome} resta fuori uso."
    return f"{ogg.nome} è di nuovo pronto."


@require_POST
@webapp_view
def vano_metti(request, token):
    """«Metti qui»: l'oggetto col codice scansionato (o digitato) va in questo vano."""
    vano = get_object_or_404(
        Vano.objects.select_related("mobile"), token=normalizza_token(token)
    )
    codice = normalizza_token(
        request.POST.get("codice", "").strip().rstrip("/").rsplit("/", 1)[-1]
    )
    ogg = Oggetto.objects.select_related("articolo").filter(token=codice).first()
    if ogg is None:
        ok, testo = False, f"Nessun oggetto con codice {codice or '—'}."
    elif not puo_riporre(request.user, ogg.prestito_aperto()):
        ok, testo = False, f"Non puoi spostare {ogg.nome}: non è in prestito a te."
    else:
        try:
            operazioni.riponi_oggetto(ogg, vano, request.user)
        except operazioni.OperazioneError as e:
            ok, testo = False, str(e)
        else:
            ok, testo = True, f"{ogg.nome} → {vano.etichetta}"
    if "application/json" in request.headers.get("Accept", ""):
        return JsonResponse({"ok": ok, "messaggio": testo}, status=200 if ok else 400)
    (messages.success if ok else messages.error)(request, testo)
    return redirect(vano.get_absolute_url())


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


def _qr(url: str) -> str:
    return mark_safe(segno.make_qr(url, error="m").svg_inline(scale=4, border=1))


def _ids(request, nome) -> list[str]:
    return [i for i in request.GET.get(nome, "").split(",") if i]


@webapp_view
def etichette_stampa(request):
    """Foglio da stampare: un'etichetta QR per ogni vano dei mobili scelti
    (?mobili=, serve gestisci_layout) o per gli oggetti scelti (?oggetti=, serve
    movimenta)."""
    mobili_ids, oggetti_ids = _ids(request, "mobili"), _ids(request, "oggetti")
    if (mobili_ids and not request.user.has_perm(PERM_LAYOUT)) or (
        oggetti_ids and not request.user.has_perm(PERM_MOVIMENTA)
    ):
        return render(request, "webapp/forbidden.html", status=403)
    try:
        mobili = list(
            Mobile.objects.filter(pk__in=mobili_ids)
            .select_related("locale")
            .prefetch_related("vani")
            .order_by("locale__nome", "nome")
        )
        oggetti = list(
            Oggetto.objects.filter(pk__in=oggetti_ids).select_related("articolo")
        )
    except ValidationError as e:  # pk non validi
        raise Http404 from e
    if not mobili and not oggetti:
        raise Http404
    etichette = [
        {
            "titolo": m.nome,
            "grande": v.posizione,
            "sotto": m.locale.nome,
            "token": v.token,
            "svg": _qr(v.get_qr_url()),
        }
        for m in mobili
        for v in m.vani.all()
    ] + [
        {
            "titolo": o.articolo.nome,
            "grande": "",
            "sotto": f"Matr. {o.matricola}" if o.matricola else "",
            "token": o.token,
            "svg": _qr(o.get_qr_url()),
            "oggetto": True,
        }
        for o in oggetti
    ]
    nomi = [m.nome for m in mobili] + [o.articolo.nome for o in oggetti]
    return render(
        request,
        "magazzino/etichette.html",
        {"nomi": ", ".join(dict.fromkeys(nomi)), "etichette": etichette},
    )
