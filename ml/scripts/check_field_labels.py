import argparse
import csv
import json
import logging
from pathlib import Path, PurePosixPath

import cv2
import numpy as np

from pv_ocr.utils.pv_toc import LIST_CONTENTS, PageContent

logger = logging.getLogger(__name__)

SHEET_LAYOUTS = {"count": (8, 3, 240, 520), "list": (4, 2, 480, 680)}
"""Per kind of page, the columns and rows of tiles on a contact sheet, and the width and height of a tile."""


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", nargs="?", default="data/field-label-checks", help="Write the sheets here")
    parser.add_argument("--labels", default="data/field-labels", help="The output of field_labels")
    return parser.parse_args()


def page_kind(label: dict) -> str:
    return "list" if PageContent(label["content"]) in LIST_CONTENTS else "count"


def tile(label: dict, root: Path, width: int, height: int) -> np.ndarray:
    """The areas of a page drawn on it, with some of the page around them, fitted into a tile, its gemeente,
    stembureau and page below."""
    gray = cv2.imread(str(root / label["image"]), cv2.IMREAD_GRAYSCALE)
    areas = label["boxes"]
    row = float(np.median([h for _, _, _, h in areas]))
    x0 = max(0, round(min(x for x, _, _, _ in areas) - 0.5 * max(w for _, _, w, _ in areas)))
    x1 = min(gray.shape[1], round(max(x + w for x, _, w, _ in areas) + 3 * row))
    y0 = max(0, round(min(y for _, y, _, _ in areas) - row))
    y1 = min(gray.shape[0], round(max(y + h for _, y, _, h in areas) + row))
    image = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    for x, y, w, h in areas:
        cv2.rectangle(image, (round(x), round(y)), (round(x + w), round(y + h)), (0, 0, 255), 1)
    crop = image[y0:y1, x0:x1]
    scale = min(width / crop.shape[1], (height - 20) / crop.shape[0])
    crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    canvas = np.full((height, width, 3), 255, np.uint8)
    canvas[: crop.shape[0], : crop.shape[1]] = crop
    name = PurePosixPath(label["pdf"]).stem.split("_")
    caption = f"{name[2][5:17]} {name[-1]} p{label['page']}"
    cv2.putText(canvas, caption, (4, height - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 0), 1)
    return cv2.copyMakeBorder(canvas, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=(0, 0, 0))


def write_sheets(labels: list[dict], kind: str, root: Path, output: Path) -> list[str]:
    """Write the contact sheets of the pages of a kind; the sheet and place of each page."""
    columns, rows, width, height = SHEET_LAYOUTS[kind]
    per_sheet = columns * rows
    places = []
    for start in range(0, len(labels), per_sheet):
        tiles = [tile(label, root, width, height) for label in labels[start : start + per_sheet]]
        places += [f"{kind}-sheet-{start // per_sheet + 1:03d}.png#{i + 1}" for i in range(len(tiles))]
        tiles += [np.full_like(tiles[0], 255)] * (per_sheet - len(tiles))
        sheet = np.vstack([np.hstack(tiles[i : i + columns]) for i in range(0, per_sheet, columns)])
        cv2.imwrite(str(output / places[-1].split("#")[0]), sheet)
    return places


def main():
    """Draw contact sheets of the pages `field_labels` marked doubtful, per kind of page, so they can be looked
    through quickly, and list them with why in `doubtful.csv`, by their sheet and place on it."""
    args = get_args()
    root, output = Path(args.labels), Path(args.output)
    labels = [label for label in json.loads((root / "labels.json").read_text()) if label["doubtful"]]
    output.mkdir(parents=True, exist_ok=True)
    with (output / "doubtful.csv").open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["pdf", "page", "model", "content", "sheet", "doubtful"])
        for kind in SHEET_LAYOUTS:
            pages = sorted(
                (label for label in labels if page_kind(label) == kind), key=lambda label: (label["pdf"], label["page"])
            )
            for label, place in zip(pages, write_sheets(pages, kind, root, output)):
                row = [label["pdf"], label["page"], label["model"], label["content"], place]
                writer.writerow(row + ["; ".join(label["doubtful"])])
            logger.info("%s pages: %d doubtful", kind, len(pages))


if __name__ == "__main__":
    main()
