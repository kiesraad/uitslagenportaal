"""Write the field detector's predictions for tagged pages as hand entries of `area-labels.json`.

Tag the pages whose predictions are better than their labels in FiftyOne (`browse_field_labels.py --predictions`),
write the tags with `browse_field_labels.py --export-tags FILE`, then run this on FILE. The predictions replace the
page's areas; labels they do not match are dropped. A list page's predicted total goes to `total-labels.json`, which
`field_labels` falls back on where it finds no total itself. With `--totals-only` that is all that is written, for the
pages whose labels are right but for a missing total."""

import argparse
import csv
import json
import re
from collections import defaultdict
from itertools import pairwise
from pathlib import Path

import numpy as np

from pv_ocr.utils.pv_toc import LIST_CONTENTS, PageContent
from pv_ocr.utils.vote_tables import Box
from scripts.extract_crops import CANDIDATES_PER_TABLE, candidate_table
from scripts.field_labels import TOTAL_SUFFIX, box_iou, page_key
from scripts.label_corrections import candidate_number

MIN_PAIR_IOU = 0.4
"""How much a predicted box must overlap a labelled box of its class to take its field name."""
MIN_COLUMN_GAP_ROWS = 2
"""How many row heights apart the left edges of two boxes must lie for them to be in different tables."""
MAX_WIDTH_DEVIATION_SHARE = 0.2
"""How much the widths in a column may differ, as a share of the median box height; loose: copied pages are checked
by eye."""
MIN_STEP_PITCHES = 0.5
"""How many pitches the step between consecutive boxes of a column must be, or one of them is not a row."""
MAX_STEP_PITCHES = 1.5
"""How many pitches the step between consecutive boxes of a column may be before a row is taken as missing."""
MAX_ALIGNMENT_PITCHES = 0.5
"""How far the first row of a table may lie from the row beside it in the numbered table next to it, in pitches."""
ENTRY_NOTE = "copied from the field detector's predictions"
"""The `note` of the entries written."""


class Unnameable(Exception):
    """The predictions of a page cannot be given field names or are not consistent enough to copy."""


def get_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tags", type=Path, help="The JSON-file `browse_field_labels.py --export-tags` wrote")
    parser.add_argument(
        "--tag", help="Copy the pages with this tag; copy-predictions, or copy-total with --totals-only"
    )
    parser.add_argument("--totals-only", action="store_true", help="Write only the predicted totals of the pages")
    parser.add_argument("--predictions", type=Path, default=Path("ml/data/field-errors.json"))
    parser.add_argument("--labels", type=Path, default=Path("ml/data/field-labels"), help="field_labels output")
    parser.add_argument("--crops", type=Path, default=Path("ml/data/crops"), help="extract_crops output")
    parser.add_argument("--hand-labels", type=Path, default=Path("ml/data/area-labels.json"))
    parser.add_argument("--total-labels", type=Path, default=Path("ml/data/total-labels.json"))
    parser.add_argument("--dry-run", action="store_true", help="Print the entries instead of writing them")
    return parser.parse_args()


def pair_boxes(
    predicted: list[Box], classes: list[str], labelled: list[Box], label_classes: list[str]
) -> dict[int, int]:
    """The label index of each predicted box that pairs with a label of its class, the highest IoU first."""
    overlaps = sorted(
        (
            (iou, i, j)
            for i, (box, kind) in enumerate(zip(predicted, classes))
            for j, (other, other_kind) in enumerate(zip(labelled, label_classes))
            if kind == other_kind and (iou := box_iou(box, other)) >= MIN_PAIR_IOU
        ),
        reverse=True,
    )
    pairs, taken = {}, set()
    for _, i, j in overlaps:
        if i not in pairs and j not in taken:
            pairs[i] = j
            taken.add(j)
    return pairs


