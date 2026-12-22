"""The training data of the field detector: the vote pages, deskewed and scaled, with the count and list areas on each.

The areas come from the rule-based detectors, in the crops of `extract_crops --areas rules` (`data/crops-rules`), fitted
to the printed form by `label_corrections`, checked by `label_checks`, and replaced by `area-labels.json` where a page
was drawn or corrected by hand. Its output is a fixed set tracked with `dvc add`, not a pipeline stage, as
`extract_crops` places the areas with the detector trained on it; run it by hand to curate the set, and `dvc add` it
again."""

import argparse
import csv
import json
import logging
from collections import defaultdict
from collections.abc import Sequence
from functools import partial
from itertools import pairwise
from pathlib import Path, PurePosixPath
from typing import NamedTuple

import cv2
import numpy as np
from dvc import api

from mainsite.utils.utils import parallel_map
from pv_ocr.utils.field_areas import CANDIDATES_PER_TABLE
from pv_ocr.utils.ocr import open_pdf, pdf_file, render_page
from pv_ocr.utils.orientation import turn, upright
from pv_ocr.utils.pv_toc import LIST_CONTENTS, PageContent
from pv_ocr.utils.vote_tables import BLACK, Box, Detection, rotate, runs
from scripts.extract_crops import (
    CANDIDATE_DETECTORS,
    PRINTED_ORIGINALS_MODELS,
    TOTAL_SUFFIX,
    candidate_table,
)
from scripts.label_checks import page_failures
from scripts.label_corrections import (
    TableTemplates,
    candidate_number,
    corrected_areas,
    empty_table_boxes,
    labels_past_list,
    median_contrast,
    own_pitch,
    table_end,
    table_templates,
    tables_of,
    template_key,
)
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
    parser.add_argument("--total-labels", help="The JSON-file of list totals copied from the field detector")
    return parser.parse_args()


def page_key(row: dict) -> tuple[str, int]:
    return row["pdf"], int(row["page"])


def total_field(fields: list[str]) -> str:
    """The field of the total of a list page, named after the list of its first field."""
    return f"{fields[0].rsplit('-', 1)[0]}{TOTAL_SUFFIX}"


def field_class(field: str) -> str:
    """The class of a field; a list's total is a `count`, as a `list` box would be taken for the next candidate."""
    return "list" if field.startswith("L") and not field.endswith(TOTAL_SUFFIX) else "count"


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


def ignored_areas(
    page: dict,
    areas: list[tuple[str, Box]],
    width: int,
    height: int,
    added: Sequence[tuple[str, Box]] = (),
    pitch: float | None = None,
    empty_tables: Sequence[Box] = (),
) -> list[Box]:
    """Where a list page has rows without an area, which training must not take for background; a count page has
    none."""
    if PageContent(page["content"]) in LIST_CONTENTS:
        return rows_past_list(page, areas, width, height, added, pitch) + list(empty_tables)
    return []


def row_pitch(areas: list[tuple[str, Box]]) -> float:
    """The step from one candidate's row to the next on a list page, which its tables share; the areas of a short
    table are often off the printed rows' height."""
    return own_pitch(areas) or float(np.median([h for _, (_, _, _, h) in areas]))


def rows_past_list(
    page: dict,
    areas: list[tuple[str, Box]],
    width: int,
    height: int,
    added: Sequence[tuple[str, Box]] = (),
    pitch: float | None = None,
) -> list[Box]:
    """The rows past the list's last candidate that have no area: below the last table, and right of it when a whole
    table past the list is left. `areas` include the labelled rows past the list, `added`, which count off the page's
    `past_list` rows. `pitch` is the detector's step between rows, `row_pitch` of the areas without it.

    The last table is the rightmost. Where the detector stopped short of the other tables' height, it is ignored down
    to the printed height, as `past_list` does not count the rows it did not find: that of the longest table, or the
    25 rows of a full table when the page has no other. The subtotal boxes below the tables stay background;
    the total box is labelled by `list_total_box`."""
    # A page drawn by hand without areas is not a vote page.
    if not areas:
        return []
    past_list = int(page["past_list"]) - len(added)
    tables = {index: [box for _, box in rows] for index, rows in tables_of(areas).items()}
    last = max(tables, key=lambda index: min(x for x, _, _, _ in tables[index]))
    table = tables[last]
    longest = max(len(rows) for rows in tables.values())
    printed = min(CANDIDATES_PER_TABLE, longest) if len(tables) > 1 else CANDIDATES_PER_TABLE
    # A page without rows past the list has none the detectors stopped short of; its fills stop where printing does.
    stopped_short = (
        int(page["past_list"]) > 0
        and len(table) < printed
        and any(candidate_table(field) == last for field, _ in added)
    )
    if past_list <= 0 and not stopped_short:
        return []
    left = min(x for x, _, _, _ in table)
    right = max(x + w for x, _, w, _ in table)
    top = min(y for _, y, _, _ in table)
    bottom = max(y + h for _, y, _, h in table)
    row = pitch or row_pitch(areas)
    rows_below = printed - len(table) if stopped_short else min(past_list, CANDIDATES_PER_TABLE - len(table))
    ignored = [(left, bottom, right - left, min(round(rows_below * row), height - bottom))] if rows_below else []
    if past_list > rows_below:
        ignored.append((right, top, width - right, min(round(CANDIDATES_PER_TABLE * row), height - top)))
    return ignored


