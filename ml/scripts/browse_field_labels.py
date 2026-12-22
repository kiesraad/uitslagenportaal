# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = ["fiftyone>=1.22"]
# ///
"""Browse the pages of `field_labels` with their areas in FiftyOne, to check them by hand and tag the wrong ones.

FiftyOne needs OpenCV 4, the project OpenCV 5, so this runs on the host in its own environment rather than in the ml
service: `uv run ml/scripts/browse_field_labels.py`."""

import argparse
import csv
import json
import random
import sys
from pathlib import Path

import fiftyone as fo
from fiftyone import ViewField as F
from PIL import Image

SPLITS = ("train", "validate", "test")
MIN_IOU = 0.8
"""As `check_areas.MIN_IOU`, which this script cannot import, running outside the ml service. FiftyOne matches on IoU
only, so it is looser on the left and right edges than the edge match of `train_field_detector`."""
TOTAL_SUFFIX = "-total"
"""As `field_labels.TOTAL_SUFFIX`. A list's total is not drawn by hand: `field_labels` finds it, or takes it from
`total-labels.json`."""


def detections(
    boxes: list, kinds: list[str], fields: list[str | None], width: int, height: int, scores: list[float] | None = None
) -> fo.Detections:
    """Boxes in an image's pixels as FiftyOne detections, whose boxes are shares of its width and height."""
    return fo.Detections(
        detections=[
            fo.Detection(
                label=kind, bounding_box=[x / width, y / height, w / width, h / height], field=field, confidence=score
            )
            for (x, y, w, h), kind, field, score in zip(boxes, kinds, fields, scores or [None] * len(boxes))
        ]
    )


def load(name: str, labels_dir: Path, pages_csv: Path) -> fo.Dataset:
    """A dataset of the pages in `labels.json`: the areas as `ground_truth`, the rows past the list as `ignored`, and
    from `pages.csv` the rotation (the detectors', also on hand pages) and the tables whose right border was
    estimated, to select on."""
    labels = json.loads((labels_dir / "labels.json").read_text())
    with pages_csv.open() as file:
        pages = {(row["pdf"], int(row["page"])): row for row in csv.DictReader(file)}
    dataset = fo.Dataset(name, overwrite=True, persistent=True)
    samples = []
    for label in labels:
        path = (labels_dir / label["image"]).resolve()
        with Image.open(path) as image:
            width, height = image.size
        ignored = len(label["ignored"])
        page = pages.get((label["pdf"], label["page"]), {})
        samples.append(
            fo.Sample(
                filepath=str(path),
                ground_truth=detections(label["boxes"], label["classes"], label["fields"], width, height),
                ignored=detections(label["ignored"], ["ignored"] * ignored, [None] * ignored, width, height),
                pdf=label["pdf"],
                page=label["page"],
                gemeente=str(Path(label["pdf"]).parent),
                model=label["model"],
                content=label["content"],
                split=label["split"],
                source=label["source"],
                checked=label["checked"],
                doubtful=label.get("doubtful", []),
                scale=label["scale"],
                width=width,
                height=height,
                rotation=float(page.get("rotation") or 0.0),
                estimated=int(page.get("estimated") or 0),
                past_list=int(page.get("past_list") or 0),
            )
        )
    dataset.add_samples(samples)
    return dataset


