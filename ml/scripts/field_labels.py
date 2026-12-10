import argparse
import csv
import json
import logging
from collections import defaultdict
from functools import partial
from itertools import pairwise
from pathlib import Path, PurePosixPath

import cv2
import numpy as np
from dvc import api

from mainsite.utils.utils import parallel_map
from pv_ocr.utils.ocr import open_pdf, pdf_file, render_page
from pv_ocr.utils.orientation import turn, upright
from pv_ocr.utils.pv_toc import LIST_CONTENTS, PageContent
from pv_ocr.utils.vote_tables import Box, rotate
from scripts.extract_crops import CANDIDATES_PER_TABLE, PRINTED_ORIGINALS_MODELS, candidate_table
from scripts.label_checks import page_failures
from scripts.split import SPLITS

logger = logging.getLogger(__name__)

JPEG_QUALITY = 95
"""Training adds JPEG artefacts anyway; PNG would take several times the space."""


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("dir")
    parser.add_argument("orientations", help="The JSON-file the orientations stage wrote")
    parser.add_argument("crops", help="The output of extract_crops")
    parser.add_argument("split", help="The output of split, for the split of each gemeente")
    parser.add_argument("output")
    parser.add_argument("--hand-labels", help="The JSON-file of pages whose areas were drawn by hand")
    parser.add_argument("--checks", help="The JSON-file of `check_areas`, whose pages are marked")
    return parser.parse_args()


def page_key(row: dict) -> tuple[str, int]:
    return row["pdf"], int(row["page"])


def field_class(field: str) -> str:
    return "list" if field.startswith("L") else "count"


def gemeente_splits(split: Path) -> dict[str, str]:
    """The split of each gemeente directory the CRNN was trained and evaluated with."""
    splits = {}
    for name in SPLITS:
        with (split / f"{name}.csv").open() as file:
            splits |= {str(PurePosixPath(row["pdf"]).parent): name for row in csv.DictReader(file)}
    return splits


def complete_pages(pages: list[dict]) -> set[tuple[str, int]]:
    """The pages with an area for every field the 510b has on them: none left out as short or not found. A misplaced
    area with the count still right stays; such pages are corrected by hand."""
    return {page_key(page) for page in pages if not page["left_out"] and page["missed"] == "0"}


MIN_UNLABELLED_GAP_SHARE = 0.5
"""How high a gap between two count areas must be, as a share of their median height, to hold rows without a label."""


def ignored_areas(page: dict, areas: list[tuple[str, Box]], width: int, height: int) -> list[Box]:
    """Where the page has rows without an area, which training must not take for background."""
    if PageContent(page["content"]) in LIST_CONTENTS:
        return rows_past_list(page, areas, width, height)
    return gaps_between_counts(areas)


def row_pitch(areas: list[tuple[str, Box]]) -> float:
    """The step from one candidate's row to the next on a list page, which its tables share; the areas of a short
    table are often off the printed rows' height."""
    tables = defaultdict(list)
    for field, (_, y, _, h) in areas:
        tables[candidate_table(field)].append((int(field.split("-")[1]), y, h))
    steps = [
        (next_y - y) / (next_candidate - candidate)
        for rows in tables.values()
        for (candidate, y, _), (next_candidate, next_y, _) in pairwise(sorted(rows))
    ]
    return float(np.median(steps)) if steps else float(np.median([h for _, (_, _, _, h) in areas]))


def rows_past_list(page: dict, areas: list[tuple[str, Box]], width: int, height: int) -> list[Box]:
    """The rows past the list's last candidate: below the last table down to where its rows end, and right of it when
    a whole table past the list is left. The subtotal and total boxes below the tables stay background."""
    if page["past_list"] == "0":
        return []
    last = max(candidate_table(field) for field, _ in areas)
    table = [box for field, box in areas if candidate_table(field) == last]
    left = min(x for x, _, _, _ in table)
    right = max(x + w for x, _, w, _ in table)
    top = min(y for _, y, _, _ in table)
    bottom = max(y + h for _, y, _, h in table)
    row = row_pitch(areas)
    rows_below = min(int(page["past_list"]), CANDIDATES_PER_TABLE - len(table))
    ignored = [(left, bottom, right - left, min(round(rows_below * row), height - bottom))] if rows_below else []
    if int(page["past_list"]) > rows_below:
        ignored.append((right, top, width - right, min(round(CANDIDATES_PER_TABLE * row), height - top)))
    return ignored


