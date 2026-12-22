"""
URL configuration for gesti_pc project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import include, path

from magazzino.views import vano_qr
from tg_bot.views import telegram_callback, telegram_login, token_login
from volontario.views import badge_pubblico
from webapp.views import landing

urlpatterns = [
    path("", landing, name="landing"),
    path("admin/", admin.site.urls),
    path("app/magazzino/", include("magazzino.urls")),
    path("app/", include("webapp.urls")),
    path("auth/login/<str:token>/", token_login, name="token_login"),
    path("login/", telegram_login, name="login"),
    path("auth/telegram/callback/", telegram_callback, name="telegram_callback"),
    # Badge (QR code): URL maiuscolo nel QR, minuscolo se digitato a mano.
    path("QR/<str:token>", badge_pubblico, name="badge_pubblico"),
    path("qr/<str:token>", badge_pubblico),
    # Etichette dei vani del magazzino (stesso schema: maiuscolo nel QR).
    path("M/<str:token>", vano_qr, name="vano_qr"),
    path("m/<str:token>", vano_qr),
]