def add_predictions(dataset: fo.Dataset, path: Path, labels_dir: Path):
    """Add the fields `field_errors.py` found as `predictions`, replacing those of an earlier file, with each page's
    `missed` and `extra` counts by its edge match, to sort on; and match them to the areas at the IoU `check_areas`
    asks, marking each box tp, fp or fn in `eval`; the match takes about 20 minutes for all pages."""
    for field in ("predictions", "missed", "extra"):
        if dataset.has_sample_field(field):
            dataset.clear_sample_field(field)
    pages = {str((labels_dir / page["image"]).resolve()): page for page in json.loads(path.read_text())}
    found = dataset.select_by("filepath", list(pages))
    sizes = {
        filepath: (width, height) for filepath, width, height in zip(*found.values(["filepath", "width", "height"]))
    }
    # Pages no longer in labels.json are left out.
    pages = {filepath: page for filepath, page in pages.items() if filepath in sizes}
    predictions, missed, extra = {}, {}, {}
    for filepath, page in pages.items():
        count = len(page["boxes"])
        predictions[filepath] = detections(
            page["boxes"], page["classes"], [None] * count, *sizes[filepath], page["scores"]
        )
        missed[filepath] = sum(value for key, value in page.items() if key.startswith("missed/"))
        extra[filepath] = sum(value for key, value in page.items() if key.startswith("extra/"))
    found.set_values("predictions", predictions, key_field="filepath")
    found.set_values("missed", missed, key_field="filepath")
    found.set_values("extra", extra, key_field="filepath")
    if "eval" in dataset.list_evaluations():
        dataset.delete_evaluation("eval")
    found.evaluate_detections("predictions", gt_field="ground_truth", eval_key="eval", iou=MIN_IOU, classwise=True)
    print(f"predictions of {len(pages)} pages added; {len(found.match((F('missed') > 0) | (F('extra') > 0)))} disagree")


def selects(args) -> bool:
    return bool(
        args.split
        or args.model
        or args.content
        or args.estimated
        or args.doubtful
        or args.hand
        or args.predicted
        or args.disagree
        or args.take is not None
    )


def saved_view(dataset: fo.Dataset, args) -> fo.DatasetView:
    """The view saved as `args.view`, saved anew when pages are selected for it: a fixed random set to check by hand."""
    if not selects(args):
        if args.view not in dataset.list_saved_views():
            saved = ", ".join(dataset.list_saved_views()) or "none"
            sys.exit(f"No view {args.view!r}, as --reload drops the views you saved; saved: {saved}")
        return dataset.load_saved_view(args.view)
    view = dataset.view()
    if args.split:
        view = view.match(F("split") == args.split)
    if args.model:
        view = view.match(F("model") == args.model)
    if args.content:
        view = view.match(F("content") == args.content)
    if args.estimated:
        view = view.match(F("estimated") > 0)
    if args.doubtful:
        view = view.match(F("doubtful").length() > 0)
    if args.hand:
        view = view.match(F("source") == "hand")
    if (args.predicted or args.disagree) and "eval" not in dataset.list_evaluations():
        sys.exit("--predicted and --disagree need the predictions added with --predictions first")
    if args.predicted:
        view = view.exists("predictions")
    if args.disagree:
        view = view.match((F("missed") > 0) | (F("extra") > 0)).sort_by(F("missed") + F("extra"), reverse=True)
    if args.take is not None:
        # Picked by path rather than with `take`, whose order changes when the dataset is loaded again.
        paths = sorted(view.values("filepath"))
        view = view.select_by("filepath", random.Random(0).sample(paths, min(args.take, len(paths))))
    dataset.save_view(args.view, view, overwrite=True)
    return view


def export_tags(pages: fo.Dataset | fo.DatasetView, output: Path, hand_labels: Path):
    """Write the tagged pages as `area-labels.json` takes them, with their tags: the areas as they are now, in the
    pixels of the page rendered for `extract_crops` and turned by `rotation`, to correct and add there. A page drawn
    by hand has the rotation of its entry in `hand_labels`, as `field_labels` renders it; the others the detectors'.
    A list's total is left out, as `area-labels.json` takes no total."""
    tagged = pages.match_tags(pages.distinct("tags"))
    hand = json.loads(hand_labels.read_text()) if len(tagged.match(F("source") == "hand")) else []
    hand_rotations = {(drawn["pdf"], int(drawn["page"])): float(drawn.get("rotation", 0.0)) for drawn in hand}
    exported = []
    for sample in tagged:
        to_page = (sample.width / sample.scale, sample.height / sample.scale)
        exported.append(
            {
                "pdf": sample.pdf,
                "page": sample.page,
                "model": sample.model,
                "content": sample.content,
                "rotation": hand_rotations[sample.pdf, sample.page] if sample.source == "hand" else sample.rotation,
                "past_list": sample.past_list,
                "tags": sample.tags,
                "areas": {
                    detection.field: [round(value * to_page[i % 2]) for i, value in enumerate(detection.bounding_box)]
                    for detection in sample.ground_truth.detections
                    if not detection.field.endswith(TOTAL_SUFFIX)
                },
            }
        )
    output.write_text(json.dumps(exported, indent=1))
    print(f"{len(tagged)} tagged pages written to {output}")


