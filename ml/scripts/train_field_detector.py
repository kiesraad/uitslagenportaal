import argparse
import json
import logging
import math
import os
import shutil
from collections import Counter
from pathlib import Path

import cv2
import mlflow
import numpy as np
import torch
from dvc import api
from mlflow.exceptions import MlflowException
from torch import nn
from torch.optim.swa_utils import AveragedModel, get_ema_multi_avg_fn
from torch.utils.data import DataLoader, WeightedRandomSampler
from torchvision import tv_tensors
from torchvision.transforms import v2

from pv_ocr.utils.field_detector import FIELD_CLASSES, MIN_FIELD_SCORE, FieldDetectionNetwork, page_tensor
from scripts.augment import SCALE_RANGE, blur_and_add_noise, fade_ink, paper_level, rotate_page
from scripts.tracking import discard_stale_checkpoints, set_experiment, set_tags, stop_requested
from scripts.train_crnn import log_metrics, save_checkpoint

EXPERIMENT = "field-detector-training"
CHECKPOINT_ROOT = Path("data/train-checkpoints")
"""Outside the stage's out, which DVC deletes before a run, so an interrupted run resumes; git ignores it."""
MAX_TRANSLATE_SHARE = 0.03
"""How far a training page shifts, as a share of its width and height."""
LOG_EVERY_STEPS = 50
"""The training loss is logged every so many steps, for progress during an epoch."""
MAX_FIELD_EDGE_ERROR = 6.0
"""How far, in pixels of the page as scaled for the model, the furthest edge of a field found may be from its area for
it to count. Every edge weighs the same, unlike IoU, which lets the left and right edges of these wide fields be off
about three times as far as the top and bottom ones."""
JPEG_CHANCE = 0.3
"""The chance that a training page is saved as a JPEG first, for its compression artefacts."""
JPEG_QUALITY_RANGE = (40, 90)
"""The JPEG quality such a page is saved at."""

logger = logging.getLogger(__name__)


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("labels", help="The output of field_labels")
    parser.add_argument("output")
    return parser.parse_args()


class LabelledPages(torch.utils.data.Dataset):
    """Pages of `labels.json` with their areas as Faster R-CNN targets; `augmented` for training.

    Its ignored areas, rows without a label, are painted over with paper, so they are not learnt as background; unless
    not `masked`, to see what the model finds in them."""

    def __init__(self, labels: list[dict], root: Path, augmented: bool = False, masked: bool = True):
        self.labels = labels
        self.root = root
        self.augmented = augmented
        self.masked = masked

    def __len__(self):
        return len(self.labels)

    def __getitem__(self, index: int) -> tuple[torch.Tensor, dict]:
        label = self.labels[index]
        gray = cv2.imread(str(self.root / label["image"]), cv2.IMREAD_GRAYSCALE)
        paper = int(np.median(gray))
        for x, y, w, h in label["ignored"] if self.masked else []:
            gray[round(y) : round(y + h), round(x) : round(x + w)] = paper
        boxes = np.array([[x, y, x + w, y + h] for x, y, w, h in label["boxes"]], dtype=np.float32).reshape(-1, 4)
        classes = torch.tensor([FIELD_CLASSES.index(kind) + 1 for kind in label["classes"]], dtype=torch.int64)
        if self.augmented:
            gray, boxes, classes = self.augment(gray, boxes, classes)
        return page_tensor(gray), {"boxes": torch.as_tensor(boxes, dtype=torch.float32), "labels": classes}

    @staticmethod
    def augment(
        gray: np.ndarray, boxes: np.ndarray, classes: torch.Tensor
    ) -> tuple[np.ndarray, torch.Tensor, torch.Tensor]:
        """A training variant of a page: turned, scaled and shifted with its boxes, then its ink faded, blurred and
        noised, and last JPEG artefacts, as a scan gets them."""
        # Seeded from torch's generator, which the DataLoader seeds per worker and epoch.
        rng = np.random.default_rng(int(torch.randint(2**62, ())))
        gray, boxes = rotate_page(gray, boxes, rng)
        move = v2.Compose(
            [
                v2.RandomAffine(
                    degrees=0,
                    translate=(MAX_TRANSLATE_SHARE, MAX_TRANSLATE_SHARE),
                    scale=SCALE_RANGE,
                    fill=paper_level(gray),
                ),
                # Drops the boxes moved off the page, with their labels.
                v2.SanitizeBoundingBoxes(),
            ]
        )
        image, target = move(
            tv_tensors.Image(torch.from_numpy(gray)[None]),
            {"boxes": tv_tensors.BoundingBoxes(boxes, format="XYXY", canvas_size=gray.shape), "labels": classes},
        )
        gray = blur_and_add_noise(fade_ink(image[0].numpy(), rng), rng)
        if rng.random() < JPEG_CHANCE:
            quality = int(rng.integers(*JPEG_QUALITY_RANGE))
            gray = cv2.imdecode(
                cv2.imencode(".jpg", gray, [cv2.IMWRITE_JPEG_QUALITY, quality])[1], cv2.IMREAD_GRAYSCALE
            )
        return gray, target["boxes"].as_subclass(torch.Tensor), target["labels"]