MATCH_TOLERANCE_SHARE = 0.3
"""How far a detector row's corner may lie from a labelled area's, as a share of the median labelled height."""
MIN_MATCHED_SHARE = 0.5
"""The share of the labelled areas a detection must match to be taken for the page's own."""
MAX_ROTATION_DIFFERENCE_DEGREES = 0.02
"""How far a detection's rotation may differ from the page's for their frames to count as the same."""
MAX_COLUMN_DEVIATION_SHARE = 0.03
"""How far a row's left side and width may deviate from its table's, as a share of the width."""
MAX_HEIGHT_DEVIATION_SHARE = 0.25
"""How far a row's height may deviate from the median labelled height, as a share of it."""
MAX_LAST_ROW_SHARE = 1.15
"""How much higher than the others in its table the last row of a full table may be before it is cut back."""
MAX_TOP_DEVIATION_SHARE = 0.25
"""How far a row's top may lie from one pitch below the previous row's, as a share of the pitch."""
MAX_BESIDE_WIDTH_DEVIATION_SHARE = 0.1
"""How far the width of a table beside another may deviate from the other's, as a share of it; templates differ a few
percent between their columns."""
MAX_TABLE_TOP_DEVIATION_SHARE = 0.5
"""How far a table's top may lie from that of the table beside it, as a share of the pitch."""
MIN_BORDER_SHARE = 0.5
"""How dark a row's side borders must be, as a share of the labelled rows' median, for it to hold printed boxes."""
BORDER_REACH_PIXELS = 3
"""How many pixels either side of a row's left or right side its border is looked for."""
BORDER_HEIGHT_SHARE = 0.8
"""The share of a row's height, around its middle, measured along its borders."""
MIN_REFERENCE_DARKNESS = 0.1
"""How dark the labelled rows' borders must be for a row's borders to be compared with them."""
MAX_INK_LEVEL = 128
"""Pixels below this grey level count as ink."""


class RowMatch(NamedTuple):
    """A labelled area and the detector row at its position: the index of the detector's table and of the row in it."""

    field: str
    box: Box
    table: int
    row: int


class RowReference(NamedTuple):
    """What the rows of a table are compared with, taken from its labelled rows."""

    left: float
    width: float
    height: float
    pitch: float
    borders: tuple[float, float]
    offset: tuple[int, int, int, int]
    """Labelled area minus detector row, added to the rows taken."""


def matching_rows(areas: list[tuple[str, Box]], tables: list[list[Box]]) -> list[RowMatch]:
    """The labelled areas that have a detector row at their position, with the row's table and index in it."""
    tolerance = MATCH_TOLERANCE_SHARE * float(np.median([h for _, (_, _, _, h) in areas]))
    matches = []
    for field, box in areas:
        candidates = [
            (abs(x - box[0]) + abs(y - box[1]), table, row)
            for table, rows in enumerate(tables)
            for row, (x, y, _, _) in enumerate(rows)
            if abs(x - box[0]) <= tolerance and abs(y - box[1]) <= tolerance
        ]
        if candidates:
            _, table, row = min(candidates)
            matches.append(RowMatch(field, box, table, row))
    return matches


def best_detection(
    areas: list[tuple[str, Box]], detections: list[Detection], rotation: float, source: str
) -> tuple[Detection, list[RowMatch]] | None:
    """The detection whose rows match the most labelled areas, none when none matches half of them. Areas the detectors
    placed are in the frame of the detection with the page's rotation, so only that is taken; areas drawn by hand may
    be drawn without the rotation, so for them the best of the others is the fallback."""

    def in_frame(detection: Detection) -> bool:
        return abs(detection.rotation - rotation) <= MAX_ROTATION_DIFFERENCE_DEGREES

    scored = [(detection, matching_rows(areas, detection.tables)) for detection in detections]
    scored = [
        (detection, matches)
        for detection, matches in scored
        if len(matches) >= MIN_MATCHED_SHARE * len(areas) and (source == "hand" or in_frame(detection))
    ]
    return max(scored, key=lambda pair: (in_frame(pair[0]), len(pair[1])), default=None)


def table_pitch(tables: list[list[Box]]) -> float | None:
    """The median step between the tops of consecutive rows in the tables; None without two rows in one."""
    steps = [b[1] - a[1] for rows in tables for a, b in pairwise(rows)]
    return float(np.median(steps)) if steps else None


def border_darkness(page: np.ndarray, box: Box) -> tuple[float, float]:
    """How much of the middle of the box's height is ink in the darkest pixel column near its left and right side."""
    x, y, w, h = box
    margin = round(h * (1 - BORDER_HEIGHT_SHARE) / 2)
    rows = page[max(y + margin, 0) : max(y + h - margin, 0)]
    shares = []
    for side in (x, x + w):
        strip = rows[:, max(side - BORDER_REACH_PIXELS, 0) : side + BORDER_REACH_PIXELS + 1]
        shares.append(float((strip < MAX_INK_LEVEL).mean(axis=0).max()) if strip.size else 0.0)
    return shares[0], shares[1]


def median_darkness(page: np.ndarray, rows: list[Box]) -> tuple[float, float]:
    """The median `border_darkness` of the left and of the right side of the rows."""
    darkness = [border_darkness(page, row) for row in rows]
    return float(np.median([d[0] for d in darkness])), float(np.median([d[1] for d in darkness]))


def in_column(box: Box, reference: RowReference) -> bool:
    return (
        abs(box[0] - reference.left) <= MAX_COLUMN_DEVIATION_SHARE * reference.width
        and abs(box[2] - reference.width) <= MAX_COLUMN_DEVIATION_SHARE * reference.width
    )


def has_height(height: float, number: int, reference: RowReference) -> bool:
    if abs(height - reference.height) <= MAX_HEIGHT_DEVIATION_SHARE * reference.height:
        return True
    # A 25th row has no row line under it, so the detector may run it down to the subtotal.
    return number % CANDIDATES_PER_TABLE == 0 and height > reference.height


