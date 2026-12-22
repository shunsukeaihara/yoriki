from django.apps import AppConfig


class RunConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "run"

    def ready(self):
        from django_q.signals import post_spawn  # noqa: PLC0415

        from .workers import start_heartbeat  # noqa: PLC0415

        # qclusterのworkerプロセスから、動いていることを記録する（deployment.md §6）
        post_spawn.connect(start_heartbeat, dispatch_uid="run.worker_heartbeat")
