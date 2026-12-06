from django.apps import AppConfig


class TopologyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "topology"
    verbose_name = "网络拓扑"

    def ready(self):
        from . import snapshot_cache
        from net.models import Computer, Network_Device, Server, WeakCurrentDevice

        snapshot_cache.connect((Network_Device, Computer, Server, WeakCurrentDevice))