def at_pitch(top: int, previous_top: int | None, reference: RowReference) -> bool:
    return (
        previous_top is None or abs(top - previous_top - reference.pitch) <= MAX_TOP_DEVIATION_SHARE * reference.pitch
    )


def has_borders(page: np.ndarray, box: Box, reference: RowReference) -> bool:
    # Faint boxes, which some scans lose, do not tell a row from a gap: a reference that light is not compared with.
    return all(
        wanted < MIN_REFERENCE_DARKNESS or darkness >= MIN_BORDER_SHARE * wanted
        for darkness, wanted in zip(border_darkness(page, box), reference.borders)
    )


def accepted_rows(
    page: np.ndarray, rows: list[Box], numbers: range, previous_top: int | None, reference: RowReference
) -> list[tuple[int, Box]]:
    """The rows, by candidate number and moved by the reference's offset, up to the first that is not like the labelled
    rows: not in their column, of another height, off the pitch from the row before it (unchecked without one), or
    without printed borders. A 25th row that is much higher is cut to the labelled height."""
    accepted = []
    for row, number in zip(rows, numbers):
        moved = tuple(int(value + shift) for value, shift in zip(row, reference.offset))
        if not (
            in_column(row, reference)
            and has_height(moved[3], number, reference)
            and at_pitch(row[1], previous_top, reference)
            and has_borders(page, row, reference)
        ):
            break
        if number % CANDIDATES_PER_TABLE == 0 and moved[3] > MAX_LAST_ROW_SHARE * reference.height:
            moved = (*moved[:3], round(reference.height))
        accepted.append((number, moved))
        previous_top = row[1]
    return accepted


def table_reference(
    page: np.ndarray, rows: list[Box], matches: list[RowMatch], height: float, pitch: float
) -> RowReference:
    """The reference of a table from the detector rows its labelled areas match."""
    matched = [rows[match.row] for match in matches]
    offset = tuple(round(float(np.median([match.box[i] - rows[match.row][i] for match in matches]))) for i in range(4))
    return RowReference(
        float(np.median([row[0] for row in matched])),
        float(np.median([row[2] for row in matched])),
        height,
        pitch,
        median_darkness(page, matched),
        offset,
    )


def extend_table(page: np.ndarray, rows: list[Box], last: RowMatch, reference: RowReference) -> list[tuple[int, Box]]:
    """The rows below the table's last labelled one that are like its labelled rows, up to its 25th."""
    # Below a 25th row is the subtotal, not the next table.
    if candidate_number(last.field) == table_end(candidate_number(last.field)):
        return []
    first = candidate_number(last.field) + 1
    return accepted_rows(page, rows[last.row + 1 :], range(first, table_end(first) + 1), rows[last.row][1], reference)


def table_beside(
    page: np.ndarray, rows: list[Box], left_rows: list[Box], first: int, reference: RowReference
) -> list[tuple[int, Box]]:
    """The rows of a whole table past the list, beside the full table on its left: it starts level with that table, and
    its rows are like that table's labelled rows, only its left side and width, within limits, are its own."""
    left, width = (float(np.median([row[i] for row in rows])) for i in (0, 2))
    if (
        abs(rows[0][1] - left_rows[0][1]) > MAX_TABLE_TOP_DEVIATION_SHARE * reference.pitch
        or abs(width - reference.width) > MAX_BESIDE_WIDTH_DEVIATION_SHARE * reference.width
    ):
        return []
    own = reference._replace(left=left, width=width)
    return accepted_rows(page, rows, range(first, table_end(first) + 1), None, own)


def nearest_table_on_left(tables: list[list[Box]], candidates: list[int], rows: list[Box]) -> int | None:
    """Of the candidate tables, the one nearest to the left of the rows."""
    left_of = [table for table in candidates if tables[table][0][0] + tables[table][0][2] / 2 < rows[0][0]]
    return max(left_of, key=lambda table: tables[table][0][0], default=None)


def table_box(rows: list[Box]) -> Box:
    """The box around the rows of a table."""
    left, top = min(x for x, _, _, _ in rows), min(y for _, y, _, _ in rows)
    return left, top, max(x + w for x, _, w, _ in rows) - left, max(y + h for _, y, _, h in rows) - top


def rows_past_list_labels(
    areas: list[tuple[str, Box]], page: np.ndarray, tables: list[list[Box]], matches: list[RowMatch]
) -> tuple[list[tuple[str, Box]], float | None, list[Box]]:
    """The areas of rows past the list's last candidate that the detector finds like the labelled rows, its pitch, and
    the boxes of the tables it places level with the labelled ones that have no labelled row.

    Each matched table is extended downwards, and a whole table past the list is taken beside a table that ends at its
    25th row. Rows the list has no candidate for get the numbers that follow; those of candidates left unlabelled are
    not taken."""
    pitch = table_pitch(tables)
    if pitch is None or not matches:
        return [], pitch, []
    list_name = areas[0][0].rsplit("-", 1)[0]
    height = float(np.median([h for _, (_, _, _, h) in areas]))
    highest = max(candidate_number(field) for field, _ in areas)
    taken = []
    references, ends = {}, {}  # by detector table; the last candidate it has, labelled or taken
    for table in sorted({match.table for match in matches}):
        table_matches = [match for match in matches if match.table == table]
        references[table] = table_reference(page, tables[table], table_matches, height, pitch)
        last = max(table_matches, key=lambda match: candidate_number(match.field))
        ends[table] = candidate_number(last.field)
        if ends[table] >= highest:
            extended = extend_table(page, tables[table], last, references[table])
            taken += extended
            ends[table] += len(extended)
    full = [table for table, end in ends.items() if end == table_end(end)]
    for table, rows in enumerate(tables):
        left = None if table in ends else nearest_table_on_left(tables, list(ends), rows)
        # Only the table next to it: a rejected one must not pass its numbers on to a table further right.
        if left is not None:
            if left in full and ends[left] >= highest:
                taken += table_beside(page, rows, tables[left], ends[left] + 1, references[left])
            break
    top = tables[min(match.table for match in matches)][0][1]
    placed = [
        table_box(rows)
        for index, rows in enumerate(tables)
        if index not in ends and abs(rows[0][1] - top) <= MAX_TABLE_TOP_DEVIATION_SHARE * pitch
    ]
    return [(f"{list_name}-{number}", box) for number, box in taken], pitch, placed


