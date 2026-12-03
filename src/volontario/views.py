from django.shortcuts import get_object_or_404, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .models import Badge, CertificazioneVolontarioMap, normalizza_badge_token


@require_GET
@never_cache
def badge_pubblico(request, token: str):
    """Pagina pubblica del badge (QR code): chi è il volontario e se è valido.

    Pensata per i soccorritori: nessun login, nessun dato sensibile (niente
    codice fiscale né data di nascita).
    """
    badge = get_object_or_404(
        Badge.objects.select_related("volontario__fkorganizzazione"),
        token=normalizza_badge_token(token),
    )
    volontario = badge.volontario
    certificazioni = (
        CertificazioneVolontarioMap.objects.filter(fkvolontario=volontario)
        .select_related("fkcertificazione")
        .order_by("fkcertificazione__nome")
        if badge.attivo
        else []
    )
    response = render(
        request,
        "volontario/badge.html",
        {
            "badge": badge,
            "volontario": volontario,
            "organizzazione": volontario.fkorganizzazione,
            "certificazioni": certificazioni,
        },
        status=200 if badge.attivo else 410,
    )
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "no-referrer"
    return response
