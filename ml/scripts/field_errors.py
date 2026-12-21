"""Run a trained field detector on the pages of `field_labels` and write where it disagrees with their areas, to find
the labels to correct and the layouts it misses.

Takes a model folder of `train_field_detector`, or the `last.pt` of an interrupted run for its best epoch so far.
`browse_field_labels.py --predictions` shows the result."""

import argparse
import json
from collections import Counter
from pathlib import Path

import torch
from dvc import api
from torch.utils.data import DataLoader

from pv_ocr.utils.field_detector import FIELD_CLASSES, MIN_FIELD_SCORE, FieldDetectionNetwork
from scripts.train_field_detector import LabelledPages, collate_pages, matched_pairs

SPLITS = ("train", "validate", "test")
PAGES_PER_PROGRESS_LINE = 1000
"""Progress is printed after every so many pages."""


def get_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("labels", type=Path, help="The output of field_labels")
    parser.add_argument("weights", type=Path, help="A model folder, or a checkpoint's last.pt")
    parser.add_argument("output", type=Path, help="The JSON-file to write")
    parser.add_argument("--splits", nargs="+", choices=SPLITS, default=["validate", "test"])
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument(
        "--unmasked", action="store_true", help="Leave the ignored areas visible, to see what the model finds in them"
    )
    return parser.parse_args()


def load_model(weights: Path, long_side: int) -> FieldDetectionNetwork:
    if weights.is_dir():
        return FieldDetectionNetwork.load(weights)
    model = FieldDetectionNetwork(long_side)
    model.load_state_dict(torch.load(weights, map_location="cpu")["best_weights"])
    return model


@torch.inference_mode()
def page_errors(
    model: FieldDetectionNetwork, labels: list[dict], root: Path, batch_size: int, jobs: int, masked: bool = True
) -> list[dict]:
    """Per page the fields found, as in `labels.json`, and per class the areas missed and the fields found extra."""
    device = next(model.parameters()).device
    pages = LabelledPages(labels, root, masked=masked)
    loader = DataLoader(pages, batch_size=batch_size, collate_fn=collate_pages, num_workers=jobs)
    page_labels = iter(labels)
    errors = []
    for images, targets in loader:
        for found, target in zip(model([image.to(device) for image in images]), targets):
            label = next(page_labels)
            found = {key: value.cpu() for key, value in found.items()}
            kept = found["scores"] >= MIN_FIELD_SCORE
            page = {
                "image": label["image"],
                "boxes": [
                    [round(x0, 1), round(y0, 1), round(x1 - x0, 1), round(y1 - y0, 1)]
                    for x0, y0, x1, y1 in found["boxes"][kept].tolist()
                ],
                "classes": [FIELD_CLASSES[i - 1] for i in found["labels"][kept].tolist()],
                "scores": [round(score, 3) for score in found["scores"][kept].tolist()],
            }
            for index, kind in enumerate(FIELD_CLASSES, 1):
                ours = {key: value[found["labels"] == index] for key, value in found.items()}
                theirs = {key: value[target["labels"] == index] for key, value in target.items()}
                matched = len(matched_pairs(ours, theirs))
                page[f"missed/{kind}"] = len(theirs["boxes"]) - matched
                page[f"extra/{kind}"] = int((ours["scores"] >= MIN_FIELD_SCORE).sum()) - matched
            errors.append(page)
            if len(errors) % PAGES_PER_PROGRESS_LINE == 0:
                print(f"{len(errors)} of {len(labels)} pages", flush=True)
    return errors


def main():
    args = get_args()
    params = api.params_show()
    root = args.labels
    labels = [label for label in json.loads((root / "labels.json").read_text()) if label["split"] in args.splits]
    model = load_model(args.weights, params["field_labels"]["long-side"])
    model.to(torch.device("cuda" if torch.cuda.is_available() else "cpu")).eval()
    errors = page_errors(model, labels, root, args.batch_size, params["jobs"], masked=not args.unmasked)
    args.output.write_text(json.dumps(errors, indent=1))

    # The pages with a disagreement, by model and content, the most first.
    wrong = Counter()
    for label, page in zip(labels, errors):
        if any(page[f"{error}/{kind}"] for error in ("missed", "extra") for kind in FIELD_CLASSES):
            wrong[label["model"], label["content"]] += 1
    total = Counter((label["model"], label["content"]) for label in labels)
    print(f"{sum(wrong.values())} of {len(labels)} pages disagree")
    for (model_name, content), count in wrong.most_common():
        print(f"{model_name:12} {content:28} {count:5} of {total[model_name, content]}")


if __name__ == "__main__":
    main()
