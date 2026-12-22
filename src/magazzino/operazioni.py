"""Operazioni sulle giacenze: ognuna è atomica e scrive una riga di `Movimento`.

Condivise da web app, admin e test; il bot le userà allo stesso modo.
"""

from datetime import date

from django.db import transaction
from django.utils import timezone

from servizio.models import Incarico, ScheduledTask, Servizio
from volontario.models import Volontario

from .models import Articolo, Dotazione, Giacenza, Movimento, Prestito, Vano


class OperazioneError(Exception):
    """Operazione non possibile; il messaggio è per l'utente."""


def _blocca(giacenza: Giacenza) -> Giacenza:
    """Rilegge la riga con un lock, così due prelievi insieme non vanno sotto zero."""
    try:
        return (
            Giacenza.objects.select_for_update()
            .select_related("articolo", "vano")
            .get(pk=giacenza.pk)
        )
    except Giacenza.DoesNotExist as e:
        raise OperazioneError("Questa giacenza non esiste più.") from e


def _aggiungi(
    articolo: Articolo,
    vano: Vano | None,
    quantita: int,
    *,
    taglia: str = "",
    matricola: str = "",
    scadenza: date | None = None,
) -> Giacenza:
    """Somma alla riga identica nel vano, o ne crea una nuova."""
    if quantita < 1:
        raise OperazioneError("La quantità deve essere almeno 1.")
    if matricola:
        if quantita != 1:
            raise OperazioneError("Un oggetto con matricola ha quantità 1.")
        if Giacenza.objects.filter(articolo=articolo, matricola=matricola).exists():
            raise OperazioneError(f"La matricola {matricola} è già in magazzino.")
        return Giacenza.objects.create(
            articolo=articolo,
            vano=vano,
            quantita=1,
            taglia=taglia,
            matricola=matricola,
            scadenza=scadenza,
        )
    riga = (
        Giacenza.objects.select_for_update()
        .filter(
            articolo=articolo,
            vano=vano,
            taglia=taglia,
            matricola="",
            scadenza=scadenza,
        )
        .first()
    )
    if riga:
        riga.quantita += quantita
        riga.save(update_fields=["quantita"])
        return riga
    return Giacenza.objects.create(
        articolo=articolo,
        vano=vano,
        quantita=quantita,
        taglia=taglia,
        scadenza=scadenza,
    )


def _togli(riga: Giacenza, quantita: int) -> None:
    if quantita < 1:
        raise OperazioneError("La quantità deve essere almeno 1.")
    if quantita > riga.quantita:
        raise OperazioneError(f"Ce ne sono solo {riga.quantita} {riga.articolo.unita}.")
    riga.quantita -= quantita
    if riga.quantita:
        riga.save(update_fields=["quantita"])
    else:
        riga.delete()


@transaction.atomic
def carica(
    articolo: Articolo,
    vano: Vano | None,
    quantita: int,
    utente,
    *,
    taglia: str = "",
    matricola: str = "",
    scadenza: date | None = None,
    reso: bool = False,
    volontario: Volontario | None = None,
    note: str = "",
) -> Giacenza:
    """Materiale nuovo (carico) o riportato dopo l'uso (reso)."""
    riga = _aggiungi(
        articolo, vano, quantita, taglia=taglia, matricola=matricola, scadenza=scadenza
    )
    Movimento.objects.create(
        tipo=Movimento.Tipo.RESO if reso else Movimento.Tipo.CARICO,
        articolo=articolo,
        taglia=taglia,
        matricola=matricola,
        quantita=quantita,
        a_vano=vano,
        volontario=volontario,
        utente=utente,
        note=note,
    )
    return riga


@transaction.atomic
def preleva(
    giacenza: Giacenza,
    quantita: int,
    utente,
    *,
    volontario: Volontario | None = None,
    note: str = "",
) -> None:
    riga = _blocca(giacenza)
    _togli(riga, quantita)
    Movimento.objects.create(
        tipo=Movimento.Tipo.PRELIEVO,
        articolo=riga.articolo,
        taglia=riga.taglia,
        matricola=riga.matricola,
        quantita=quantita,
        da_vano=riga.vano,
        volontario=volontario,
        utente=utente,
        note=note,
    )