def split_columns(boxes: list[Box]) -> list[list[int]]:
    """The indices of the boxes by table, left to right, each from top to bottom."""
    height = float(np.median([h for _, _, _, h in boxes]))
    order = sorted(range(len(boxes)), key=lambda i: boxes[i][0])
    columns = [[order[0]]]
    for previous, index in pairwise(order):
        if boxes[index][0] - boxes[previous][0] > MIN_COLUMN_GAP_ROWS * height:
            columns.append([])
        columns[-1].append(index)
    return [sorted(column, key=lambda i: boxes[i][1]) for column in columns]


def column_steps(boxes: list[Box], column: list[int]) -> list[int]:
    return [boxes[b][1] - boxes[a][1] for a, b in pairwise(column)]


def check_column(boxes: list[Box], column: list[int], pitch: float):
    """Raise `Unnameable` when the widths in the column differ, a row looks missing or a box is not a row, as each of
    them would shift the numbers below it."""
    widths = [boxes[i][2] for i in column]
    height = float(np.median([boxes[i][3] for i in column]))
    if max(widths) - min(widths) > MAX_WIDTH_DEVIATION_SHARE * height:
        raise Unnameable(f"widths {min(widths):.0f} to {max(widths):.0f} in the column at x={boxes[column[0]][0]:.0f}")
    if any(step > MAX_STEP_PITCHES * pitch for step in column_steps(boxes, column)):
        raise Unnameable(f"a row missing in the column at x={boxes[column[0]][0]:.0f}")
    if any(step < MIN_STEP_PITCHES * pitch for step in column_steps(boxes, column)):
        raise Unnameable(f"a box between the rows of the column at x={boxes[column[0]][0]:.0f}")


def number_from(column: list[int], anchors: dict[int, int]) -> dict[int, int]:
    """The candidate number of each box in the column, counted on from the numbered box nearest to it; `check_column`
    makes sure the column misses no row, and its rows differ too much in height to count by pitch."""
    position = {i: rank for rank, i in enumerate(column)}
    numbers = {}
    for i in column:
        anchor = min(anchors, key=lambda other: abs(position[other] - position[i]))
        numbers[i] = anchors[anchor] + position[i] - position[anchor]
    return numbers


def number_candidates(boxes: list[Box], named: dict[int, int]) -> dict[int, int]:
    """The candidate number of each predicted box of a list page, `named` being those of the boxes that took a label's
    field. A table without a named box follows or precedes the nearest numbered table, level with its rows."""
    columns = split_columns(boxes)
    steps = [step for column in columns for step in column_steps(boxes, column)]
    page_pitch = float(np.median(steps)) if steps else float(np.median([h for _, _, _, h in boxes]))
    numbers = {}
    pitches = {}
    for index, column in enumerate(columns):
        steps = column_steps(boxes, column)
        pitches[index] = float(np.median(steps)) if steps else page_pitch
        check_column(boxes, column, pitches[index])
        anchors = {i: named[i] for i in column if i in named}
        if anchors:
            numbers |= number_from(column, anchors)
    # The tables without a named box, each from the nearest numbered table, until none is left.
    pending = [index for index, column in enumerate(columns) if column[0] not in numbers]
    while pending:
        numbered = [index for index, column in enumerate(columns) if column[0] in numbers]
        if not numbered:
            raise Unnameable("no table on the page has a named box")
        index, nearest = min(
            ((index, other) for index in pending for other in numbered), key=lambda pair: abs(pair[0] - pair[1])
        )
        column, beside = columns[index], columns[nearest]
        level = min(beside, key=lambda i: abs(boxes[i][1] - boxes[column[0]][1]))
        if abs(boxes[level][1] - boxes[column[0]][1]) > MAX_ALIGNMENT_PITCHES * pitches[index]:
            raise Unnameable(f"the column at x={boxes[column[0]][0]:.0f} is not level with the table beside it")
        offset = (index - nearest) * CANDIDATES_PER_TABLE
        numbers |= number_from(column, {column[0]: numbers[level] + offset})
        pending.remove(index)
    return numbers


