from django.apps import AppConfig


class TgBotConfig(AppConfig):
    name = "tg_bot"

    def ready(self):
        from . import signals  # noqa: F401