@transaction.atomic
def sposta(
    giacenza: Giacenza, vano: Vano | None, quantita: int, utente, *, note: str = ""
) -> Giacenza:
    """Sposta (in tutto o in parte) una riga in un altro vano, unendola a una
    riga identica se c'è già."""
    riga = _blocca(giacenza)
    if riga.vano_id == (vano.pk if vano else None):
        raise OperazioneError("Il materiale è già in questo vano.")
    da_vano = riga.vano
    if riga.matricola:
        if quantita != 1:
            raise OperazioneError("Un oggetto con matricola ha quantità 1.")
        riga.vano = vano
        riga.save(update_fields=["vano"])
        nuova = riga
    else:
        _togli(riga, quantita)
        nuova = _aggiungi(
            riga.articolo, vano, quantita, taglia=riga.taglia, scadenza=riga.scadenza
        )
    Movimento.objects.create(
        tipo=Movimento.Tipo.SPOSTAMENTO,
        articolo=riga.articolo,
        taglia=riga.taglia,
        matricola=riga.matricola,
        quantita=quantita,
        da_vano=da_vano,
        a_vano=vano,
        utente=utente,
        note=note,
    )
    return nuova


@transaction.atomic
def rettifica(giacenza: Giacenza, nuova_quantita: int, utente, *, note: str) -> None:
    """Corregge la quantità dopo un inventario; 0 elimina la riga."""
    riga = _blocca(giacenza)
    if nuova_quantita < 0:
        raise OperazioneError("La quantità non può essere negativa.")
    if riga.matricola and nuova_quantita > 1:
        raise OperazioneError("Un oggetto con matricola ha quantità 1.")
    differenza = nuova_quantita - riga.quantita
    if not differenza:
        raise OperazioneError("La quantità è già questa.")
    Movimento.objects.create(
        tipo=Movimento.Tipo.RETTIFICA,
        articolo=riga.articolo,
        taglia=riga.taglia,
        matricola=riga.matricola,
        quantita=differenza,
        da_vano=riga.vano,
        utente=utente,
        note=note,
    )
    if nuova_quantita:
        riga.quantita = nuova_quantita
        riga.save(update_fields=["quantita"])
    else:
        riga.delete()


@transaction.atomic
def consegna_dotazione(
    giacenza: Giacenza,
    volontario: Volontario,
    utente,
    *,
    data: date | None = None,
    note: str = "",
) -> Dotazione:
    """Consegna un pezzo di dotazione personale: esce dal magazzino e diventa una
    `Dotazione` del volontario."""
    riga = _blocca(giacenza)
    tipo = riga.articolo.tipo_dotazione
    if tipo is None:
        raise OperazioneError(
            f"«{riga.articolo}» non è una dotazione personale: usa il prelievo."
        )
    da_vano = riga.vano
    _togli(riga, 1)
    dotazione = Dotazione.objects.create(
        volontario=volontario,
        tipo=tipo,
        taglia=riga.taglia,
        data_assegnazione=data or date.today(),
        note=f"Matricola {riga.matricola}" if riga.matricola else "",
    )
    Movimento.objects.create(
        tipo=Movimento.Tipo.CONSEGNA,
        articolo=riga.articolo,
        taglia=riga.taglia,
        matricola=riga.matricola,
        quantita=1,
        da_vano=da_vano,
        volontario=volontario,
        utente=utente,
        dotazione=dotazione,
        note=note,
    )
    return dotazione


def articolo_per_dotazione(dotazione: Dotazione) -> Articolo:
    """L'articolo di magazzino che corrisponde al tipo di una dotazione."""
    articolo = Articolo.objects.filter(tipo_dotazione=dotazione.tipo).first()
    if articolo is None:
        articolo = Articolo.objects.create(
            nome=dotazione.tipo.nome, tipo_dotazione=dotazione.tipo
        )
    return articolo