def past_list_areas(
    areas: list[tuple[str, Box]], gray: np.ndarray, rotation: float, source: str
) -> tuple[list[tuple[str, Box]], float | None, list[Box]]:
    """The labelled areas of rows past the list found by the rule-based detectors on the upright page, their pitch, and
    the tables they place past the list; none when no detection matches the page's labelled areas."""
    detections = [detector.detect(gray) for detector in CANDIDATE_DETECTORS]
    found = best_detection(areas, detections, rotation, source)
    return rows_past_list_labels(areas, found[0].page, found[0].tables, found[1]) if found else ([], None, [])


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
        tables[candidate_table(field)].append((candidate_number(field), box))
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
        candidate = candidate_number(field)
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


def clear_of_areas(ignored: list[Box], areas: list[tuple[str, Box]]) -> list[Box]:
    """The ignored boxes with their top and bottom moved off the areas they overlap, as ignoring would paint the label
    over: an area above the box's middle moves its top below it, one below the middle moves its bottom above it. A box
    left without height is dropped."""
    cleared = []
    for x, y, w, h in ignored:
        top, bottom, middle = y, y + h, y + h / 2
        for area_x, area_y, area_w, area_h in (box for _, box in areas):
            if not (area_x < x + w and x < area_x + area_w and area_y < bottom and top < area_y + area_h):
                continue
            if area_y + area_h / 2 < middle:
                top = area_y + area_h
            else:
                bottom = area_y
        if bottom > top:
            cleared.append((x, top, w, bottom - top))
    return cleared


GREY_BAND_LEVEL = 190
"""Pixels below this, where none is black, count for the total band: some templates print it grey."""
FAINT_BAND_CONTRAST = 35
"""How much darker than the page's paper pixels must be, where none is below the levels above, to count for the
band: a light grey one."""
MIN_BAND_TOP_SHARE = 0.6
"""How far down the page the band lies at least, as a share of its height; it lies at 0.85 to 0.92."""
MAX_RIGHT_OVERSHOOT_SHARE = 0.15
"""How far the total box's right border may lie right of the right table's on the same page, as a share of the rows'
width; it lies within 0.1 of it, a page's margin further off."""
MAX_REFERENCE_OVERSHOOT_SHARE = 0.4
"""As `MAX_RIGHT_OVERSHOOT_SHARE`, for the right table of the PDF's other pages: the scans shift between pages."""
MIN_FILLED_SHARE = 0.7
"""The share of a filled bar's outline that must be dark or grey, its white text included; the white box of a subtotal
has under 0.2."""
FILLED_CLOSING_PIXELS = 9
"""The width of the break in a filled bar that its white text may make and that is closed before it is measured."""
MIN_BAR_CELLS = 2
"""The shortest filled bar, in digit boxes of the rows; the label cell of an unlabelled row is narrower."""
LIGHT_BAR_CONTRAST = 12
"""How much darker than the page's paper the pixels of a light grey bar must be, in grey levels."""
MIN_BAND_ROW_SHARE = 0.4
"""The share of the page width that must be dark on a pixel row for it to be part of the band; its white text breaks
the runs."""
MIN_BAND_SPAN_SHARE = 0.5
"""The share of the page width the band spans; the two subtotal bars of a grey template together do not."""
MIN_BAND_COLUMN_SHARE = 0.35
"""The share of the band's height a pixel column must be dark for it to be part of the band, which the text keeps up."""
BAND_HEIGHT_RANGE = (0.6, 2.5)
"""The height of the band, in the median height of the rows."""
MAX_BREAK_PIXELS = 3
"""The widest break in a band or a line that does not end it."""
MAX_BORDER_REACH_CELLS = 9
"""How far right of the band, in digit boxes, the box's right border is looked for."""
MIN_BORDER_CONTRAST = 15
"""How much darker than the paper in the box a pixel must be to be part of a line, in grey levels."""
MAX_EDGE_BREAK_PIXELS = 6
"""The widest break in the top or bottom edge line of the box that does not end it."""
EDGE_REACH_PIXELS = 4
"""How many pixel rows either side of the band's top and bottom the box's edge lines are looked for."""
MAX_EDGE_DISAGREEMENT_CELLS = 0.2
"""How far, in digit boxes, the ends of the top and the bottom edge line may lie apart."""
MIN_GRID_LINES = 2
"""How many lines in a row make a grid, not a stroke of handwriting."""
LINE_MARGIN_SHARE = 0.2
"""The share of the box's height left out at the top and bottom where its vertical lines are looked for, as the edge
lines and handwriting lie there."""
DIGIT_BOXES_PER_VOTE = 4
"""The digit boxes in a list row's vote cell."""
MIN_TOTAL_LINE_SHARE = 0.6
"""The share of the box's middle that a pixel column must be dark for it to be a line, dotted ones included."""
MAX_LINE_SPACING_CELLS = 2.3
"""The widest gap, in digit boxes, between the lines of the box; handwriting and the page's margin lie further apart."""
TOTAL_WIDTH_RANGE = (3.5, 7.2)
"""The width of the total box, in digit boxes of the rows; 4 to 7 of the rows' size are printed."""
TOTAL_WIDTH_FILLED_RANGE = (2.5, 7.2)
"""As `TOTAL_WIDTH_RANGE` for the box after a filled bar, whose digit boxes may be smaller than the rows'."""
TOTAL_WIDTH_WITH_ORIGINAL_RANGE = (7.0, 8.5)
"""As `TOTAL_WIDTH_RANGE` where an original count is printed before the box, which it then includes."""
MIN_TOTAL_AGREEMENT_IOU = 0.5
"""How much the total found on a page must overlap the one copied from the field detector, or they disagree."""
MIN_AGREEING_TOTALS = 3
"""How many pages of a gemeente and model, itself included, must have a filled total of its width for it to stand: a
model's PDFs print the total in more than one way."""
MAX_TOTAL_WIDTH_DEVIATION_SHARE = 0.1
"""How far a total box's width may deviate from the median of its PDF, as a share of it; handwriting over the box can
cut it short, and the page's margin can lengthen it."""