def get_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "labels", type=Path, nargs="?", default=Path("ml/data/field-labels"), help="field_labels output"
    )
    parser.add_argument(
        "--pages",
        type=Path,
        default=Path("ml/data/crops-rules/pages.csv"),
        help="pages.csv of extract_crops --areas rules, as the pages of field-labels are deskewed by the rules",
    )
    parser.add_argument(
        "--hand-labels",
        type=Path,
        default=Path("ml/data/area-labels.json"),
        help="The hand-drawn pages, for the export",
    )
    parser.add_argument("--name", default="field-labels", help="The FiftyOne dataset; another one keeps its own tags")
    parser.add_argument("--reload", action="store_true", help="Load labels.json again, which drops the tags given")
    parser.add_argument("--predictions", type=Path, help="Add the fields field_errors.py found, from this JSON-file")
    parser.add_argument("--export-tags", type=Path, help="Write the tagged pages to this JSON-file instead of browsing")
    parser.add_argument("--view", help="Open this saved view, saved anew with the pages the options below select")
    parser.add_argument("--split", choices=SPLITS, help="Only the pages of this split")
    parser.add_argument("--model", help="Only the pages of this model, e.g. Na31-2-B1")
    parser.add_argument("--content", help="Only the pages of this content, e.g. candidate-votes")
    parser.add_argument("--estimated", action="store_true", help="Only the pages with a right border estimated")
    parser.add_argument("--doubtful", action="store_true", help="Only the pages the checks of field_labels doubt")
    parser.add_argument("--hand", action="store_true", help="Only the pages drawn or corrected by hand")
    parser.add_argument("--predicted", action="store_true", help="Only the pages with --predictions")
    parser.add_argument(
        "--disagree", action="store_true", help="Only the pages where the --predictions disagree, the most first"
    )
    parser.add_argument("--take", type=int, help="This many of the pages at random, the same ones each time")
    parser.add_argument("--port", type=int, default=5151)
    parser.add_argument("--browser", action="store_true", help="Also open the app in a browser")
    args = parser.parse_args()
    if selects(args) and not args.view:
        parser.error(
            "--split, --model, --content, --estimated, --doubtful, --hand, --predicted, --disagree and --take select"
            " the pages of a --view"
        )
    return args


def main():
    args = get_args()
    # The dataset is kept between runs, with the tags given in the app.
    if args.reload or not fo.dataset_exists(args.name):
        dataset = load(args.name, args.labels, args.pages)
    else:
        dataset = fo.load_dataset(args.name)
    if args.predictions:
        add_predictions(dataset, args.predictions, args.labels)
    pages = saved_view(dataset, args) if args.view else dataset
    if args.view:
        # The share of pages tagged wrong is the error rate of the view.
        tags = ", ".join(f"{tag} {count}" for tag, count in sorted(pages.count_sample_tags().items()))
        print(f"{args.view}: {len(pages)} pages; tagged: {tags or 'none'}")
    if args.export_tags:
        export_tags(pages, args.export_tags, args.hand_labels)
        return
    session = fo.launch_app(pages, port=args.port, remote=not args.browser)
    session.wait()


if __name__ == "__main__":
    main()