@transaction.atomic
def ritira_dotazione(
    dotazione: Dotazione,
    vano: Vano | None,
    utente,
    *,
    data: date | None = None,
    rimetti_in_magazzino: bool = True,
    note: str = "",
) -> None:
    """Il volontario restituisce una dotazione: torna nel vano indicato, oppure (se
    `rimetti_in_magazzino` è falso, ad es. perché usurata) viene solo chiusa."""
    dotazione = Dotazione.objects.select_for_update().get(pk=dotazione.pk)
    if dotazione.data_restituzione:
        raise OperazioneError("Questa dotazione è già stata restituita.")
    dotazione.data_restituzione = data or date.today()
    dotazione.save(update_fields=["data_restituzione"])
    articolo = articolo_per_dotazione(dotazione)
    a_vano = None
    if rimetti_in_magazzino:
        _aggiungi(articolo, vano, 1, taglia=dotazione.taglia)
        a_vano = vano
    Movimento.objects.create(
        tipo=Movimento.Tipo.RESTITUZIONE,
        articolo=articolo,
        taglia=dotazione.taglia,
        quantita=1,
        a_vano=a_vano,
        volontario=dotazione.volontario,
        utente=utente,
        dotazione=dotazione,
        note=note or ("" if rimetti_in_magazzino else "Non rimessa in magazzino"),
    )


# --- Prestiti --------------------------------------------------------------------


@transaction.atomic
def presta(
    giacenza: Giacenza,
    quantita: int,
    volontario: Volontario,
    utente,
    *,
    attivita=None,
    note: str = "",
) -> Prestito:
    """Il materiale esce dal vano e resta aperto a nome del volontario finché non
    rientra. `attivita` è un Servizio, uno ScheduledTask o un Incarico (o None)."""
    riga = _blocca(giacenza)
    da_vano = riga.vano
    _togli(riga, quantita)
    prestito = Prestito.objects.create(
        articolo=riga.articolo,
        taglia=riga.taglia,
        matricola=riga.matricola,
        scadenza=riga.scadenza,
        quantita=quantita,
        quantita_iniziale=quantita,
        da_vano=da_vano,
        volontario=volontario,
        servizio=attivita if isinstance(attivita, Servizio) else None,
        task=attivita if isinstance(attivita, ScheduledTask) else None,
        incarico=attivita if isinstance(attivita, Incarico) else None,
        utente=utente,
        note=note,
    )
    Movimento.objects.create(
        tipo=Movimento.Tipo.PRESTITO,
        articolo=riga.articolo,
        taglia=riga.taglia,
        matricola=riga.matricola,
        quantita=quantita,
        da_vano=da_vano,
        volontario=volontario,
        utente=utente,
        prestito=prestito,
        note=note,
    )
    return prestito


@transaction.atomic
def rientra(
    prestito: Prestito,
    rientrati: int,
    vano: Vano | None,
    utente,
    *,
    persi: int = 0,
    note: str = "",
) -> Prestito:
    """Rientro (anche parziale) di un prestito: `rientrati` tornano nel vano,
    `persi` si chiudono come non rientrati. Quando non manca più nulla il
    prestito si chiude."""
    prestito = (
        Prestito.objects.select_for_update()
        .select_related("articolo")
        .get(pk=prestito.pk)
    )
    if not prestito.aperto:
        raise OperazioneError("Questo prestito è già chiuso.")
    if rientrati < 0 or persi < 0 or rientrati + persi < 1:
        raise OperazioneError("Indica quanti pezzi rientrano o non rientrano.")
    if rientrati + persi > prestito.quantita:
        raise OperazioneError(f"Ne mancano solo {prestito.quantita}.")
    comuni = {
        "articolo": prestito.articolo,
        "taglia": prestito.taglia,
        "matricola": prestito.matricola,
        "volontario": prestito.volontario,
        "utente": utente,
        "prestito": prestito,
    }
    if rientrati:
        _aggiungi(
            prestito.articolo,
            vano,
            rientrati,
            taglia=prestito.taglia,
            matricola=prestito.matricola,
            scadenza=prestito.scadenza,
        )
        Movimento.objects.create(
            tipo=Movimento.Tipo.RIENTRO,
            quantita=rientrati,
            a_vano=vano,
            note=note,
            **comuni,
        )
    if persi:
        Movimento.objects.create(
            tipo=Movimento.Tipo.PERSO,
            quantita=persi,
            note=note or "Non rientrato",
            **comuni,
        )
    prestito.quantita -= rientrati + persi
    campi = ["quantita"]
    if not prestito.quantita:
        prestito.chiuso_at = timezone.now()
        campi.append("chiuso_at")
    prestito.save(update_fields=campi)
    return prestito
