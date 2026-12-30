from django.apps import AppConfig

class DeskConfig(AppConfig):
    name = 'desk'
    def ready(self):
        from . import admin_access, secret_incidents, security, timeliness, notification_delivery  # noqa: F401
        from .plugins.bundled import REGISTRY  # noqa: F401
