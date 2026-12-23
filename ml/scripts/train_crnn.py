import argparse
import csv
import json
import logging
import os
import shutil
from collections import defaultdict
from pathlib import Path

import cv2
import mlflow
import numpy as np
import torch
from dvc import api
from mlflow.exceptions import MlflowException
from PIL import Image
from torch import nn
from torch.optim.swa_utils import AveragedModel, get_ema_multi_avg_fn
from torch.utils.data import DataLoader

from pv_ocr.readers.crnn import (
    CRNN,
    beam_search_digits,
    frame_counts,
    normalise_crop,
    pad_to_batch,
    text_log_probability,
)
from scripts.augment import AUGMENT_CHANCE, augment
from scripts.augment_borders import augment_borders
from scripts.ocr_models import OCR_MODELS
from scripts.tracking import (
    discard_stale_checkpoints,
    log_metrics,
    save_checkpoint,
    set_experiment,
    set_tags,
    split_md5,
    stop_requested,
)

EXPERIMENT = "number-reader-training"
CHECKPOINT_ROOT = Path("data/train-checkpoints")
"""Outside the stage's out, which DVC deletes before a run, so an interrupted run resumes; git ignores it."""
SORT_POOL_BATCHES = 50
"""The batches drawn together and sorted by width, so a batch holds crops of about the same width."""
LOG_EVERY_STEPS = 100
"""The training loss is logged every so many steps, for progress during an epoch."""

logger = logging.getLogger(__name__)


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("split", help="The output of split")
    parser.add_argument("crops", help="The output of extract_crops")
    parser.add_argument("output")
    parser.add_argument("--variant", required=True, help="A key of `train_crnn.variants`")
    return parser.parse_args()


class Crops(torch.utils.data.Dataset):
    """The crops of a split, preprocessed, with their `text`; `augmented` with another crop at random as neighbour."""

    def __init__(
        self,
        crops_csv: Path,
        crops: Path,
        augmented: bool = False,
        border_chance: float = 0,
        stretch_chance: float = 0,
    ):
        self.rows = list(csv.DictReader(crops_csv.open()))
        self.crops = crops
        self.augmented = augmented
        self.border_chance = border_chance
        self.stretch_chance = stretch_chance

    def __len__(self):
        return len(self.rows)

    def load_image(self, index: int) -> np.ndarray:
        return cv2.imread(str(self.crops / self.rows[index]["path"]), cv2.IMREAD_GRAYSCALE)

    def aspect_ratios(self) -> list[float]:
        """The width of each crop over its height, as read from the image headers alone."""
        aspects = []
        for row in self.rows:
            with Image.open(self.crops / row["path"]) as image:
                aspects.append(image.width / image.height)
        return aspects

    def __getitem__(self, index: int) -> tuple[torch.Tensor, str]:
        image = self.load_image(index)
        if self.augmented:
            # Seeded from torch's generator, which the DataLoader seeds per worker and epoch.
            rng = np.random.default_rng(int(torch.randint(2**62, ())))
            if rng.random() < AUGMENT_CHANCE:
                # Stretching a blank crop would enlarge the writing of the row below into a digit.
                stretch_chance = self.stretch_chance if self.rows[index]["text"] else 0
                image = augment_borders(image, rng, self.border_chance, stretch_chance)
                image = augment(image, self.load_image(int(rng.integers(len(self)))), rng)
        return normalise_crop(Image.fromarray(image)), self.rows[index]["text"]


def collate_crops(batch: list[tuple[torch.Tensor, str]]) -> tuple[torch.Tensor, torch.Tensor, list[str]]:
    pixels, texts = zip(*batch)
    return *pad_to_batch(list(pixels)), list(texts)