def collate_pages(batch: list[tuple[torch.Tensor, dict]]) -> tuple[list[torch.Tensor], list[dict]]:
    """The pages and targets of a batch as two lists, as the detector takes pages of different sizes."""
    images, targets = zip(*batch)
    return list(images), list(targets)


def sample_weights(labels: list[dict], hand_weight: float) -> list[float]:
    """A weight per page by which training draws it: the inverse square root of the pages of its gemeente, model and
    content, so a common layout doesn't swamp the rare ones, and `hand_weight` times that for a page drawn by hand."""
    group = [(str(Path(label["pdf"]).parent), label["model"], label["content"]) for label in labels]
    sizes = Counter(group)
    return [
        (hand_weight if label["source"] == "hand" else 1.0) / math.sqrt(sizes[key]) for key, label in zip(group, labels)
    ]


def matched_pairs(found: dict, target: dict) -> list[tuple[torch.Tensor, torch.Tensor]]:
    """The fields found and the target areas they match: of the same class with no edge more than MAX_FIELD_EDGE_ERROR
    off, each field in score order taking the untaken area its furthest edge is nearest to."""
    keep = found["scores"] >= MIN_FIELD_SCORE
    boxes, labels = found["boxes"][keep], found["labels"][keep]
    if not len(boxes) or not len(target["boxes"]):
        return []
    edge_errors = (boxes[:, None, :] - target["boxes"][None, :, :]).abs().amax(-1)
    edge_errors[labels[:, None] != target["labels"][None, :]] = math.inf
    pairs, taken = [], set()
    # Detections come sorted by score.
    for box, row in zip(boxes, edge_errors):
        candidates = [
            (error, i) for i, error in enumerate(row.tolist()) if error <= MAX_FIELD_EDGE_ERROR and i not in taken
        ]
        if candidates:
            taken.add(index := min(candidates)[1])
            pairs.append((box, target["boxes"][index]))
    return pairs


@torch.inference_mode()
def field_scores(model: FieldDetectionNetwork, loader: DataLoader, device: torch.device) -> dict[str, float]:
    """Precision and recall of the areas found within MAX_FIELD_EDGE_ERROR, over all and per class, and their F1; and
    the median and 95th percentile of the edge error of the matches: how far their furthest edge is off, in the pixels
    of the pages as scaled for the model."""
    model.eval()
    counts = Counter()
    edge_errors = []
    for images, targets in loader:
        # In fp32, as in training: bf16 would round a coordinate of about 1000 to 4 or 8 pixels.
        found = model([image.to(device) for image in images])
        for page, target in zip(found, targets):
            page = {key: value.cpu() for key, value in page.items()}
            for label, kind in enumerate(FIELD_CLASSES, 1):
                pairs = matched_pairs(
                    {key: value[page["labels"] == label] for key, value in page.items()},
                    {key: value[target["labels"] == label] for key, value in target.items()},
                )
                counts[f"matched/{kind}"] += len(pairs)
                edge_errors += [float((box - area).abs().max()) for box, area in pairs]
                counts[f"found/{kind}"] += int(((page["labels"] == label) & (page["scores"] >= MIN_FIELD_SCORE)).sum())
                counts[f"expected/{kind}"] += int((target["labels"] == label).sum())
    scores = {}
    for kind in ("", *FIELD_CLASSES):
        suffix = f"/{kind}" if kind else ""
        matched = sum(counts[f"matched/{k}"] for k in ([kind] if kind else FIELD_CLASSES))
        found = sum(counts[f"found/{k}"] for k in ([kind] if kind else FIELD_CLASSES))
        expected = sum(counts[f"expected/{k}"] for k in ([kind] if kind else FIELD_CLASSES))
        scores[f"precision{suffix}"] = matched / found if found else 0.0
        scores[f"recall{suffix}"] = matched / expected if expected else 0.0
    precision, recall = scores["precision"], scores["recall"]
    scores["f1"] = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    scores["edge_error"] = float(np.median(edge_errors)) if edge_errors else 0.0
    scores["edge_error_p95"] = float(np.percentile(edge_errors, 95)) if edge_errors else 0.0
    return scores