def split_total(label: dict, prediction: dict) -> tuple[dict, dict, Box | None]:
    """The label and the prediction without a list's total box, and the box predicted for it. An entry leaves out the
    label's `L<list>-total`, which `field_labels` finds on its own; the predicted box is for where it finds none. A
    count box on a candidate's box is no total and stays; raise `Unnameable` for several."""
    totals = [i for i, field in enumerate(label["fields"]) if field.endswith(TOTAL_SUFFIX)]
    kept = [i for i in range(len(label["fields"])) if i not in totals]
    others = [tuple(label["boxes"][i]) for i in kept]
    predicted = [
        i
        for i, (box, kind) in enumerate(zip(prediction["boxes"], prediction["classes"]))
        if kind == "count" and not any(box_iou(tuple(box), other) >= MIN_PAIR_IOU for other in others)
    ]
    if len(predicted) > 1:
        raise Unnameable("several total boxes predicted")
    total = tuple(prediction["boxes"][predicted[0]]) if predicted else None
    kept_predicted = [i for i in range(len(prediction["boxes"])) if i not in predicted]
    return (
        label | {key: [label[key][i] for i in kept] for key in ("boxes", "classes", "fields")},
        prediction | {key: [prediction[key][i] for i in kept_predicted] for key in ("boxes", "classes")},
        total,
    )


def total_in_page_pixels(box: Box, scale: float) -> Box:
    return tuple(round(value / scale) for value in box)


def entry_for_page(
    tagged: dict, prediction: dict, label: dict, crop_fields: list[str], existing: dict | None
) -> tuple[dict, int, Box | None]:
    """The hand entry of the page from its predictions, how many labels were dropped and the predicted total in page
    pixels; raise `Unnameable` when the predictions cannot be copied. `existing` is the page's current hand entry,
    whose rotation and note carry over."""
    if not label["fields"]:
        raise Unnameable("the page has no labels")
    is_list = PageContent(label["content"]) in LIST_CONTENTS
    total = None
    if is_list:
        label, prediction, total = split_total(label, prediction)
    boxes = [tuple(box) for box in prediction["boxes"]]
    pairs = pair_boxes(boxes, prediction["classes"], [tuple(box) for box in label["boxes"]], label["classes"])
    names = {i: label["fields"][j] for i, j in pairs.items()}
    past_list = 0
    if is_list:
        if "count" in prediction["classes"]:
            raise Unnameable("a count box on a list page")
        prefix = label["fields"][0].rsplit("-", 1)[0]
        numbers = number_candidates(boxes, {i: candidate_number(field) for i, field in names.items()})
        names |= {i: f"{prefix}-{number}" for i, number in numbers.items() if i not in names}
        if any(number < 1 for number in numbers.values()):
            raise Unnameable("a candidate number below 1")
        for column in split_columns(boxes):
            if len({candidate_table(names[i]) for i in column}) > 1:
                raise Unnameable("a column that spans two tables")
        known = list(existing["areas"]) if existing else crop_fields
        if not known:
            raise Unnameable("no candidates known for the page")
        last = max(candidate_number(field) for field in known)
        holes = [field for field in label["fields"] if field not in names.values() and candidate_number(field) <= last]
        if holes:
            raise Unnameable(f"labels dropped within the list: {', '.join(holes)}")
        baseline = int(existing["past_list"]) if existing else int(tagged.get("past_list", 0))
        past_list = max(0, baseline - sum(candidate_number(field) > last for field in names.values()))
    elif len(names) < len(boxes):
        raise Unnameable("predictions without a label on a count page")
    if len(set(names.values())) < len(names):
        raise Unnameable("two boxes with the same field")
    order = {field: index for index, field in enumerate(label["fields"])}
    key = (lambda f: (int(f[1:].split("-")[0]), candidate_number(f))) if is_list else (lambda f: order[f])
    scale = label["scale"]
    areas = {}
    for i, field in sorted(names.items(), key=lambda item: key(item[1])):
        areas[field] = [round(value / scale) for value in boxes[i]]
    before = existing.get("note") if existing else None
    # A page copied before keeps its note as it is.
    note = (
        before
        if before and before.startswith(ENTRY_NOTE)
        else f"{ENTRY_NOTE}; before: {before}"
        if before
        else ENTRY_NOTE
    )
    entry = {
        "pdf": tagged["pdf"],
        "page": tagged["page"],
        "model": tagged["model"],
        "content": tagged["content"],
        "rotation": existing.get("rotation", 0.0) if existing else tagged["rotation"],
        "past_list": past_list,
        "note": note,
        "areas": areas,
    }
    return entry, len(label["boxes"]) - len(pairs), total and total_in_page_pixels(total, scale)