def without_overlaps(areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """Count areas cut where they overlap the next, both at the middle of the overlap. `CountFieldDetector` gives each
    area the height of the median gap between rows, which reaches into the next row where rows lie closer together,
    as A and B or E, F and G often do."""
    ordered = sorted(areas, key=lambda area: area[1][1])
    cut = [list(box) for _, box in ordered]
    for upper, lower in pairwise(cut):
        if (overlap := upper[1] + upper[3] - lower[1]) > 0:
            middle = lower[1] + overlap // 2
            upper[3] = middle - upper[1]
            lower[3] -= middle - lower[1]
            lower[1] = middle
    return [(field, tuple(box)) for (field, _), box in zip(ordered, cut)]


def after_originals(areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """Count areas started where most on the page start: past the printed original count, which `CountFieldDetector`
    misses for some rows, taking it in. The areas share one column of digit boxes; of two, the one starting further
    right, as a missed original only ever moves the start left."""
    lefts = [x for _, (x, _, _, _) in areas]
    left = max(lefts) if len(lefts) < 3 else round(float(np.median(lefts)))
    return [(field, (left, y, x + w - left, h)) for field, (x, y, w, h) in areas]


MAX_LAST_ROW_SHARE = 1.15
"""How much higher than the others in its table the last row of a full table may be before it is cut back."""
MIN_FIRST_ROW_SHARE = 0.93
"""How much lower than the others in its table the first row under the header may be before the rows are moved down."""


def list_areas(areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The areas of a list page made consistent within each table. Where the first row under the header is much lower
    than the others, the rows below it are moved down by the difference and the first row is extended to meet them:
    under a thick header line the detectors end the first row short and every row after it sits that much too high.
    The last row of a full table is cut back to the median height where it is much higher: without a row line below
    it, the detectors run it down to the subtotal."""
    tables = defaultdict(list)
    for field, box in areas:
        tables[candidate_table(field)].append((int(field.split("-")[1]), box))
    heights, shifts = {}, {}
    for table, rows in tables.items():
        rows.sort()
        heights[table] = float(np.median([h for _, (_, _, _, h) in rows]))
        first, (_, _, _, first_height) = rows[0]
        rest = float(np.median([h for _, (_, _, _, h) in rows[1:]])) if len(rows) >= 4 else 0.0
        starts_table = first % CANDIDATES_PER_TABLE == 1
        shifts[table] = round(rest - first_height) if starts_table and first_height < MIN_FIRST_ROW_SHARE * rest else 0
    consistent = []
    for field, (x, y, w, h) in areas:
        table = candidate_table(field)
        candidate = int(field.split("-")[1])
        if shifts[table]:
            first = candidate == tables[table][0][0]
            y, h = (y, h + shifts[table]) if first else (y + shifts[table], h)
        if candidate % CANDIDATES_PER_TABLE == 0 and h > MAX_LAST_ROW_SHARE * heights[table]:
            h = round(heights[table])
        consistent.append((field, (x, y, w, h)))
    return consistent


def count_areas(page: dict, areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The areas of a count page made consistent within the page."""
    areas = without_overlaps(areas)
    return after_originals(areas) if page["model"] in PRINTED_ORIGINALS_MODELS else areas


def gaps_between_counts(areas: list[tuple[str, Box]]) -> list[Box]:
    """The gaps of more than MIN_UNLABELLED_GAP_SHARE of a row between consecutive count areas: rows printed for a
    count without one in the 510b, such as E.16 to E.25 where a template prints 25 lists, or C. The column of areas
    is the width of the gap; the gap before E also holds the "+ tel op" line, which is no loss."""
    boxes = sorted((box for _, box in areas), key=lambda box: box[1])
    if len(boxes) < 2:
        return []
    row = float(np.median([h for _, _, _, h in boxes]))
    left = min(x for x, _, _, _ in boxes)
    right = max(x + w for x, _, w, _ in boxes)
    return [
        (left, a[1] + a[3], right - left, b[1] - a[1] - a[3])
        for a, b in pairwise(boxes)
        if b[1] - a[1] - a[3] > MIN_UNLABELLED_GAP_SHARE * row
    ]


def label_pages(
    pdf: str, pages: list[dict], rotations: dict[str, int] | None, *, root: Path, output: Path, long_side: int
) -> list[dict]:
    """Write each page of the PDF as the detector was given it, deskewed and scaled to `long_side`; return the label of
    each, its areas scaled with it."""
    labels = []
    with open_pdf(pdf_file(root / pdf)) as document:
        for page in pages:
            image = render_page(document[page["page"] - 1])
            if image is None:
                continue
            gray = np.asarray(image)
            stored = (rotations or {}).get(str(page["page"]))
            gray = upright(gray) if stored is None else turn(gray, stored)
            if page["rotation"]:
                gray = rotate(gray, page["rotation"])
            height, width = gray.shape
            scale = long_side / max(height, width)
            gray = cv2.resize(gray, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
            path = Path(pdf).with_suffix("") / f"p{page['page']}.jpg"
            (output / path).parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(output / path), gray, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
            ignored = ignored_areas(page, page["areas"], width, height)
            labels.append(
                {
                    "image": path.as_posix(),
                    **{key: page[key] for key in ("pdf", "page", "model", "content", "split", "source", "checked")},
                    "scale": scale,
                    "boxes": [[round(v * scale, 1) for v in box] for _, box in page["areas"]],
                    "classes": [field_class(field) for field, _ in page["areas"]],
                    "fields": [field for field, _ in page["areas"]],
                    "ignored": [[round(v * scale, 1) for v in box] for box in ignored],
                    # What the checks find off on a page the detectors placed, which training leaves out.
                    "doubtful": []
                    if page["source"] == "hand"
                    else page_failures(
                        [field for field, _ in page["areas"]],
                        [list(box) for _, box in page["areas"]],
                        width,
                        PageContent(page["content"]) in LIST_CONTENTS,
                    ),
                }
            )
    return labels


def main():
    """Write the vote pages whose areas can be trained on to `output`, with `labels.json` listing each page and its
    areas: pages with an area for every field, and the pages drawn or corrected by hand.

    The areas come from the rule-based detectors until a page is corrected by hand; to be frozen once
    `extract_crops` places the areas with the field detector, as its labels would then come from itself."""
    params = api.params_show()
    args = get_args()
    root, crops, output = Path(args.dir), Path(args.crops), Path(args.output)
    with (crops / "pages.csv").open() as file:
        pages = list(csv.DictReader(file))
    with (crops / "crops.csv").open() as file:
        rows = list(csv.DictReader(file))

    kept = complete_pages(pages)
    logger.info("%d of %d vote pages with an area for every field", len(kept), len(pages))

    areas = defaultdict(list)
    for row in rows:
        if page_key(row) in kept:
            areas[page_key(row)].append((row["field"], tuple(int(row[key]) for key in ("x", "y", "width", "height"))))
    splits = gemeente_splits(Path(args.split))
    checks = json.loads(Path(args.checks).read_text()) if args.checks else []
    checked = {page_key(check) for check in checks}
    by_pdf = defaultdict(list)
    for page in pages:
        if (key := page_key(page)) in kept:
            by_pdf[page["pdf"]].append(
                page
                | {
                    "page": key[1],
                    "rotation": float(page["rotation"]),
                    "areas": list_areas(areas[key])
                    if PageContent(page["content"]) in LIST_CONTENTS
                    else count_areas(page, areas[key]),
                    "split": splits.get(str(PurePosixPath(page["pdf"]).parent), "train"),
                    "source": "detectors",
                    "checked": key in checked,
                }
            )

    # A page drawn by hand replaces what the detectors placed on it. It names every field on it and gives its model and
    # content, as `check_areas` pages don't. It is drawn on the upright page turned by `rotation`, 0 when left out;
    # `past_list` rows past the list, if any, are left undrawn, as on the detectors' pages.
    hand = json.loads(Path(args.hand_labels).read_text()) if args.hand_labels else []
    for drawn in hand:
        key = page_key(drawn)
        by_pdf[drawn["pdf"]] = [page for page in by_pdf[drawn["pdf"]] if page_key(page) != key]
        by_pdf[drawn["pdf"]].append(
            {
                "pdf": drawn["pdf"],
                "page": key[1],
                "model": drawn["model"],
                "content": drawn["content"],
                "past_list": str(drawn.get("past_list", 0)),
                "rotation": float(drawn.get("rotation", 0.0)),
                "areas": [(field, tuple(box)) for field, box in drawn["areas"].items()],
                "split": splits.get(str(PurePosixPath(drawn["pdf"]).parent), "train"),
                "source": "hand",
                "checked": key in checked,
            }
        )

    output.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(by_pdf)
    orientations = json.loads(Path(args.orientations).read_text())
    with parallel_map(params["jobs"]) as run:
        found = run(
            partial(label_pages, root=root, output=output, long_side=params["field_labels"]["long-side"]),
            pdfs,
            [by_pdf[pdf] for pdf in pdfs],
            [orientations.get(pdf) for pdf in pdfs],
        )
        labels = [label for pdf_labels in found for label in pdf_labels]
    (output / "labels.json").write_text(json.dumps(labels, indent=1))
    for split in SPLITS:
        logger.info("%s: %d pages", split, sum(label["split"] == split for label in labels))


if __name__ == "__main__":
    main()