class WidthSortedBatchSampler(torch.utils.data.Sampler):
    """An epoch of batches of crops drawn at random by `weights`, sorted by width per SORT_POOL_BATCHES batches."""

    def __init__(self, aspects: list[float], weights: list[float], batch_size: int):
        self.aspects = aspects
        self.weights = torch.tensor(weights, dtype=torch.double)
        self.batch_size = batch_size

    def __len__(self):
        return -(-len(self.aspects) // self.batch_size)

    def __iter__(self):
        drawn = torch.multinomial(self.weights, len(self.aspects), replacement=True).tolist()
        batches = []
        for start in range(0, len(drawn), SORT_POOL_BATCHES * self.batch_size):
            pool = sorted(drawn[start : start + SORT_POOL_BATCHES * self.batch_size], key=self.aspects.__getitem__)
            batches += [pool[i : i + self.batch_size] for i in range(0, len(pool), self.batch_size)]
        return iter([batches[i] for i in torch.randperm(len(batches)).tolist()])


def exact_match_per_model(rows: list[dict], readings: list[str]) -> dict[str, tuple[float, int]]:
    """Per OCR model, the share of readings equal to the `text`, and its number of crops."""
    correct = defaultdict(list)
    for row, reading in zip(rows, readings):
        if row["model"] in OCR_MODELS:
            correct[row["model"]].append(reading == row["text"])
    return {model: (sum(values) / len(values), len(values)) for model, values in correct.items()}


def macro_exact_match(per_model: dict[str, tuple[float, int]], min_crops: int) -> float:
    """The mean exact match over the models with at least `min_crops` crops, so the commonest does not dominate and a
    model of a few crops does not swing it, as in the evaluation; over all of them when none has that many."""
    shares = [share for share, crops in per_model.values() if crops >= min_crops]
    shares = shares or [share for share, _ in per_model.values()]
    return sum(shares) / len(shares)


def bf16_autocast(device: torch.device):
    """bf16 on a GPU; CTC runs in fp32 regardless."""
    return torch.autocast(device.type, dtype=torch.bfloat16, enabled=device.type == "cuda")


@torch.inference_mode()
def read_with_loss(
    model: CRNN, loader: DataLoader, device: torch.device
) -> tuple[list[str], list[torch.Tensor], float]:
    """Per crop of `loader`, in its order, the digits read and its `(frames, CTC_CLASSES)` logits; and the mean loss."""
    model.eval()
    readings, crop_logits, losses = [], [], []
    for pixels, widths, texts in loader:
        with bf16_autocast(device):
            logits = model(pixels.to(device), widths)
        logits = logits.float()
        lengths = frame_counts(widths)
        losses += (-text_log_probability(logits.log_softmax(dim=-1), lengths, texts, zero_infinity=True)).tolist()
        logits = logits.cpu()
        log_probs = logits.log_softmax(dim=-1)
        for i, length in enumerate(lengths.tolist()):
            readings.append(beam_search_digits(log_probs[:, i], length))
            crop_logits.append(logits[:length, i])
    return readings, crop_logits, sum(losses) / len(losses)


def fit_temperature(logits: list[torch.Tensor], texts: list[str]) -> float:
    """The temperature that minimizes the negative log-likelihood of the texts, by LBFGS on its logarithm."""
    lengths = torch.tensor([len(crop) for crop in logits])
    padded = nn.utils.rnn.pad_sequence(logits)
    log_temperature = torch.zeros((), requires_grad=True)
    optimizer = torch.optim.LBFGS([log_temperature], max_iter=100, line_search_fn="strong_wolfe")

    def closure():
        optimizer.zero_grad()
        log_probs = (padded / log_temperature.exp()).log_softmax(dim=-1)
        loss = -text_log_probability(log_probs, lengths, texts, zero_infinity=True).mean()
        loss.backward()
        return loss

    optimizer.step(closure)
    return log_temperature.exp().item()


def train_epoch(
    model: CRNN,
    ema: AveragedModel,
    loader: DataLoader,
    optimizer: torch.optim.Optimizer,
    scheduler: torch.optim.lr_scheduler.LRScheduler,
    config: dict,
    device: torch.device,
    epoch: int,
) -> float:
    """Train `model` for an epoch, updating its EMA after each step; the mean loss."""
    model.train()
    losses, grad_norms = [], []
    for pixels, widths, texts in loader:
        with bf16_autocast(device):
            logits = model(pixels.to(device), widths)
        log_probs = logits.float().log_softmax(dim=-1)
        loss = -text_log_probability(log_probs, frame_counts(widths), texts, zero_infinity=True).mean()
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        # The norm before clipping, which shows how often the clip applies.
        grad_norms.append(nn.utils.clip_grad_norm_(model.parameters(), config["gradient-clip"]).item())
        optimizer.step()
        scheduler.step()
        ema.update_parameters(model)
        losses.append(loss.item())
        if len(losses) % LOG_EVERY_STEPS == 0:
            # Named as the Hugging Face Trainer of `train_hf` logs them, so the runs compare in MLflow.
            metrics = {
                "loss": sum(losses[-LOG_EVERY_STEPS:]) / LOG_EVERY_STEPS,
                "grad_norm": sum(grad_norms[-LOG_EVERY_STEPS:]) / LOG_EVERY_STEPS,
                "learning_rate": scheduler.get_last_lr()[0],
                "epoch": epoch + len(losses) / len(loader),
            }
            log_metrics(metrics, epoch * len(loader) + len(losses))
    return sum(losses) / len(losses)


def train(config: dict, name: str, split: Path, crops: Path, output: Path, jobs: int):
    """Train a CRNN from scratch on the train split, keep the epoch whose EMA weights read the validate split best,
    fit the temperature of its confidence there, and save it to `output`."""
    set_experiment(EXPERIMENT)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    # For the initial weights; each epoch seeds again.
    torch.manual_seed(config["random-seed"])

    train_set = Crops(
        split / "train.csv",
        crops,
        augmented=True,
        border_chance=config["border-chance"],
        stretch_chance=config["stretch-chance"],
    )
    # Longer numbers are rarer, and a wrong digit in them costs more.
    weights = [config["long-weight"] if len(row["text"]) >= 3 else 1.0 for row in train_set.rows]
    batches = WidthSortedBatchSampler(train_set.aspect_ratios(), weights, config["batch-size"])
    loader = DataLoader(train_set, batch_sampler=batches, collate_fn=collate_crops, num_workers=jobs)
    validate_set = Crops(split / "validate.csv", crops)
    aspects = validate_set.aspect_ratios()
    order = sorted(range(len(validate_set)), key=aspects.__getitem__)
    validate_rows = [validate_set.rows[i] for i in order]
    validate_loader = DataLoader(
        validate_set,
        batch_sampler=[order[i : i + config["batch-size"]] for i in range(0, len(order), config["batch-size"])],
        collate_fn=collate_crops,
        num_workers=jobs,
    )

    model = CRNN(config["height-pooling"]).to(device)
    ema = AveragedModel(model, multi_avg_fn=get_ema_multi_avg_fn(config["ema-decay"]), use_buffers=True)
    # No weight decay on the norms and biases.
    optimizer = torch.optim.AdamW(
        [
            {"params": [p for p in model.parameters() if p.ndim > 1], "weight_decay": config["weight-decay"]},
            {"params": [p for p in model.parameters() if p.ndim <= 1], "weight_decay": 0.0},
        ],
        lr=config["learning-rate"],
    )
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer,
        max_lr=config["learning-rate"],
        total_steps=config["epochs"] * len(batches),
        pct_start=config["warmup-ratio"],
    )
    progress = {
        "epoch": 0,
        "best_exact_match": -1.0,
        "best_macro_exact_match": 0.0,
        "best_epoch": 0,
        "train_losses": [],
        "run_id": None,
    }
    best_weights = None
    discard_stale_checkpoints(CHECKPOINT_ROOT / name, config)
    checkpoint = CHECKPOINT_ROOT / name / "last.pt"
    if checkpoint.exists():
        logger.info("Resuming from %s", checkpoint)
        state = torch.load(checkpoint, map_location=device)
        model.load_state_dict(state["model"])
        ema.load_state_dict(state["ema"])
        optimizer.load_state_dict(state["optimizer"])
        scheduler.load_state_dict(state["scheduler"])
        progress, best_weights = state["progress"], state["best_weights"]

    # Once the model is saved, an unreachable MLflow must not fail the stage, also when closing the run.
    saved = False
    try:
        with mlflow.start_run(run_id=progress["run_id"], run_name=name) as run:
            if progress["run_id"] is None:
                progress["run_id"] = run.info.run_id
                set_tags(
                    {
                        "split_md5": split_md5(),
                        "gpu": torch.cuda.get_device_name() if torch.cuda.is_available() else "cpu",
                        "instance_type": os.environ.get("INSTANCE_TYPE", "local"),
                    }
                )
                mlflow.log_params({f"train.{key}": value for key, value in {"name": name, **config}.items()})
            for epoch in range(progress["epoch"], config["epochs"]):
                # Checked first, so a run resumed after its last epoch does not train another.
                if epoch - progress["best_epoch"] >= config["patience"]:
                    logger.info("%s: no better epoch in %d, stopping", name, config["patience"])
                    break
                # Not before the first epoch, which leaves no best one to save.
                if progress["epoch"] and stop_requested(CHECKPOINT_ROOT / name):
                    break
                # Per epoch, so a resumed run draws and augments as an uninterrupted one.
                torch.manual_seed(config["random-seed"] + epoch)
                train_loss = train_epoch(model, ema, loader, optimizer, scheduler, config, device, epoch)
                readings, _, validate_loss = read_with_loss(ema.module, validate_loader, device)
                per_model = exact_match_per_model(validate_rows, readings)
                # `eval_` as the Trainer's evaluation metrics; the macro and per-model scores are the CRNN's own.
                metrics = {
                    "eval_loss": validate_loss,
                    "eval_exact_match": sum(r == row["text"] for r, row in zip(readings, validate_rows))
                    / len(readings),
                    "eval_macro_exact_match": macro_exact_match(per_model, config["macro-min-crops"]),
                    **{f"eval_exact_match/{model}": share for model, (share, _) in per_model.items()},
                    "epoch": epoch + 1,
                }
                logger.info("%s epoch %d: train loss %.4f, %s", name, epoch + 1, train_loss, metrics)
                progress["train_losses"].append(train_loss)
                # The pooled score, as `train_hf` picks its epoch: the macro one swings on a few crops of a small model.
                if metrics["eval_exact_match"] > progress["best_exact_match"]:
                    progress |= {
                        "best_exact_match": metrics["eval_exact_match"],
                        "best_macro_exact_match": metrics["eval_macro_exact_match"],
                        "best_epoch": epoch + 1,
                    }
                    best_weights = {key: value.clone() for key, value in ema.module.state_dict().items()}
                progress["epoch"] = epoch + 1
                save_checkpoint(
                    checkpoint,
                    model=model.state_dict(),
                    ema=ema.state_dict(),
                    optimizer=optimizer.state_dict(),
                    scheduler=scheduler.state_dict(),
                    progress=progress,
                    best_weights=best_weights,
                )
                log_metrics(metrics, (epoch + 1) * len(batches))

            best = ema.module
            best.load_state_dict(best_weights)
            _, logits, _ = read_with_loss(best, validate_loader, device)
            temperature = fit_temperature(logits, [row["text"] for row in validate_rows])
            best.cpu().save(output)
            (output / "temperature.json").write_text(json.dumps({"temperature": temperature}))
            (output / "training_run.json").write_text(json.dumps({"run_id": run.info.run_id}))
            shutil.rmtree(CHECKPOINT_ROOT / name)
            saved = True
            mlflow.log_metrics(
                {
                    # The mean loss over all epochs, as the Trainer's `train_loss`.
                    "train_loss": sum(progress["train_losses"]) / len(progress["train_losses"]),
                    "best_exact_match": progress["best_exact_match"],
                    "best_macro_exact_match": progress["best_macro_exact_match"],
                    "best_epoch": progress["best_epoch"],
                    "temperature": temperature,
                }
            )
    except MlflowException as error:
        if not saved:
            raise
        logger.warning("MLflow unreachable after the model was saved: %s", error)

    logger.info(
        "%s: best validation exact match %.4f, temperature %.2f", name, progress["best_exact_match"], temperature
    )


def main():
    """Train a variant of `train_crnn.variants`, with the `train_crnn.defaults` it does not set, and log the run to
    MLflow."""
    params = api.params_show()
    args = get_args()
    config = params["train_crnn"]["defaults"] | params["train_crnn"]["variants"][args.variant]
    # The same models count in the macro score that picks the epoch as in the evaluation's.
    config["macro-min-crops"] = params["evaluate"]["macro-min-crops"]
    train(config, args.variant, Path(args.split), Path(args.crops), Path(args.output), params["jobs"])


if __name__ == "__main__":
    main()
