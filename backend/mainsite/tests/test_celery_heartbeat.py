import os
import subprocess
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from celery.worker.consumer import Consumer

from mainsite import celery as celery_module
from mainsite.celery import HEARTBEAT_INTERVAL, HeartbeatFile, app

SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "celery-liveness.sh"


@pytest.fixture
def heartbeat_file(tmp_path, monkeypatch):
    path = tmp_path / "heartbeat"
    monkeypatch.setattr(celery_module, "HEARTBEAT_FILE", path)
    return path


@pytest.fixture
def step():
    return HeartbeatFile(parent=Mock())


@pytest.fixture
def consumer():
    return Mock()


def test_step_is_registered_on_the_consumer():
    assert HeartbeatFile in app.steps["consumer"]


def test_step_is_ordered_after_tasks_in_consumer_blueprint():
    blueprint = Consumer.Blueprint(steps=app.steps["consumer"])
    blueprint._finalize_steps(blueprint.claim_steps())  # the dependency sort `apply` does, without a consumer

    names = [step.name for step in blueprint.graph.topsort()]
    assert names.index("celery.worker.consumer.tasks.Tasks") < names.index(HeartbeatFile.name)


def test_start_creates_the_file_and_schedules_a_repeating_touch(step, consumer, heartbeat_file):
    step.start(consumer)

    assert heartbeat_file.exists()
    consumer.timer.call_repeatedly.assert_called_once()
    interval, callback = consumer.timer.call_repeatedly.call_args.args
    assert interval == HEARTBEAT_INTERVAL

    os.utime(heartbeat_file, (0, 0))
    callback()
    assert time.time() - heartbeat_file.stat().st_mtime < 60


def test_stop_cancels_the_timer_and_removes_the_file(step, consumer, heartbeat_file):
    step.start(consumer)

    step.stop(consumer)

    consumer.timer.call_repeatedly.return_value.cancel.assert_called_once_with()
    assert not heartbeat_file.exists()


def test_stop_twice_does_not_raise(step, consumer, heartbeat_file):
    step.start(consumer)
    step.stop(consumer)

    step.stop(consumer)

    consumer.timer.call_repeatedly.return_value.cancel.assert_called_once_with()


def test_shutdown_is_stop():
    assert HeartbeatFile.shutdown is HeartbeatFile.stop


def run_probe(*args, env=None):
    return subprocess.run(
        ["sh", str(SCRIPT), *args],
        env={"PATH": os.environ["PATH"], **(env or {})},
        capture_output=True,
        check=False,
    )


def test_probe_succeeds_for_a_fresh_file(tmp_path):
    path = tmp_path / "heartbeat"
    path.touch()

    assert run_probe(str(path), "120").returncode == 0


def test_probe_fails_for_a_stale_file(tmp_path):
    path = tmp_path / "heartbeat"
    path.touch()
    old = time.time() - 300
    os.utime(path, (old, old))

    assert run_probe(str(path), "120").returncode != 0


def test_probe_fails_for_a_missing_file(tmp_path):
    assert run_probe(str(tmp_path / "missing"), "120").returncode != 0


def test_probe_reads_the_default_path_from_the_environment(tmp_path):
    path = tmp_path / "heartbeat"
    path.touch()

    assert run_probe(env={"CELERY_HEARTBEAT_FILE": str(path)}).returncode == 0
    path.unlink()
    assert run_probe(env={"CELERY_HEARTBEAT_FILE": str(path)}).returncode != 0