def longest_run(flags: np.ndarray, max_gap: int = 0) -> tuple[int, int]:
    """(start, end) of the longest run of True values, breaks of up to `max_gap` included; (0, 0) without one."""
    merged: list[list[int]] = []
    for start, end in runs(flags):
        if merged and start - merged[-1][1] <= max_gap:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    return max(((start, end) for start, end in merged), key=lambda run: run[1] - run[0], default=(0, 0))


def total_band(gray: np.ndarray, top: int, row_height: float) -> tuple[int, int, int, int] | None:
    """The top, bottom, left and right of the dark band that precedes a list's total box, the only one below `top`;
    None when there is none or several."""
    paper = float(np.percentile(gray[::8, ::8], 90))
    for level in (BLACK, GREY_BAND_LEVEL, paper - FAINT_BAND_CONTRAST):
        dark = gray[top:] < level
        found = []
        for start, end in runs(dark.sum(axis=1) >= MIN_BAND_ROW_SHARE * gray.shape[1]):
            if not BAND_HEIGHT_RANGE[0] * row_height <= end - start <= BAND_HEIGHT_RANGE[1] * row_height:
                continue
            columns = dark[start:end].mean(axis=0) >= MIN_BAND_COLUMN_SHARE
            left, right = longest_run(columns, MAX_BREAK_PIXELS)
            if (
                right - left >= MIN_BAND_SPAN_SHARE * gray.shape[1]
                and top + start >= MIN_BAND_TOP_SHARE * gray.shape[0]
            ):
                found.append((top + start, top + end, left, right))
        if found:
            return found[0] if len(found) == 1 else None
    return None


def filled_total_band(
    gray: np.ndarray, top: int, row_height: float, cell_width: float
) -> tuple[int, int, int, int] | None:
    """The top, bottom, left and right of the only filled bar below `top` that can precede a list's total box: black
    or grey (under GREY_BAND_LEVEL, or LIGHT_BAR_CONTRAST darker than the paper) and at least MIN_BAR_CELLS digit boxes
    long. It is filled where MIN_FILLED_SHARE of its outline is dark, which the white box of a subtotal is not. None
    when there is none or several at the darkest level that has one."""
    paper = float(np.percentile(gray[::8, ::8], 90))
    shortest = MIN_BAR_CELLS * cell_width
    kernel = np.ones((FILLED_CLOSING_PIXELS, FILLED_CLOSING_PIXELS), np.uint8)
    for level in (BLACK, GREY_BAND_LEVEL, paper - LIGHT_BAR_CONTRAST):
        dark = gray[top:] < level
        closed = cv2.morphologyEx(dark.astype(np.uint8), cv2.MORPH_CLOSE, kernel)
        found = []
        for x, y, w, h, _ in cv2.connectedComponentsWithStats(closed, connectivity=8)[2][1:]:
            if not BAND_HEIGHT_RANGE[0] * row_height <= h <= BAND_HEIGHT_RANGE[1] * row_height:
                continue
            # The bar is where whole columns are filled; handwriting that touches it is not.
            left, right = longest_run(closed[y : y + h, x : x + w].mean(axis=0) >= MIN_FILLED_SHARE, MAX_BREAK_PIXELS)
            if (
                right - left >= shortest
                and top + y >= MIN_BAND_TOP_SHARE * gray.shape[0]
                and dark[y : y + h, x + left : x + right].mean() >= MIN_FILLED_SHARE
            ):
                found.append((top + y, top + y + h, x + left, x + right))
        if found:
            return found[0] if len(found) == 1 else None
    return None


