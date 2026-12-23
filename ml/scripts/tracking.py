"""MLflow, dvc.lock and checkpoint helpers shared by the training and evaluation scripts."""

import hashlib
import json
import logging
import os
import shutil
from pathlib import Path

import mlflow
import yaml
from mlflow.exceptions import MlflowException

logger = logging.getLogger(__name__)

STOP_FILE = "STOP"
"""A file in a run's checkpoint directory that ends training after the current epoch, saving the best epoch so far."""


def set_experiment(name: str):
    """Set the MLflow experiment; call it before the long work, so an unreachable server fails fast."""
    if "MLFLOW_TRACKING_URI" not in os.environ:
        raise SystemExit("Set MLFLOW_TRACKING_URI; without it MLflow would log to a local directory")
    try:
        mlflow.set_experiment(name)
    except MlflowException as error:
        raise SystemExit(f"MLflow at {mlflow.get_tracking_uri()} cannot be reached: {error}")


def set_tags(tags: dict[str, str | None]):
    """Set the tags of the active run, leaving out those without a value."""
    mlflow.set_tags({name: value for name, value in tags.items() if value is not None})


def stage_out_md5(stage: str, path: str) -> str | None:
    """The md5 dvc.lock holds for output `path` of `stage`, or None when it is not locked. Outside DVC it may not be
    the md5 of what is on disk."""
    outs = yaml.safe_load(Path("dvc.lock").read_text())["stages"].get(stage, {}).get("outs", [])
    return next((out["md5"] for out in outs if out["path"] == path), None)


def locked_out_md5(path: str) -> str | None:
    """The md5 dvc.lock holds for output `path`, of whichever stage writes it, as `stage_out_md5`."""
    stages = yaml.safe_load(Path("dvc.lock").read_text())["stages"].values()
    return next((out["md5"] for stage in stages for out in stage.get("outs", []) if out["path"] == path), None)


def split_md5() -> str | None:
    return stage_out_md5("split", "data/split")


def discard_stale_checkpoints(directory: Path, config: dict, labels: Path | None = None):
    """Delete the checkpoints in `directory` when they were saved under another config, split or, when given, labels
    file, so a run resumes only its own interrupted training; then record the current ones there."""
    stamp = {"config": config, "split_md5": split_md5()}
    if labels is not None:
        stamp["labels_md5"] = hashlib.md5(labels.read_bytes()).hexdigest()
    record = directory / "run-config.json"
    if directory.is_dir() and (not record.exists() or json.loads(record.read_text()) != stamp):
        logger.warning("%s: saved under another config, split or labels, starting afresh", directory)
        shutil.rmtree(directory)
    directory.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps(stamp))
    # A stop file left behind must not end the new run at once.
    (directory / STOP_FILE).unlink(missing_ok=True)


def stop_requested(directory: Path) -> bool:
    """Whether the stop file was put in `directory`, to end training before the next epoch."""
    if (directory / STOP_FILE).exists():
        logger.info("%s found, stopping", directory / STOP_FILE)
        return True
    return False
