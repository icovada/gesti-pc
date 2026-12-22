from django.apps import AppConfig


class VolontarioConfig(AppConfig):
    name = "volontario"

    def ready(self):
        from . import signals  # noqa: F401