def total_right_borders(
    gray: np.ndarray, top: int, bottom: int, left: int, cell_width: float, limit: int | None = None
) -> list[int]:
    """The candidates for the right side of the total box that begins at `left`, the likeliest first: the nearer of
    the end of its grid, the last of the vertical lines that follow one another at most `MAX_LINE_SPACING_CELLS` apart
    from two cells away (`MIN_GRID_LINES` make a grid), and the end of its top and bottom edge lines, if they agree to
    within `MAX_EDGE_DISAGREEMENT_CELLS`; then each of them alone, and last the one line of a chain, a stroke of
    handwriting when it is the only one. None lies right of `limit`, so that the printed text in the margin is not taken
    for a line of the box."""
    reach = min(gray.shape[1] - 2, left + round(MAX_BORDER_REACH_CELLS * cell_width), limit or gray.shape[1])
    paper = np.median(gray[top:bottom, left:reach])
    margin = round(LINE_MARGIN_SHARE * (bottom - top))
    ink = gray[top + margin : bottom - margin] < paper - MIN_BORDER_CONTRAST
    lines = (ink[:, 1:-1] | ink[:, :-2] | ink[:, 2:]).mean(axis=0) >= MIN_TOTAL_LINE_SHARE
    found = [x for x in range(left + round(2 * cell_width), reach) if lines[x - 1]]
    chain = found[:1]
    for x in found[1:]:
        if x - chain[-1] <= MAX_LINE_SPACING_CELLS * cell_width:
            chain.append(x)
        elif x - chain[-1] > MAX_BREAK_PIXELS:
            break
    grid_end = chain[-1] + 1 if chain else None
    ends = []
    for edge in (top, bottom - 1):
        # The edge may lie a few rows off the band's, and a run that starts away from `left` is not the box's.
        runs_from_left = (
            longest_run(gray[row, left:reach] < paper - MIN_BORDER_CONTRAST, MAX_EDGE_BREAK_PIXELS)
            for row in range(max(edge - EDGE_REACH_PIXELS, 0), min(edge + EDGE_REACH_PIXELS + 1, gray.shape[0]))
        )
        ends.append(max((stop for start, stop in runs_from_left if start <= MAX_EDGE_BREAK_PIXELS), default=0))
    grid = [grid_end] if len(chain) >= MIN_GRID_LINES else []
    edge = []
    if min(ends) > 0 and max(ends) - min(ends) <= MAX_EDGE_DISAGREEMENT_CELLS * cell_width:
        edge = [left + round(sum(ends) / 2)]
    # The page's margin lies beyond the box; the nearer of two borders is the box's.
    return ([min(grid + edge)] if grid + edge else []) + edge + ([grid_end] if grid_end else [])


def box_right_of_band(
    gray: np.ndarray,
    band: tuple[int, int, int, int],
    row_width: float,
    printed: bool,
    table_right: float | None,
    own: bool,
    plain: tuple[float, float] = TOTAL_WIDTH_RANGE,
    share: float | None = None,
) -> tuple[Box, bool] | None:
    """The box of a list page's total right of its `band`, up to its right border, on the band's height. Where an
    original count is `printed` before the box, only the width of a row's boxes at the right is taken. `table_right` is
    where the right table's rows end, on this page if `own`, else on the PDF's other pages; the border does not lie
    beyond it by more than the overshoot share of the rows' width, and where no border is found on an own page the box
    ends at it. Returns the box and whether it is clear; a box found only with a border beyond `table_right` is not,
    and is to be ignored. With a `share`, the box is searched no further right than `table_right` plus that share of the
    rows' width. None where the border is not found."""
    cell_width = row_width / DIGIT_BOXES_PER_VOTE
    top, bottom, _, left = band
    low, high = TOTAL_WIDTH_WITH_ORIGINAL_RANGE if printed else plain
    limit = None if share is None or table_right is None else round(table_right + share * row_width)
    found = [
        right
        for right in total_right_borders(gray, top, bottom, left, cell_width, limit)
        if low * cell_width <= right - left <= high * cell_width
    ]
    borders, clear = found, True
    if table_right is not None:
        reach = share or (MAX_RIGHT_OVERSHOOT_SHARE if own else MAX_REFERENCE_OVERSHOOT_SHARE)
        borders = [right for right in found if right <= table_right + reach * row_width]
        # The printed original count leaves no clear border to fall back on where its box is blank.
        if own and not printed and low * cell_width <= table_right - left <= high * cell_width:
            borders.append(round(table_right))
        if not borders:
            borders, clear = found, False
    if not borders:
        return None
    right = borders[0]
    left = round(right - row_width) if printed else left
    return (left, top, right - left, bottom - top), clear


def list_total_box(
    gray: np.ndarray, areas: list[tuple[str, Box]], model: str, table_right: float | None = None, own: bool = True
) -> tuple[Box, bool] | None:
    """The box of a list page's total ("Totaal lijst"): right of the dark band across the page below the tables (see
    `box_right_of_band`). None where the band or the border is not found."""
    boxes = [box for _, box in areas]
    row_height = float(np.median([h for _, _, _, h in boxes]))
    row_width = float(np.median([w for _, _, w, _ in boxes]))
    band = total_band(gray, max(y + h for _, y, _, h in boxes), row_height)
    if band is None:
        return None
    return box_right_of_band(gray, band, row_width, model in PRINTED_ORIGINALS_MODELS, table_right, own)


def filled_total_box(
    gray: np.ndarray,
    areas: list[tuple[str, Box]],
    model: str,
    table_right: float | None = None,
    own: bool = True,
    share: float | None = None,
) -> tuple[Box, bool] | None:
    """The total box of a page where `list_total_box` finds no usable one, after a filled bar (`filled_total_band`) or
    the dark band, whose box may also hold a printed original count before the digit boxes (7 to 8.5 of them in all),
    as in some Na14-1 and N10-1 templates; a model that prints the originals always does. After a filled bar the box
    may be narrower (`TOTAL_WIDTH_FILLED_RANGE`). The first clear box found, searched no further right than
    `table_right` plus `share` of the rows' width."""
    boxes = [box for _, box in areas]
    row_height = float(np.median([h for _, _, _, h in boxes]))
    row_width = float(np.median([w for _, _, w, _ in boxes]))
    top = max(y + h for _, y, _, h in boxes)
    cell_width = row_width / DIGIT_BOXES_PER_VOTE
    for band, plain in (
        (total_band(gray, top, row_height), TOTAL_WIDTH_RANGE),
        (filled_total_band(gray, top, row_height, cell_width), TOTAL_WIDTH_FILLED_RANGE),
    ):
        for printed in (True,) if model in PRINTED_ORIGINALS_MODELS else (True, False):
            found = band and box_right_of_band(gray, band, row_width, printed, table_right, own, plain, share)
            if found and found[1]:
                return found
    return None


def is_list_page(page: dict) -> bool:
    """Whether the page lists candidates, as against a count page."""
    return PageContent(page["content"]) in LIST_CONTENTS


