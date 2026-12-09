import argparse
import csv
import json
import logging
import random
from pathlib import Path

import mlflow
import torch
from dvc import api
from matplotlib.figure import Figure
from PIL import Image
from pv_ocr.readers.crnn import CRNN, beam_search_digits, frame_counts, normalise_crop, pad_to_batch

from scripts.tracking import set_experiment

EXPERIMENT = "number-reader-training"
"""The experiment of the training run the maps are logged to."""
BATCH_SIZE = 64
"""The crops read at a time."""
GRID_COLUMNS = 4

logger = logging.getLogger(__name__)


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("checkpoint", help="A model of train_crnn with attention pooling")
    parser.add_argument("crops_csv", help="The validate split, listing crops as crops.csv does")
    parser.add_argument("crops", help="The output of extract_crops")
    parser.add_argument("output")
    return parser.parse_args()


@torch.inference_mode()
def attention_per_crop(model: CRNN, rows: list[dict], crops: Path) -> list[dict]:
    """Per row, its preprocessed crop, the digits read and the `(4, frames)` attention weights."""
    results = []
    for start in range(0, len(rows), BATCH_SIZE):
        batch = rows[start : start + BATCH_SIZE]
        pixels = []
        for row in batch:
            with Image.open(crops / row["path"]) as image:
                pixels.append(normalise_crop(image))
        padded, widths = pad_to_batch(pixels)
        logits, weights = model(padded, widths, return_attention=True)
        log_probs = logits.log_softmax(dim=-1)
        for i, (row, crop, length) in enumerate(zip(batch, pixels, frame_counts(widths).tolist())):
            reading = beam_search_digits(log_probs[:, i], length)
            results.append({"row": row, "pixels": crop[0], "reading": reading, "weights": weights[i, :, :length]})
    return results


def render_attention_grid(results: list[dict], title: str) -> Figure:
    """The crops with their attention weights over them in red: per frame, the share of each row of features."""
    rows = -(-len(results) // GRID_COLUMNS)
    figure = Figure(figsize=(4 * GRID_COLUMNS, 1.3 * rows + 0.5), layout="constrained")
    figure.suptitle(title)
    for axes in figure.subplots(rows, GRID_COLUMNS, squeeze=False).flat:
        axes.axis("off")
    for axes, result in zip(figure.axes, results):
        height, width = result["pixels"].shape
        axes.imshow(result["pixels"], cmap="gray_r", vmin=0, vmax=1)
        weights = result["weights"].numpy()
        axes.imshow(weights, cmap="Reds", vmin=0, vmax=1, alpha=0.8 * weights, extent=(0, width, height, 0))
        axes.set_title(f"{result['row']['text'] or '∅'} read as {result['reading'] or '∅'}", fontsize=8)
    return figure


def main():
    """Render the attention weights of a CRNN over a fixed sample of crops, as read correctly and as misread, to check
    that they fall on the digits rather than on the row below or the table lines, and log them to its training run."""
    params = api.params_show()["attention_maps"]
    args = get_args()
    set_experiment(EXPERIMENT)
    checkpoint, output = Path(args.checkpoint), Path(args.output)
    model = CRNN.load(checkpoint).eval()
    if model.config["height_pooling"] != "attention":
        raise SystemExit(f"{checkpoint} has no attention pooling")

    rows = list(csv.DictReader(Path(args.crops_csv).open()))
    rows = random.Random(params["random-seed"]).sample(rows, min(params["pool"], len(rows)))
    results = attention_per_crop(model, rows, Path(args.crops))
    groups = {
        "correct": [result for result in results if result["reading"] == result["row"]["text"]],
        "misreads": [result for result in results if result["reading"] != result["row"]["text"]],
    }
    output.mkdir(parents=True, exist_ok=True)
    for name, group in groups.items():
        logger.info("%s: %d of %d crops", name, len(group), len(results))
        if group:
            render_attention_grid(group[: params["crops"]], f"{checkpoint.name}: {name}").savefig(
                output / f"{name}.png", dpi=150
            )

    training_run = json.loads((checkpoint / "training_run.json").read_text())
    with mlflow.start_run(run_id=training_run["run_id"]):
        mlflow.log_artifacts(str(output), "attention")


if __name__ == "__main__":
    main()
