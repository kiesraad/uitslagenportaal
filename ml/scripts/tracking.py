"""MLflow and dvc.lock helpers shared by the training and evaluation scripts."""

import os
from pathlib import Path

import mlflow
import yaml
from mlflow.exceptions import MlflowException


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