def right_table_edge(areas: list[tuple[str, Box]]) -> float | None:
    """Where the rows of the rightmost table end, of a page with more than one table; None for a page with one."""
    tables = tables_of(areas)
    if len(tables) < 2:
        return None
    return float(max(x + w for _, (x, _, w, _) in tables[max(tables)]))


def box_iou(a: Box, b: Box) -> float:
    width = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    height = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    overlap = max(width, 0) * max(height, 0)
    return overlap / (a[2] * a[3] + b[2] * b[3] - overlap)


def with_totals(labels: list[dict], supplied: dict[tuple[str, int], Box] | None = None) -> list[dict]:
    """The labels with each page's `total` (a box in page pixels and whether it is clear, popped) added as a field,
    unless it is not clear or its width is off the median of the gemeente and model: a stroke of handwriting or the
    page's margin then stood for the border. Such a box is ignored instead, so that training does not take it for
    background where other pages label it. `supplied` holds the totals copied from the field detector, in page pixels
    by page: one stands where the page has no such box, and the box found wins where the two disagree. Where
    none is usable, the box after a filled bar (`filled_total_box`) stands, if the copied one does not and at least
    MIN_AGREEING_TOTALS pages of the gemeente and model have one of its width, within the same deviation. A candidate
    page with no total at all gets its `total_strip`, below its rows and across its right table, ignored: training
    would otherwise take a total there for background (harmless where a template prints none)."""
    supplied = supplied or {}
    widths, filled_widths = defaultdict(list), defaultdict(list)
    for label in labels:
        if label["total"] and label["total"][1]:
            widths[template_key(label)].append(label["total"][0][2])
        if label["total_filled"]:
            filled_widths[template_key(label)].append(label["total_filled"][0][2])
    for label in labels:
        found = label.pop("total")
        strip = label.pop("total_strip")
        filled = label.pop("total_filled")
        copied = supplied.get(page_key(label))
        box = None
        if found is not None:
            median = float(np.median(widths[template_key(label)])) if found[1] else 0.0
            if found[1] and abs(found[0][2] - median) <= MAX_TOTAL_WIDTH_DEVIATION_SHARE * median:
                box = found[0]
                if copied and box_iou(box, copied) < MIN_TOTAL_AGREEMENT_IOU:
                    logger.warning("%s p%d: the total found and the one copied disagree", label["pdf"], label["page"])
            elif not copied:
                label["ignored"].append([round(v * label["scale"], 1) for v in found[0]])
        box = box or copied
        if box is None and filled:
            agreeing = sum(
                abs(width - filled[0][2]) <= MAX_TOTAL_WIDTH_DEVIATION_SHARE * filled[0][2]
                for width in filled_widths[template_key(label)]
            )
            if agreeing >= MIN_AGREEING_TOTALS:
                box = filled[0]
        if box is None and strip:
            label["ignored"].append([round(v * label["scale"], 1) for v in strip])
        if box is None or not label["fields"]:
            continue
        label["boxes"].append([round(v * label["scale"], 1) for v in box])
        label["fields"].append(total_field(label["fields"]))
        label["classes"].append(field_class(label["fields"][-1]))
    return labels


