import logging.config
import os
from pathlib import Path

from celery import Celery, bootsteps
from celery.signals import setup_logging

# Set the default Django settings module for the 'celery' program.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "mainsite.settings")

# Keep in step with bin/celery-liveness.sh, which the Kubernetes liveness probes run.
HEARTBEAT_FILE = Path(os.environ.get("CELERY_HEARTBEAT_FILE", "/tmp/celery-heartbeat"))
HEARTBEAT_INTERVAL = 30

app = Celery()

# Using a string here means the worker doesn't have to serialize
# the configuration object to child processes.
# - namespace='CELERY' means all celery-related configuration keys
#   should have a `CELERY_` prefix.
app.config_from_object("django.conf:settings", namespace="CELERY")

# Load task modules from all registered Django apps.
app.autodiscover_tasks()


@setup_logging.connect
def configure_logging(**_):
    """
    Log the same way Django does, instead of using Celery's own logging setup.

    Connecting to this signal at all is what stops Celery from hijacking the
    root logger; we then apply Django's LOGGING ourselves.
    """
    from django.conf import settings

    logging.config.dictConfig(settings.LOGGING)


class HeartbeatFile(bootsteps.StartStopStep):
    """
    Touch HEARTBEAT_FILE from the worker's event loop while it consumes tasks.

    The file is removed on stop, which the consumer also runs when it loses the broker
    connection, so it is absent until the worker has reconnected. Long tasks run in pool
    processes and do not block the loop; a hung loop is only noticed under prefork, where the
    timer runs on the loop rather than on its own thread.
    """

    # Tasks, not Heart: Heart is skipped under --without-heartbeat.
    requires = {"celery.worker.consumer.tasks:Tasks"}

    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self._timer_entry = None

    def start(self, c):
        self._touch()
        self._timer_entry = c.timer.call_repeatedly(HEARTBEAT_INTERVAL, self._touch)

    def stop(self, c):
        if self._timer_entry is not None:
            self._timer_entry.cancel()
            self._timer_entry = None
        HEARTBEAT_FILE.unlink(missing_ok=True)

    shutdown = stop

    @staticmethod
    def _touch():
        HEARTBEAT_FILE.touch()


app.steps["consumer"].add(HeartbeatFile)
