from django.urls import path

from . import views

app_name = "magazzino"

urlpatterns = [
    path("", views.indice, name="indice"),
    path("movimenti/", views.movimenti, name="movimenti"),
    path("carico/", views.carico, name="carico"),
    path("rientro/", views.rientro, name="rientro"),
    path("prestiti/", views.prestiti, name="prestiti"),
    path(
        "prestiti/<uuid:pk>/rientro/", views.prestito_rientro, name="prestito_rientro"
    ),
    path("etichette/", views.etichette_stampa, name="etichette"),
    path("locale/nuovo/", views.locale_form, name="locale_nuovo"),
    path("locale/<uuid:pk>/", views.locale_3d, name="locale"),
    path("locale/<uuid:pk>/modifica/", views.locale_form, name="locale_modifica"),
    path("locale/<uuid:pk>/dati.json", views.locale_dati, name="locale_dati"),
    path("locale/<uuid:locale_pk>/mobili/", views.mobile_salva, name="mobile_nuovo"),
    path(
        "locale/<uuid:locale_pk>/mobili/<uuid:pk>/",
        views.mobile_salva,
        name="mobile_salva",
    ),
    path(
        "locale/<uuid:locale_pk>/mobili/<uuid:pk>/elimina/",
        views.mobile_elimina,
        name="mobile_elimina",
    ),
    path("vano/<str:token>/", views.vano_pagina, name="vano"),
    path(
        "giacenza/<uuid:pk>/<slug:azione>/",
        views.giacenza_azione,
        name="giacenza_azione",
    ),
]