def format_entries(entries: list[dict]) -> str:
    """The entries as JSON with each box of four numbers on one line, as `area-labels.json` is kept."""
    text = json.dumps(entries, indent=1, ensure_ascii=False)
    return re.sub(r"\[\s+(-?\d+),\s+(-?\d+),\s+(-?\d+),\s+(-?\d+)\s+\]", r"[\1, \2, \3, \4]", text) + "\n"


def format_totals(totals: list[dict]) -> str:
    """The totals as JSON with each box of four numbers on one line, as `area-labels.json` is kept."""
    return format_entries(sorted(totals, key=lambda total: page_key(total)))


def main():
    args = get_args()
    tag = args.tag or ("copy-total" if args.totals_only else "copy-predictions")
    tagged = [page for page in json.loads(args.tags.read_text()) if tag in page["tags"]]
    predictions = {prediction["image"]: prediction for prediction in json.loads(args.predictions.read_text())}
    labels = {label["image"]: label for label in json.loads((args.labels / "labels.json").read_text())}
    with (args.crops / "crops.csv").open() as file:
        crop_fields = defaultdict(list)
        for row in csv.DictReader(file):
            crop_fields[page_key(row)].append(row["field"])
    entries = json.loads(args.hand_labels.read_text())
    totals = {
        page_key(total): total
        for total in (json.loads(args.total_labels.read_text()) if args.total_labels.exists() else [])
    }

    written, skipped = [], []
    for number, page in enumerate(tagged, 1):
        name = f"{page['pdf']} p{page['page']}"
        image = (Path(page["pdf"]).with_suffix("") / f"p{page['page']}.jpg").as_posix()
        if image not in predictions or image not in labels:
            skipped.append((name, "no predictions or no labels for the page"))
            continue
        found = [i for i, other in enumerate(entries) if page_key(other) == page_key(page)]
        try:
            if args.totals_only:
                if any(field.endswith(TOTAL_SUFFIX) for field in labels[image]["fields"]):
                    raise Unnameable("the page has a total label")
                _, _, total = split_total(labels[image], predictions[image])
                total = total and total_in_page_pixels(total, labels[image]["scale"])
            else:
                entry, dropped, total = entry_for_page(
                    page,
                    predictions[image],
                    labels[image],
                    crop_fields[page_key(page)],
                    entries[found[0]] if found else None,
                )
        except Unnameable as reason:
            skipped.append((name, str(reason)))
            continue
        if total:
            totals[page_key(page)] = {"pdf": page["pdf"], "page": page["page"], "total": list(total)}
        elif args.totals_only:
            skipped.append((name, "no total predicted"))
            continue
        else:
            # The page's areas are now the predictions, which have no total.
            totals.pop(page_key(page), None)
        if not args.totals_only:
            if found:
                entries[found[0]] = entry
            else:
                entries.append(entry)
            written.append(entry)
            print(
                f"{name}: {len(entry['areas'])} areas, {dropped} dropped, past_list {entry['past_list']}, total {total}"
            )
        else:
            written.append(totals[page_key(page)])
        if number % 50 == 0:
            print(f"{number} of {len(tagged)} pages")

    if args.dry_run:
        print(format_entries(written))
    else:
        if not args.totals_only:
            args.hand_labels.write_text(format_entries(entries))
        args.total_labels.write_text(format_totals(list(totals.values())))
    print(f"{len(written)} pages written{' (dry run)' if args.dry_run else ''}, {len(skipped)} skipped")
    for name, reason in skipped:
        print(f"skipped {name}: {reason}")


if __name__ == "__main__":
    main()