def label_pages(
    pdf: str,
    pages: list[dict],
    rotations: dict[str, int] | None,
    *,
    root: Path,
    output: Path,
    long_side: int,
    templates: TableTemplates | None = None,
    reference_edges: dict[tuple[str, str], float] | None = None,
) -> list[dict]:
    """Write each page of the PDF as the detector was given it, deskewed and scaled to `long_side`; return the label of
    each, its areas scaled with it. A list page's rows past the list that the detectors find consistently are labelled
    too, and so are the unlabelled rows of its tables and whole tables of its `templates`, where their numbers are
    printed; the others are ignored. The total box of a list page, right of the band below its tables, is labelled
    as `L<list>-total`. A count page's `E.<list>` rows left out of the 510b are labelled where printed."""
    labels = []
    edges = [right_table_edge(page["areas"]) for page in pages if page["areas"] and is_list_page(page)]
    table_right = float(np.median([edge for edge in edges if edge])) if any(edges) else None
    with open_pdf(pdf_file(root / pdf)) as document:
        for page in pages:
            image = render_page(document[page["page"] - 1])
            if image is None:
                continue
            gray = np.asarray(image)
            stored = (rotations or {}).get(str(page["page"]))
            gray = upright(gray) if stored is None else turn(gray, stored)
            labelled = page["areas"]
            added, pitch, placed = [], None, []
            if labelled and PageContent(page["content"]) in LIST_CONTENTS and labels_past_list(page):
                added, pitch, placed = past_list_areas(labelled, gray, page["rotation"], page["source"])
            if page["rotation"]:
                gray = rotate(gray, page["rotation"])
            height, width = gray.shape
            page_templates = (templates or {}).get(template_key(page), {})
            areas, added = corrected_areas(page, gray, labelled, added, pitch, page_templates)
            empty = []
            if labelled and PageContent(page["content"]) in LIST_CONTENTS:
                reference = median_contrast(gray, labelled, "left")
                empty = empty_table_boxes(gray, areas, placed, page_templates, pitch or own_pitch(areas), reference)
            on_list_page = bool(labelled) and is_list_page(page)
            total, filled = None, None
            if on_list_page:
                edge = right_table_edge(areas)
                total = list_total_box(gray, areas, page["model"], edge or table_right, own=edge is not None)
                if edge or not (reference := (reference_edges or {}).get(template_key(page))):
                    filled = filled_total_box(gray, areas, page["model"], edge or table_right, own=edge is not None)
                else:
                    filled = filled_total_box(gray, areas, page["model"], reference, False, MAX_RIGHT_OVERSHOOT_SHARE)
            strip = None
            if on_list_page and page["content"] == "candidate-votes":
                tables = tables_of(areas)
                left = min(x for _, (x, _, _, _) in tables[max(tables)])
                right = max(x + w for _, (x, _, w, _) in tables[max(tables)])
                top = max(y + h for _, (_, y, _, h) in areas)
                strip = (left, top, right - left, height - top)
            scale = long_side / max(height, width)
            gray = cv2.resize(gray, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
            path = Path(pdf).with_suffix("") / f"p{page['page']}.jpg"
            (output / path).parent.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(output / path), gray, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
            ignored = clear_of_areas(ignored_areas(page, areas, width, height, added, pitch, empty), areas)
            labels.append(
                {
                    "image": path.as_posix(),
                    **{key: page[key] for key in ("pdf", "page", "model", "content", "split", "source", "checked")},
                    "scale": scale,
                    "boxes": [[round(v * scale, 1) for v in box] for _, box in areas],
                    "classes": [field_class(field) for field, _ in areas],
                    "fields": [field for field, _ in areas],
                    "ignored": [[round(v * scale, 1) for v in box] for box in ignored],
                    # The total box in page pixels and whether it is clear; `with_totals` takes it out.
                    "total": total,
                    # The total box after a filled bar, for where there is none usable; `with_totals` takes it out too.
                    "total_filled": filled,
                    # The strip below the rows, in page pixels, that `with_totals` ignores where there is no total.
                    "total_strip": strip,
                    # What the checks find off in the labelled areas of a page the detectors placed, which training
                    # leaves out.
                    "doubtful": []
                    if page["source"] == "hand"
                    else page_failures(
                        [field for field, _ in labelled],
                        [list(box) for _, box in labelled],
                        width,
                        PageContent(page["content"]) in LIST_CONTENTS,
                    ),
                }
            )
    return labels


def right_table_edges(pages: list[dict]) -> dict[tuple[str, str], float]:
    """The median right edge of the right table of the list pages with two tables, by gemeente and model: where the
    total box of a page without a right table ends, as its PDF has no page to say."""
    found = defaultdict(list)
    for page in pages:
        if page["areas"] and is_list_page(page) and (edge := right_table_edge(page["areas"])):
            found[template_key(page)].append(edge)
    return {key: float(np.median(edges)) for key, edges in found.items()}


def pages_by_pdf(crops: Path, split: Path, checks_file: str | None, hand_file: str | None) -> dict[str, list[dict]]:
    """The pages to label by PDF, with their areas: those the detectors placed, replaced by the pages drawn by hand."""
    with (crops / "pages.csv").open() as file:
        pages = list(csv.DictReader(file))
    with (crops / "crops.csv").open() as file:
        rows = list(csv.DictReader(file))

    kept = complete_pages(pages)
    logger.info("%d of %d vote pages with an area for every field", len(kept), len(pages))

    areas = defaultdict(list)
    for row in rows:
        # A list's total is found here by its own rules, as with the rule-based detectors' crops.
        if page_key(row) in kept and not row["field"].endswith(TOTAL_SUFFIX):
            areas[page_key(row)].append((row["field"], tuple(int(row[key]) for key in ("x", "y", "width", "height"))))
    splits = gemeente_splits(split)
    checks = json.loads(Path(checks_file).read_text()) if checks_file else []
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
    # `past_list` rows past the list, if any, are left undrawn: they are labelled where found and printed, or ignored,
    # as on the detectors' pages; `label_past_list: false` ignores them all, for rows printed without a number.
    hand = json.loads(Path(hand_file).read_text()) if hand_file else []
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
                "label_past_list": drawn.get("label_past_list", True),
                "areas": [(field, tuple(box)) for field, box in drawn["areas"].items()],
                "split": splits.get(str(PurePosixPath(drawn["pdf"]).parent), "train"),
                "source": "hand",
                "checked": key in checked,
            }
        )
    return by_pdf


def main():
    """Write the vote pages whose areas can be trained on to `output`, with `labels.json` listing each page and its
    areas: pages with an area for every field, and the pages drawn or corrected by hand. On count pages the empty
    `E.<list>` rows of a template are labelled where printed. On list pages the rows past the list's last candidate
    are labelled as the next candidates where the detectors find them consistently and their number is printed, and
    ignored where not. Whole tables past the list come from the other pages of the same gemeente and model."""
    params = api.params_show()
    args = get_args()
    root, crops, output = Path(args.dir), Path(args.crops), Path(args.output)
    by_pdf = pages_by_pdf(crops, Path(args.split), args.checks, args.hand_labels)
    supplied = (
        {page_key(total): tuple(total["total"]) for total in json.loads(Path(args.total_labels).read_text())}
        if args.total_labels
        else {}
    )
    templates = table_templates([page for pages in by_pdf.values() for page in pages])
    output.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(by_pdf)
    orientations = json.loads(Path(args.orientations).read_text())
    with parallel_map(params["jobs"]) as run:
        found = run(
            partial(
                label_pages,
                root=root,
                output=output,
                long_side=params["field_labels"]["long-side"],
                templates=templates,
                reference_edges=right_table_edges([page for pages in by_pdf.values() for page in pages]),
            ),
            pdfs,
            [by_pdf[pdf] for pdf in pdfs],
            [orientations.get(pdf) for pdf in pdfs],
        )
        labels = with_totals([label for pdf_labels in found for label in pdf_labels], supplied)
    (output / "labels.json").write_text(json.dumps(labels, indent=1))
    for split in SPLITS:
        logger.info("%s: %d pages", split, sum(label["split"] == split for label in labels))


if __name__ == "__main__":
    main()