def train_epoch(
    model: FieldDetectionNetwork,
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
    losses = []
    for images, targets in loader:
        targets = [{key: value.to(device) for key, value in target.items()} for target in targets]
        loss_parts = model([image.to(device) for image in images], targets)
        loss = sum(loss_parts.values())
        optimizer.zero_grad(set_to_none=True)
        loss.backward()
        nn.utils.clip_grad_norm_(model.parameters(), config["gradient-clip"])
        optimizer.step()
        scheduler.step()
        ema.update_parameters(model)
        losses.append(loss.item())
        if len(losses) % LOG_EVERY_STEPS == 0:
            metrics = {f"train_{name}": part.item() for name, part in loss_parts.items()}
            metrics |= {
                "loss": sum(losses[-LOG_EVERY_STEPS:]) / LOG_EVERY_STEPS,
                "learning_rate": scheduler.get_last_lr()[0],
                "epoch": epoch + len(losses) / len(loader),
            }
            log_metrics(metrics, epoch * len(loader) + len(losses))
    return sum(losses) / len(losses)


def train(config: dict, root: Path, output: Path, jobs: int):
    """Train the field detector from scratch on the train pages, keep the epoch whose EMA weights place the validate
    pages' areas best, and save it to `output`. The pages `check_areas` checks and the doubtful ones are left out."""
    set_experiment(EXPERIMENT)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    torch.manual_seed(config["random-seed"])

    labels = json.loads((root / "labels.json").read_text())
    # Pages the checks find doubtful are left out of both, as their areas may well be wrong.
    labels = [label for label in labels if not label["doubtful"]]
    train_labels = [label for label in labels if label["split"] == "train" and not label["checked"]]
    validate_labels = [label for label in labels if label["split"] == "validate" and not label["checked"]]
    if config["validate-pages"] and len(validate_labels) > config["validate-pages"]:
        rng = np.random.default_rng(config["random-seed"])
        validate_labels = [
            validate_labels[i] for i in sorted(rng.permutation(len(validate_labels))[: config["validate-pages"]])
        ]
    logger.info("%d train pages, %d validate pages", len(train_labels), len(validate_labels))

    weights = sample_weights(train_labels, config["hand-weight"])
    loader = DataLoader(
        LabelledPages(train_labels, root, augmented=True),
        batch_size=config["batch-size"],
        sampler=WeightedRandomSampler(weights, len(weights)),
        collate_fn=collate_pages,
        num_workers=jobs,
    )
    validate_loader = DataLoader(
        LabelledPages(validate_labels, root),
        batch_size=config["batch-size"],
        collate_fn=collate_pages,
        num_workers=jobs,
    )

    model = FieldDetectionNetwork(config["long-side"]).to(device)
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
        total_steps=config["epochs"] * len(loader),
        pct_start=config["warmup-ratio"],
    )
    progress = {"epoch": 0, "best_f1": -1.0, "best_epoch": 0, "best_scores": {}, "run_id": None}
    best_weights = None
    name = output.name
    discard_stale_checkpoints(CHECKPOINT_ROOT / name, config, root / "labels.json")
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
                        "gpu": torch.cuda.get_device_name() if torch.cuda.is_available() else "cpu",
                        "instance_type": os.environ.get("INSTANCE_TYPE", "local"),
                    }
                )
                mlflow.log_params({f"train.{key}": value for key, value in config.items()})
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
                scores = field_scores(ema.module, validate_loader, device)
                metrics = {f"eval_{key}": value for key, value in scores.items()} | {"epoch": epoch + 1}
                logger.info("%s epoch %d: train loss %.4f, %s", name, epoch + 1, train_loss, metrics)
                if scores["f1"] > progress["best_f1"]:
                    progress |= {"best_f1": scores["f1"], "best_epoch": epoch + 1, "best_scores": scores}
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
                log_metrics(metrics, (epoch + 1) * len(loader))

            best = ema.module
            best.load_state_dict(best_weights)
            best.cpu().save(output)
            (output / "training_run.json").write_text(json.dumps({"run_id": run.info.run_id}))
            shutil.rmtree(CHECKPOINT_ROOT / name)
            saved = True
            mlflow.log_metrics(
                {f"best_{key}": value for key, value in progress["best_scores"].items()}
                | {"best_epoch": progress["best_epoch"]}
            )
    except MlflowException as error:
        if not saved:
            raise
        logger.warning("MLflow unreachable after the model was saved: %s", error)

    logger.info("%s: best validation F1 %.4f at epoch %d", name, progress["best_f1"], progress["best_epoch"])


def main():
    """Train the field detector on the pages `field_labels` wrote, and log the run to MLflow."""
    params = api.params_show()
    args = get_args()
    # The pages are already scaled to it; the model leaves them so.
    config = params["train_field_detector"] | {"long-side": params["field_labels"]["long-side"]}
    train(config, Path(args.labels), Path(args.output), params["jobs"])


if __name__ == "__main__":
    main()
