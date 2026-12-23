"""Corrections to the areas the field detector is labelled with: printed rows and tables the detectors missed."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from itertools import combinations, pairwise
from pathlib import PurePosixPath
from typing import NamedTuple

import cv2
import numpy as np

from pv_ocr.utils.field_areas import CANDIDATES_PER_TABLE
from pv_ocr.utils.ocr import DPI
from pv_ocr.utils.pv_toc import LIST_CONTENTS, PageContent
from pv_ocr.utils.vote_tables import BLACK, Box, runs
from scripts.extract_crops import PRINTED_ORIGINALS_MODELS, candidate_table
from scripts.label_checks import page_failures


def candidate_number(field: str) -> int:
    """The candidate in a field of `L<list>-<candidate>`."""
    return int(field.split("-")[1])


def own_pitch(areas: list[tuple[str, Box]]) -> float | None:
    """The median step from one candidate's row to the next within the tables of the areas; None without two rows in
    one table."""
    tables = defaultdict(list)
    for field, (_, y, _, h) in areas:
        tables[candidate_table(field)].append((candidate_number(field), y, h))
    steps = [
        (next_y - y) / (next_candidate - candidate)
        for rows in tables.values()
        for (candidate, y, _), (next_candidate, next_y, _) in pairwise(sorted(rows))
    ]
    return float(np.median(steps)) if steps else None


def table_end(number: int) -> int:
    """The last candidate of the table the candidate is in."""
    return ((number - 1) // CANDIDATES_PER_TABLE + 1) * CANDIDATES_PER_TABLE


MIN_GAP_ROWS = 1.8
"""How many rows the gap between the last `E.<list>` and `E` must hold before rows are looked for in it."""
MAX_PRINTED_LISTS = 25
"""The most lists a template prints rows for."""
MIN_CLEARANCE_SHARE = 0.3
"""How far, as a share of a row, an added `E.<list>` row must end above `E`: the "+ tel op" line lies between."""
PITCH_FACTOR_RANGE = (0.96, 1.04)
"""The `(low, high)` factor of the pitch that added rows are fitted to the row lines with."""
PITCH_FACTOR_STEPS = 17
"""How many pitch factors, evenly spread over PITCH_FACTOR_RANGE, are tried."""
LINE_STRIP_INSET_SHARE = 0.02
"""How far the strip the row lines are looked for in stays from the column's sides, as a share of its width."""
MAX_SKEW_DEGREES = 1.5
"""The steepest skew a count page's column of boxes is taken to follow."""
MIN_SKEW_SPAN_ROWS = 5
"""How many pitches a count page's labelled rows must span for their skew to be fitted."""
MAX_TOP_SHIFT_SHARE = 0.2
"""How far added rows may be moved to fit the row lines, as a share of a row's height."""
CELL_WIDTH_SHARE = 0.45
"""The width of the cell beside a box column that holds a row's printed label or number, as a share of the box width."""
CELL_GAP_PIXELS = 2
"""How far the cell holding a printed label or number starts from the box column."""
CELL_LINE_WIDTH_SHARE = 0.04
"""The width of the strip next to a box column where the grey cell's row lines are looked for, as a share of the box
width: narrow, as the printed label further right has edges of its own."""
CELL_HEIGHT_BAND = (0.25, 0.75)
"""The `(start, end)` share of a row's height, around its middle, that the cell is measured over."""
MIN_PRINTED_CONTRAST_SHARE = 0.5
"""How much contrast a row's cell must have, as a share of the labelled rows' median, to hold a printed label."""
SUBTOTAL_TOLERANCE_SHARE = 0.5
"""How far a row added to a table may end below the bottom of the longest table, as a share of the pitch: the 25th
row's bottom is uncertain, as it has no row line under it."""
NOMINAL_PAGE_WIDTH_PIXELS = round(210 / 25.4 * DPI)
"""The width of an A4 page as rendered; scales the tolerances of `page_failures` where the page is not at hand."""
MIN_TEMPLATE_PAGES = 2
"""How many pages a template's table position must be seen on before tables are made up from it."""
MIN_WIDER_TABLE_RATIO = 1.05
"""How many times the first table's width a later table must be for its rows to be narrowed."""
MAX_EDGE_SHIFT_SHARE = 0.15
"""How far a table's right border is looked for from the first table's width, as a share of that width."""
MIN_EDGE_PROMINENCE = 3.0
"""How many times the median gradient a table's right border must reach to count as an edge."""
MIN_EDGE_GRADIENT = 10.0
"""The lowest grey-level step per pixel that counts as a table's right border."""
MIN_CELL_STEP = 8
"""How many grey levels brighter than the grey label cell the digit boxes left of it are at least."""
CELL_REACH_SHARE = 0.1
"""How far either side of a candidate border the cell is compared with the digit boxes, as a share of the area width:
short of the white lettering in a black label box."""
MAX_BORDER_SHIFT_SHARE = 0.2
"""How far the cell's border may lie from the areas' right side, as a share of their width."""
MAX_BORDER_DEVIATION_PIXELS = 8
"""How far a row's border may lie from the page's median shift before the median is used."""
MIN_BORDER_ROWS = 5
"""How many rows a count must have for a border line to be voted for or sloped; with fewer the borders lie level."""
MIN_BORDER_DRIFT_PIXELS = 4
"""How far the fitted border line must move over the areas for the page to count as tilted."""
MAX_LINE_DEVIATION_PIXELS = 3
"""How far a row's printed border line may lie from the fitted border line before that is used."""
BORDER_LINE_REACH_PIXELS = 16
"""How far either side of the voted border line a row's printed border line is looked for."""
BORDER_SEARCH_SHARE = 0.45
"""How far the border line is looked for either side of the areas' median right side, as a share of their width."""
BORDER_VOTE_ROW_STEP_PIXELS = 4
"""The step in pixels between the rows that vote for a border line."""
BORDER_SKEW_STEPS = 41
"""How many slopes, evenly spread over the MAX_SKEW_DEGREES either side, a border line is tried with."""
BORDER_MEDIAN_PIXELS = 31
"""The size of the median filter the page is smoothed with before border votes are read: it removes handwriting, text
and thin lines and keeps the cells and boxes."""
BORDER_VOTE_HALF_WIDTH_PIXELS = 2
"""How many pixels either side of a place the smoothed page is compared at for a step."""
MAX_BORDER_VOTE = 40
"""The most one row votes for a border, in grey levels of step: a black box then weighs no more than a few cells."""
MIN_BORDER_PROMINENCE = 8.0
"""How many times the median of all lines' votes the best line must collect to be taken for the cells' border."""
MIN_BORDER_LINE_SHARE = 0.9
"""How strong, as a share of a printed line's peak, its side must be to count as the border's: the cell's border is a
line some pixels wide."""
MIN_LINE_AGREEMENT_SHARE = 0.75
"""How many of the rows, as a share, must have a printed line within MAX_LINE_DEVIATION_PIXELS of the fitted border
line for it to be used."""
BLOCK_BORDER_REACH_SHARE = 0.3
"""How far the top and bottom border of a block of count rows are looked for from where the rows put them, as a share
of the row pitch."""
MIN_BLOCK_LINE_CONTRAST = 8
"""How many grey levels darker than the rows around it a horizontal line of the block is at least, in the median over
the block's columns."""
MIN_BLOCK_SHIFT_PIXELS = 4
"""How far a block's first top or last bottom must lie from its border for the rows to be spread between the borders."""
MIN_BLOCK_LINE_SHARE = 0.7
"""How many of a block's row lines, as a share, must show under the rows where they would be spread."""
MIN_ROW_FILL_SHARE = 0.9
"""How much of the pitch the rows of a block must fill, as a share, for them to touch as the printed rows do."""
BLOCK_LINE_TOLERANCE_PIXELS = 3
"""How far a row line may lie from where the rows are spread."""
BLACK_BOX_FIELDS = ("E", "H")
"""The count fields printed beside a black label box."""
DIGIT_BOXES = {"admitted-voters": (4,), "votes-cast": (4, 5), "differences": (3, 4)}
"""How many digit boxes the printed grid of a count may have, by page content: templates print one more for some."""
DIGIT_BOX_WIDTH_RANGE = (50, 80)
"""The `(low, high)` width in pixels of a digit box: it follows the scan's scale."""
DIGIT_BOX_WIDTH_STEP = 0.5
"""The step in pixels at which the width of a digit box is tried: the scan's pitch is not a whole number of pixels."""
MIN_GRID_ROWS = 3
"""How many rows a count page needs for the share of its rows with a line to tell the grid from handwriting."""
MIN_GRID_ROW_SHARE = 0.7
"""The share of a count page's rows in which a line must show for it to be taken as a line of the grid."""
MAX_ABSENT_GRID_ROW_SHARE = 0.2
"""The share of a count page's rows in which a line may show, one box left of the grid, for it to be absent: a
template that prints a fifth box has its line there."""
MAX_PITCH_ERROR_PIXELS = 3
"""How far a grid line may lie from where the pitch puts it, up to the fifth box."""
MIN_FRAME_CONTRAST_RATIO = 1.5
"""How many times darker than the grid's own lines the solid frame line of a fifth box is at least."""
MAX_BOX_WIDTH_SPREAD_PIXELS = 4
"""How far a grid line may lie from where the common box width puts it, on a page whose borders lie on a line: its rows
may print their boxes a pixel apart in width."""
MIN_LINE_CONTRAST = 5
"""How many grey levels darker than its surroundings a grid line is at least, in the weakest row."""
MAX_ABSENT_LINE_CONTRAST = 1.5
"""The most contrast, in the median row, at a place where a grid line is taken to be absent."""
LINE_MARGIN_PIXELS = 6
"""How far either side of a line the grey level of its surroundings is read."""
LINE_GAP_PIXELS = 3
"""How far either side of a line its surroundings start, clear of the line's own width."""
LINE_JITTER_PIXELS = 1
"""How far a printed line may lie from where the grid's pitch puts it."""
MAX_EXTRA_LINE_OFFSET_PIXELS = 5
"""How far the line of a possible extra digit box may lie from where the fitted width puts it: an error of a pixel in
the width adds up over the boxes."""
MIN_INK_PIXELS = 30
"""How many pixels darker than BLACK make a row's box inked, which a pen stroke or a typeset digit does."""
MAX_ORIGINAL_LINE_RATIO = 0.5
"""How much of the grid's own lines' contrast the line left of a column of printed original values has at most: it is
no more than the strokes of their digits."""
MIN_FRAME_LINE_CONTRAST = 20.0
"""How dark, in the weakest row, the solid frame line at the left of a faintly gridded count is at least."""
MIN_FAINT_LINE_CONTRAST = 0.8
"""The mean contrast over the rows that a faint inner line of a framed grid has at least; paper has under 0.5."""
MIN_RULED_COLUMN_SHARE = 0.8
"""The share of the columns across a count box in which a pixel row must be darker than its surroundings for it to be a
ruled line; the words of printed text leave gaps."""
MAX_ROW_LINE_REACH_SHARE = 0.4
"""How far a count row's top or bottom may lie from the printed row line it moves onto, as a share of its height."""
ROW_HEIGHT_CHANGE_RANGE = (0.7, 1.3)
"""The `(low, high)` share of its height that a count row may have after its top and bottom move onto row lines."""
SLOPE_SEARCH_PIXELS = 24
"""How far from the level line the printed grid lines are first sought, to find the slope of a tilted page."""
SLOPE_REFINE_PIXELS = 12
"""How far from the line of the slope found the printed grid lines are sought again, to refine it."""
MAX_FITTED_EDGE_DEVIATION_PIXELS = 12
"""How far a row's side may lie from its block's fitted line and still be put on it, as a row's own border search can
miss by a few pixels; a row further off is no part of the block's column and keeps its own side."""
BRIGHT_ROW_PERCENTILE = 65
"""The percentile over a row's height that its grey level is read at beside the cell: handwriting is dark, paper not."""
LABEL_STRIP_PIXELS = 12
"""The width of the strip beside an area where the black label box's rows are looked for."""
MIN_BLACK_BOX_SHARE = 0.6
"""The lowest height of the total's black label box, as a share of its area, to be taken for the row's."""
MAX_BLACK_BOX_SHARE = 1.5
"""The highest height of the total's black label box, as a share of its area."""
MAX_NARROW_TABLE_SHARE = 0.05
"""How much narrower than its template a later table may be, as a share of the template's width."""
MIN_LABELLED_ROWS = 5
"""How many labelled rows a table needs for its rows to count as placed; the rows of a table with fewer are moved onto
its row lines."""
LINE_TOP_OFFSET_SHARE = 0.03
"""How far above its line a row's top lies, as a share of the row height."""
MIN_LINE_SHIFT_PIXELS = 5
"""The smallest shift of a table onto its row lines that is made; less is within the fit's accuracy."""
LINE_EDGE_SHARE = 0.5
"""How strong a gradient must be, as a share of the strongest in its window, to belong to the same line."""
MIN_LINE_SHARE = 0.2
"""How strong a line must be, as a share of the median of the table's, for a row to be snapped to it."""
MAX_SNAP_SHARE = 0.12
"""How far a row's top may be moved to the line it is snapped to, as a share of the row height."""
MIN_ALIGNMENT_PROMINENCE = 1.5
"""How many times the mean score of all shifts the best shift of a table must score to be applied."""
MIN_EDGE_MOVE_PIXELS = 6
"""The smallest move of a table's side onto a printed edge that is made; less is within the edge's accuracy."""
MIN_WIDTH_EXCESS_PIXELS = 10
"""How much wider than the narrowest table a table must be for its right side to be looked for."""
BORDER_REACH_SHARE = 0.4
"""How far from a table's last row's bottom its border is looked for, as a share of the row height."""
MAX_BORDER_LEVEL = 120.0
"""The highest mean grey level of a row of pixels for it to be taken for a table's thick bottom border."""
MIN_BORDER_MOVE_SHARE = 0.1
"""The smallest move of a table's rows onto its bottom border that is made, as a share of the row height."""
MAX_BORDER_MOVE_SHARE = 0.125
"""The largest move of a table's rows onto its bottom border, as a share of the row height."""
MAX_BORDER_PITCH_SHARE = 0.04
"""How far the spacing of rows spread to a bottom border may differ from the pitch, as a share of it."""
BORDER_GAP_SHARE = 0.05
"""How far a table's last row's bottom lies above the darkest row of its bottom border, as a share of the row height."""
NEAR_BEST_SHARE = 0.98
"""How much of the best score a shift needs to count as good as the best."""
MIN_SNAP_LINE_EDGE = 3.0
"""The median strength, in grey levels, of the strongest lines in the windows a table's rows are snapped within, below
which the table is taken for one printed without row lines."""
MIN_LINE_EDGE = 0.6
"""How strong, in grey levels, the lines at the best shift's row tops must be on average; a table printed without
visible row lines gives only noise."""
MAX_TABLE_TOP_DEVIATION_ROWS = 1.5
"""How many rows a later table's row may lie from the same row of the first table before it is moved there."""


def column_x(boxes: list[Box], pitch: float, skewed: bool) -> Callable[[float], float]:
    """The left edge of a column of boxes at a given y. On a page that is not deskewed it follows the skew: the
    least-squares line through the boxes, with a slope within MAX_SKEW_DEGREES and only where the boxes span
    MIN_SKEW_SPAN_ROWS pitches, as a line through fewer rows would turn jitter into drift. Otherwise the median x."""
    ys = [y for _, y, _, _ in boxes]
    xs = [x for x, _, _, _ in boxes]
    if not skewed or max(ys) - min(ys) < MIN_SKEW_SPAN_ROWS * pitch:
        left = float(np.median(xs))
        return lambda y: left
    limit = np.tan(np.radians(MAX_SKEW_DEGREES))
    slope = float(np.clip(np.polyfit(ys, xs, 1)[0], -limit, limit))
    intercept = float(np.median(np.array(xs) - slope * np.array(ys)))
    return lambda y: intercept + slope * y


def line_edges(gray: np.ndarray, x: float, width: float) -> np.ndarray | None:
    """The strength of a horizontal line at each y in the strip from `x` over `width`: the vertical gradient of its
    row-mean grey level, taking the strongest within a pixel as a line may lie a pixel off a row top. None for an empty
    strip."""
    inset = round(LINE_STRIP_INSET_SHARE * width)
    strip = gray[:, max(round(x) + inset, 0) : max(round(x + width) - inset, 0)]
    if strip.size == 0:
        return None
    gradient = np.abs(np.convolve(strip.mean(axis=1), [1, 0, -1], mode="same"))
    return np.maximum.reduce([np.roll(gradient, shift) for shift in (-1, 0, 1)])


def fitted_tops(
    gray: np.ndarray, x: float, width: float, start: float, pitch: float, height: float, count: int
) -> tuple[list[float], float]:
    """The tops of `count` rows from `start` at about `pitch`, fitted to the horizontal lines in the strip from `x` over
    `width`, and the pitch fitted: the pitch factor and shift of all rows that put most tops on a strong vertical
    gradient of the strip's row-mean grey level."""
    if (edge := line_edges(gray, x, width)) is None:
        return [start + i * pitch for i in range(count)], pitch
    shifts = np.arange(-MAX_TOP_SHIFT_SHARE * height, MAX_TOP_SHIFT_SHARE * height + 1)
    best_score, best_shift, best_pitch = -1.0, 0.0, pitch
    for factor in np.linspace(*PITCH_FACTOR_RANGE, PITCH_FACTOR_STEPS):
        step = factor * pitch
        # One row per shift; the line under the last row counts too.
        tops = start + shifts[:, None] + step * np.arange(count + 1)[None, :]
        at = np.rint(tops).astype(int)
        inside = (at >= 1) & (at < len(edge) - 1)
        scores = np.where(inside, edge[np.clip(at, 0, len(edge) - 1)], 0.0).sum(axis=1)
        best = int(np.argmax(scores))
        if scores[best] > best_score:
            best_score, best_shift, best_pitch = float(scores[best]), float(shifts[best]), step
    return [start + best_shift + i * best_pitch for i in range(count)], best_pitch


def rows_below(
    gray: np.ndarray,
    boxes: list[Box],
    pitch: float,
    count: int,
    skewed: bool,
    lines_in_cell: bool = False,
) -> list[Box]:
    """The boxes of `count` rows below a column's last box, at its median width and, on a skewed page, its skew; as
    high as its median row, or as the pitch fitted if less. The row lines are looked for in the column, or in a strip
    of the grey cell right of it if `lines_in_cell`, for boxes whose own lines are faint."""
    last = max(boxes, key=lambda box: box[1])
    width = float(np.median([w for _, _, w, _ in boxes]))
    height = float(np.median([h for _, _, _, h in boxes]))
    left = column_x(boxes, pitch, skewed)
    start = last[1] + pitch
    if lines_in_cell:
        tops, fitted = fitted_tops(
            gray, left(start) + width + CELL_GAP_PIXELS, CELL_LINE_WIDTH_SHARE * width, start, pitch, height, count
        )
    else:
        tops, fitted = fitted_tops(gray, left(start), width, start, pitch, height, count)
    row_height = min(height, fitted)
    return [(round(left(top)), round(top), round(width), round(row_height)) for top in tops]


def cell_contrast(gray: np.ndarray, box: Box, beside: str) -> float:
    """The contrast, 95th minus 5th percentile, of the cell left or right of the box where the row's number or label is
    printed. Contrast tells a printed label from a blank cell for dark and grey print alike."""
    x, y, w, h = box
    reach = round(CELL_WIDTH_SHARE * w)
    start, end = (x - reach, x - CELL_GAP_PIXELS) if beside == "left" else (x + w + CELL_GAP_PIXELS, x + w + reach)
    top, bottom = (y + round(share * h) for share in CELL_HEIGHT_BAND)
    band = gray[max(top, 0) : max(bottom, 0), max(start, 0) : max(end, 0)]
    if band.size == 0:
        return 0.0
    low, high = np.percentile(band, (5, 95))
    return float(high - low)


def median_contrast(gray: np.ndarray, rows: list[tuple[str, Box]], beside: str) -> float:
    """The median contrast of the cells beside the rows; 0 without rows."""
    return float(np.median([cell_contrast(gray, box, beside) for _, box in rows])) if rows else 0.0


def up_to_last_printed(
    gray: np.ndarray, rows: list[tuple[str, Box]], beside: str, reference: float
) -> list[tuple[str, Box]]:
    """The rows, in order, up to the last whose cell has at least MIN_PRINTED_CONTRAST_SHARE of the reference contrast,
    before the first two rows in a row that fail: a faint scan may lose a single label, but a lone hit far below, such
    as the subtotal's text, does not keep the blank rows above it. No rows when the reference is blank."""
    if reference <= 0:
        return []
    kept, misses = 0, 0
    for index, (_, box) in enumerate(rows):
        if cell_contrast(gray, box, beside) >= MIN_PRINTED_CONTRAST_SHARE * reference:
            kept, misses = index + 1, 0
        elif (misses := misses + 1) == 2:
            break
    return rows[:kept]


def tables_of(areas: list[tuple[str, Box]]) -> dict[int, list[tuple[str, Box]]]:
    """The candidate areas by the index of their table in the list, in the order given."""
    tables = defaultdict(list)
    for field, box in areas:
        tables[candidate_table(field)].append((field, box))
    return tables


def labels_past_list(page: dict) -> bool:
    """Whether the page has rows past the list that may be labelled."""
    return int(page["past_list"]) > 0 and page.get("label_past_list", True)


def printed_rows(gray: np.ndarray, rows: list[tuple[str, Box]], reference: float) -> list[tuple[str, Box]]:
    """The candidate rows of each table up to the last with its number printed; the rows below it are blank."""
    ordered = sorted(rows, key=lambda row: candidate_number(row[0]))
    return [row for table in tables_of(ordered).values() for row in up_to_last_printed(gray, table, "left", reference)]


def empty_count_rows(gray: np.ndarray, areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The `E.<list>` rows a votes-cast template prints for lists that took part in no 510b, between the last labelled
    `E.<list>` and `E`: those with their `E.<list>` printed in the cell right of the boxes. They have no 510b value and
    serve as detector labels only."""
    rows = sorted(((field, box) for field, box in areas if field.startswith("E.")), key=lambda row: row[1][1])
    totals = [box for field, box in areas if field == "E"]
    if len(rows) < 2 or not totals:
        return []
    numbers = [int(field[2:]) for field, _ in rows]
    # E numbers that do not ascend down the page are not a column of lists.
    if any(b <= a for a, b in pairwise(numbers)):
        return []
    pitch = float(
        np.median([(b[1] - a[1]) / (nb - na) for (_, a), (_, b), na, nb in zip(rows, rows[1:], numbers, numbers[1:])])
    )
    total_top = totals[0][1]
    gap_rows = (total_top - rows[-1][1][1]) / pitch - 1
    count = min(int(gap_rows), MAX_PRINTED_LISTS - max(numbers))
    if gap_rows < MIN_GAP_ROWS or count < 1:
        return []
    boxes = rows_below(gray, [box for _, box in rows], pitch, count, skewed=True, lines_in_cell=True)
    if line := tilted_border_line(
        [(y + h / 2, x + w, field.startswith("E.")) for field, (x, y, w, h) in areas],
        MIN_SKEW_SPAN_ROWS * float(np.median([box[3] for _, box in rows])),
    ):
        # On a tilted page the rows follow the cells' border line, which the column of the labelled rows may not show.
        boxes = [
            (round(line(y + h / 2, True)) - w, y, w, h)
            if abs(line(y + h / 2, True) - (x + w)) > MAX_LINE_DEVIATION_PIXELS
            else (x, y, w, h)
            for x, y, w, h in boxes
        ]
    clear = [
        (f"E.{max(numbers) + 1 + index}", box)
        for index, box in enumerate(boxes)
        if box[1] + box[3] * (1 + MIN_CLEARANCE_SHARE) <= total_top
    ]
    return up_to_last_printed(gray, clear, "right", median_contrast(gray, rows, "right"))


def unlabelled_table_rows(gray: np.ndarray, areas: list[tuple[str, Box]], pitch: float) -> list[tuple[str, Box]]:
    """The rows past each table's last area up to its 25th, not yet known to be printed. With more than one table, a
    row may end at most SUBTOTAL_TOLERANCE_SHARE of a pitch below the longest table's bottom, under which the subtotal
    lies. `pitch` is the step between rows: a table with one area has none of its own, and that area's first row may
    be shorter than the pitch."""
    tables = tables_of(areas)
    longest = max(tables.values(), key=len)
    bottom = max(y + h for _, (_, y, _, h) in longest) + SUBTOTAL_TOLERANCE_SHARE * pitch
    list_name = areas[0][0].rsplit("-", 1)[0]
    rows = []
    for table in tables.values():
        last = max(candidate_number(field) for field, _ in table)
        if count := table_end(last) - last:
            limit = gray.shape[0] if table is longest or len(tables) == 1 else bottom
            boxes = rows_below(gray, [box for _, box in table], pitch, count, skewed=False)
            rows += [(f"{list_name}-{last + 1 + i}", box) for i, box in enumerate(boxes) if box[1] + box[3] <= limit]
    return rows


class TableTemplate(NamedTuple):
    """Where a table lies beside the first table on the pages of one template."""

    shift: float
    """The table's x minus that of the table before it."""
    width: float


type TableTemplates = dict[tuple[str, str], dict[int, TableTemplate]]
"""By gemeente and PV model, the template of each column on the page after the first."""


def template_key(page: dict) -> tuple[str, str]:
    return str(PurePosixPath(page["pdf"]).parent), page["model"]


def table_templates(pages: Sequence[dict]) -> TableTemplates:
    """The median shift and width of each column after the first, by gemeente and PV model, from the list pages that
    have it labelled beside the table before it: the detectors' pages without failures, and those drawn by hand. A
    column is the table's index less that of the page's first table, so the later pages of a list share the evidence
    of its first. A width over MIN_WIDER_TABLE_RATIO of the first table's is the first table's, as `narrowed_tables`
    cuts it. Columns seen on fewer than MIN_TEMPLATE_PAGES pages have no template."""
    shifts, widths = defaultdict(list), defaultdict(list)
    for page in pages:
        areas = page["areas"]
        if PageContent(page["content"]) not in LIST_CONTENTS or not areas:
            continue
        if page["source"] != "hand" and page_failures(
            [field for field, _ in areas], [list(box) for _, box in areas], NOMINAL_PAGE_WIDTH_PIXELS, True
        ):
            continue
        tables = {table: [box for _, box in rows] for table, rows in tables_of(areas).items()}
        first = min(tables)
        first_width = float(np.median([w for _, _, w, _ in tables[first]]))
        for table, boxes in tables.items():
            if table - 1 in tables:
                key = (template_key(page), table - first)
                width = float(np.median([w for _, _, w, _ in boxes]))
                shifts[key].append(
                    np.median([x for x, _, _, _ in boxes]) - np.median([x for x, _, _, _ in tables[table - 1]])
                )
                widths[key].append(width if width <= MIN_WIDER_TABLE_RATIO * first_width else first_width)
    templates = defaultdict(dict)
    for (gemeente_model, column), values in shifts.items():
        if len(values) >= MIN_TEMPLATE_PAGES:
            templates[gemeente_model][column] = TableTemplate(
                float(np.median(values)), float(np.median(widths[gemeente_model, column]))
            )
    return dict(templates)


def missing_table_rows(
    gray: np.ndarray,
    areas: list[tuple[str, Box]],
    templates: dict[int, TableTemplate],
    pitch: float,
    reference: float,
) -> list[tuple[str, Box]]:
    """The rows of whole tables past the list, with no area at all, whose number is printed. Going on from the page's
    first table, a table follows one labelled to its 25th row: it lies beside it at the template's shift and width, at
    the same row tops refined to the row lines in its own column, and then each snapped to its own line where lines
    are visible."""
    if not areas:
        return []
    list_name = areas[0][0].rsplit("-", 1)[0]
    tables = tables_of(areas)
    first = min(tables)
    added = []
    for column, template in sorted(templates.items()):
        table = first + column
        if table in tables:
            continue
        before = tables.get(table - 1, [])
        # A table that is absent or short ends the list: the rows past it are not tables.
        if not any(candidate_number(field) == table * CANDIDATES_PER_TABLE for field, _ in before):
            break
        boxes = [box for _, box in before]
        top_row = min(before, key=lambda row: candidate_number(row[0]))
        start = top_row[1][1] - (candidate_number(top_row[0]) - (table - 1) * CANDIDATES_PER_TABLE - 1) * pitch
        height = float(np.median([h for _, _, _, h in boxes]))
        left = round(float(np.median([x for x, _, _, _ in boxes])) + template.shift)
        tops, fitted = fitted_tops(gray, left, template.width, start, pitch, height, CANDIDATES_PER_TABLE)
        bottom = max(y + h for _, y, _, h in boxes) + SUBTOTAL_TOLERANCE_SHARE * pitch
        row_height = round(min(height, fitted))
        printed = []
        # Without clear row lines the fitted tops are noise, and numbers may fall outside the rows they are fitted
        # to: the table is also tried level with the one before it, and the placement with more printed rows kept.
        alternatives = [tops]
        if not lines_visible(gray, left, template.width, tops, height, MIN_SNAP_LINE_EDGE):
            alternatives.append([start + i * pitch for i in range(CANDIDATES_PER_TABLE)])
        for placed in alternatives:
            snapped = line_snapped_tops(gray, left, template.width, placed, height)
            rows = [
                (
                    f"{list_name}-{table * CANDIDATES_PER_TABLE + 1 + i}",
                    (left, round(top), round(template.width), row_height),
                )
                for i, top in enumerate(placed)
                if top + row_height <= bottom
            ]
            # Whether a row is printed is judged where the template puts it; the rows kept get their own lines.
            kept = [
                (field, (x, round(snapped[candidate_number(field) - table * CANDIDATES_PER_TABLE - 1]), w, h))
                for field, (x, _, w, h) in printed_rows(gray, rows, reference)
            ]
            if len(kept) > len(printed):
                printed = kept
        tables[table] = printed
        added += tables[table]
    return added


def empty_table_boxes(
    gray: np.ndarray,
    areas: list[tuple[str, Box]],
    placed: list[Box],
    templates: dict[int, TableTemplate],
    pitch: float | None,
    reference: float,
) -> list[Box]:
    """The tables of a list page that end up with no area: those the detector placed past the list, at most 25 rows
    high, and those its template has beside the page's first table, each beside the table before it, boxed or
    labelled. A template's column is boxed only where it is printed: down to the last row at the table before it whose
    number cell has the contrast of the labelled ones; templates that print one column leave the paper blank. They are
    ignored whatever `past_list` counts, as the fills may have labelled other rows that the detector never counted."""
    max_height = round(CANDIDATES_PER_TABLE * pitch) if pitch else gray.shape[0]
    boxes = [(x, y, w, min(h, max_height)) for x, y, w, h in placed]
    tables = tables_of(areas) if areas else {}
    extents = {}  # of each table, its left, top and median row height
    for table, rows in tables.items():
        first = min(rows, key=lambda row: candidate_number(row[0]))
        # The top of the table's first row, also where that is not labelled.
        top = first[1][1] - (candidate_number(first[0]) - table * CANDIDATES_PER_TABLE - 1) * (pitch or 0)
        extents[table] = (
            float(np.median([x for _, (x, _, _, _) in rows])),
            round(top),
            float(np.median([h for _, (_, _, _, h) in rows])),
        )
    for column, template in sorted(templates.items() if pitch else []):
        table = min(tables, default=0) + column
        if table in tables or table - 1 not in extents:
            continue
        before_left, top, row_height = extents[table - 1]
        left = round(before_left + template.shift)
        tops, fitted = fitted_tops(gray, left, template.width, top, pitch, row_height, CANDIDATES_PER_TABLE)
        height = round(min(row_height, fitted))
        rows = [("", (left, round(row_top), round(template.width), height)) for row_top in tops]
        if printed := up_to_last_printed(gray, rows, "left", reference):
            bottom = min(printed[-1][1][1] + height, gray.shape[0])
            boxes.append((left, top, round(template.width), bottom - top))
            extents[table] = (left, top, row_height)
    return [
        (x, y, w, h)
        for x, y, w, h in boxes
        if not any(x <= ax + aw / 2 < x + w and y <= ay + ah / 2 < y + h for _, (ax, ay, aw, ah) in areas)
    ]


def vertical_border(gray: np.ndarray, rows: list[Box], expected: float, width: float) -> int | None:
    """The x of a table's left or right border: of the clear vertical edges in the column-mean grey level over the rows,
    within MAX_EDGE_SHIFT_SHARE of the width from `expected`, the one nearest to it; None without one."""
    first = max(round(expected - MAX_EDGE_SHIFT_SHARE * width), 1)
    last = min(round(expected + MAX_EDGE_SHIFT_SHARE * width), gray.shape[1] - 2)
    top, bottom = min(y for _, y, _, _ in rows), max(y + h for _, y, _, h in rows)
    band = gray[max(top, 0) : bottom, first - 1 : last + 2]
    if band.shape[0] == 0 or band.shape[1] < 3:
        return None
    columns = band.mean(axis=0)
    gradient = np.abs(columns[2:] - columns[:-2])  # at x = first + index
    edges = np.flatnonzero(gradient >= max(MIN_EDGE_PROMINENCE * float(np.median(gradient)), MIN_EDGE_GRADIENT))
    if not len(edges):
        return None
    # The edge nearest to where the border should lie, as a stronger one may be the digits' box.
    return first + int(min(edges, key=lambda index: abs(first + index - expected)))


def narrowed_tables(gray: np.ndarray, areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The areas with the rows of a later table that is wider than the first table cut at its right border: the
    detectors often run such boxes past it. The border lies one width of the first table from the table's left."""
    tables = tables_of(areas)
    if len(tables) < 2:
        return areas
    first_table = min(tables)
    first = float(np.median([w for _, (_, _, w, _) in tables[first_table]]))
    narrowed = dict(areas)
    for table, rows in tables.items():
        boxes = [box for _, box in rows]
        if table == first_table or np.median([w for _, _, w, _ in boxes]) <= MIN_WIDER_TABLE_RATIO * first:
            continue
        expected = float(np.median([x for x, _, _, _ in boxes])) + first
        right = vertical_border(gray, boxes, expected, first) or round(expected)
        for field, (x, y, _, h) in rows:
            narrowed[field] = (x, y, right - x, h)
    return list(narrowed.items())


def cell_border(profile: np.ndarray, first: int, last: int, reach: int) -> int | None:
    """The first x from `first` to `last` where the grey label cell starts: the median of the `reach` columns before it
    is MIN_CELL_STEP brighter than even the brightest of the `reach` columns from it on. `profile` is bright over the
    rows, so a handwritten digit touching the cell leaves paper in it and is no cell."""
    for x in range(max(first, reach), min(last, len(profile) - reach)):
        if np.median(profile[x - reach : x]) - profile[x : x + reach].max() >= MIN_CELL_STEP:
            return x
    return None


def voted_border_line(gray: np.ndarray, areas: list[tuple[str, Box]]) -> Callable[[float], float] | None:
    """The rough line the label cells' borders lie on, as the border's x at a y, seen over the whole strip of the areas
    rather than in each row: the line within MAX_SKEW_DEGREES and BORDER_SEARCH_SHARE of the areas' width that most rows
    vote for, each by how much brighter the page smoothed by a median filter is left of it than right of it. None unless
    it beats the typical line by MIN_BORDER_PROMINENCE."""
    width = float(np.median([w for _, (_, _, w, _) in areas]))
    centre = round(float(np.median([x + w for _, (x, _, w, _) in areas])))
    top, bottom = min(y for _, (_, y, _, _) in areas), max(y + h for _, (_, y, _, h) in areas)
    margin, tilt = round(BORDER_SEARCH_SHARE * width), np.tan(np.radians(MAX_SKEW_DEGREES))
    middle, drift = (top + bottom) / 2, round(tilt * (bottom - top) / 2)
    reach = BORDER_VOTE_HALF_WIDTH_PIXELS
    first = max(centre - margin - drift - reach, 0)
    last = min(centre + margin + drift + reach + 1, gray.shape[1])
    if top < 0 or bottom > gray.shape[0] or last - first < 2 * reach + 1:
        return None
    smooth = cv2.medianBlur(np.ascontiguousarray(gray[top:bottom, first:last]), BORDER_MEDIAN_PIXELS).astype(np.float32)
    # votes[row, i]: the step at x = first + reach + i.
    votes = np.clip(smooth[:, : -2 * reach] - smooth[:, 2 * reach :], 0, MAX_BORDER_VOTE)
    rows = np.arange(0, bottom - top, BORDER_VOTE_ROW_STEP_PIXELS)
    offsets = np.arange(centre - margin, centre + margin + 1)
    best_votes, best_slope, best_offset, collected = -1.0, 0.0, 0, []
    for slope in np.linspace(-tilt, tilt, BORDER_SKEW_STEPS):
        along = np.round(slope * (rows + top - middle)).astype(int)
        at = np.clip(offsets[None, :] + along[:, None] - first - reach, 0, votes.shape[1] - 1)
        total = votes[rows[:, None], at].sum(axis=0)
        collected.append(total)
        if total.max() > best_votes:
            best_votes, best_slope, best_offset = float(total.max()), float(slope), int(offsets[total.argmax()])
    if best_votes < MIN_BORDER_PROMINENCE * float(np.median(collected)):
        return None
    return lambda y: best_offset + best_slope * (y - middle)


def border_line(rows: list[tuple[float, float, bool]], span: float) -> Callable[[float, bool], float] | None:
    """The line the label cells' borders lie on, as the border's x at a y, for `rows` of `(y, border, in_list)`: the
    line that most borders lie within MAX_LINE_DEVIATION_PIXELS of, level or, with MIN_BORDER_ROWS rows, through two
    borders at least `span` apart with a slope within MAX_SKEW_DEGREES, the flattest of equals. Its offset is the median
    of the `E.<list>` rows and of the others each, as a template may start them apart. None without rows."""
    if not rows:
        return None
    ys, borders, in_list = (np.array(column, dtype=float) for column in zip(*rows))
    limit = np.tan(np.radians(MAX_SKEW_DEGREES))
    candidates = [(0.0, border) for border in borders]
    if len(rows) >= MIN_BORDER_ROWS:
        candidates += [
            (slope, borders[i] - slope * ys[i])
            for i, j in combinations(range(len(rows)), 2)
            if abs(ys[j] - ys[i]) >= span and abs(slope := (borders[j] - borders[i]) / (ys[j] - ys[i])) <= limit
        ]
    best_slope, best_offset, best_inliers = 0.0, float(np.median(borders)), -1
    for slope, offset in sorted(candidates, key=lambda candidate: abs(candidate[0])):
        inliers = int((np.abs(borders - slope * ys - offset) <= MAX_LINE_DEVIATION_PIXELS).sum())
        if inliers > best_inliers:
            best_slope, best_offset, best_inliers = slope, offset, inliers
    inside = np.abs(borders - best_slope * ys - best_offset) <= MAX_LINE_DEVIATION_PIXELS
    offsets = borders - best_slope * ys
    pooled = float(np.median(offsets[inside]))
    by_group = {
        group: float(np.median(offsets[inside & (in_list == group)])) if (inside & (in_list == group)).any() else pooled
        for group in (0, 1)
    }
    return lambda y, listed: by_group[int(listed)] + best_slope * y


def tilted_border_line(rows: list[tuple[float, float, bool]], span: float) -> Callable[[float, bool], float] | None:
    """The `border_line` of `rows` if it moves MIN_BORDER_DRIFT_PIXELS over them and at least MIN_LINE_AGREEMENT_SHARE
    of the rows lie on it; None for a level line or a poor fit."""
    if (line := border_line(rows, span)) is None:
        return None
    ys = [y for y, _, _ in rows]
    on_line = sum(abs(border - line(y, listed)) <= MAX_LINE_DEVIATION_PIXELS for y, border, listed in rows)
    drift = abs(line(max(ys), False) - line(min(ys), False))
    return line if drift >= MIN_BORDER_DRIFT_PIXELS and on_line >= MIN_LINE_AGREEMENT_SHARE * len(rows) else None


def border_line_near(gray: np.ndarray, y: int, h: int, expected: int) -> int | None:
    """The x of the printed line nearest to `expected` within BORDER_LINE_REACH_PIXELS: of the stretches where the line
    contrast reaches MIN_LINE_CONTRAST, the nearest, at the first x of it within MIN_BORDER_LINE_SHARE of its peak.
    None without."""
    first, last = expected - BORDER_LINE_REACH_PIXELS, expected + BORDER_LINE_REACH_PIXELS
    if first < LINE_MARGIN_PIXELS or last + LINE_MARGIN_PIXELS >= gray.shape[1]:
        return None
    contrast = line_contrast(gray, y, h, first, last)
    if not (stretches := runs(contrast >= MIN_LINE_CONTRAST)):
        return None
    start, end = min(stretches, key=lambda stretch: abs((stretch[0] + stretch[1]) / 2 - (expected - first)))
    return first + start + int(np.argmax(contrast[start:end] >= MIN_BORDER_LINE_SHARE * contrast[start:end].max()))


def border_shifts(gray: np.ndarray, areas: list[tuple[str, Box]]) -> tuple[list[int], bool]:
    """How far each area's right side moves to the left border of the grey or black label cell beside it, and whether
    the borders lay on a line. A row that finds a cell near its right side gives a border; a row that finds none, or
    one over MAX_BORDER_DEVIATION_PIXELS from the median, takes the median. A count of MIN_BORDER_ROWS rows or more also
    has the line its strip votes for fitted to the printed lines at the cells' borders. Where fewer than half of the
    rows find a cell, or the rows' own borders lie on a line that is tilted, the line gives the borders: a row keeps its
    own border, or else its printed line, where within MAX_LINE_DEVIATION_PIXELS of the fitted line, and takes the
    line otherwise. Without borders no area moves."""
    width = float(np.median([w for _, (_, _, w, _) in areas]))
    reach, limit = round(CELL_REACH_SHARE * width), round(MAX_BORDER_SHIFT_SHARE * width)
    rights = [x + w for _, (x, _, w, _) in areas]
    profiles = [
        np.percentile(gray[y + h // 4 : y + h - h // 4], BRIGHT_ROW_PERCENTILE, axis=0).astype(np.float32)
        for _, (_, y, _, h) in areas
    ]
    borders = [cell_border(profile, right - limit, right + limit, reach) for profile, right in zip(profiles, rights)]
    shifts = [None if border is None else border - right for border, right in zip(borders, rights)]
    found = [shift for shift in shifts if shift is not None]
    median = round(float(np.median(found))) if found else 0
    agreeing = [shift for shift in found if abs(shift - median) <= MAX_BORDER_DEVIATION_PIXELS]
    level = (
        [s if s is not None and abs(s - median) <= MAX_BORDER_DEVIATION_PIXELS else median for s in shifts]
        if len(agreeing) * 2 >= len(areas)
        else None
    )
    fallback = (level or [0] * len(areas), False)
    if len(areas) < MIN_BORDER_ROWS or not (voted := voted_border_line(gray, areas)):
        return fallback

    centres = [y + h / 2 for _, (_, y, _, h) in areas]
    in_list = [field.startswith("E.") for field, _ in areas]
    lines = [border_line_near(gray, y, h, round(voted(centre))) for (_, (_, y, _, h)), centre in zip(areas, centres)]
    span = MIN_SKEW_SPAN_ROWS * float(np.median([h for _, (_, _, _, h) in areas]))
    points = [(c, p, g) for c, p, g in zip(centres, lines, in_list) if p is not None]
    if not (fitted := border_line(points, span)):
        return fallback
    expected = [fitted(c, g) for c, g in zip(centres, in_list)]
    on_line = [p is not None and abs(p - e) <= MAX_LINE_DEVIATION_PIXELS for p, e in zip(lines, expected)]
    if sum(on_line) < MIN_LINE_AGREEMENT_SHARE * len(areas):
        return fallback
    if level is not None:
        # The rows' own borders, where found, must lie on a tilted line, as they do on a tilted page.
        near = [b for b, e in zip(borders, expected) if b is not None and abs(b - e) <= MAX_LINE_DEVIATION_PIXELS]
        if tilted_border_line(points, span) is None or len(near) * 2 < len(found):
            return fallback
    # The borders found at black label boxes are sure: they must lie on the line, or another printed line was voted.
    black = [
        abs(b - e) <= MAX_LINE_DEVIATION_PIXELS
        for b, e, profile in zip(borders, expected, profiles)
        if b is not None and np.median(profile[b + reach // 2 : b + reach]) < BLACK
    ]
    if black and sum(black) * 2 < len(black):
        return fallback
    moved = [
        border - r
        if border is not None and abs(border - e) <= MAX_LINE_DEVIATION_PIXELS
        else printed - r
        if printed is not None and abs(printed - e) <= MAX_LINE_DEVIATION_PIXELS
        else round(e) - r
        for border, printed, e, r in zip(borders, lines, expected, rights)
    ]
    return moved, True


def surrounding_contrast(values: np.ndarray, axis: int = 0) -> np.ndarray:
    """How much darker each grey level of a profile is than the levels LINE_GAP_PIXELS to LINE_MARGIN_PIXELS to either
    side, the darkest of those LINE_JITTER_PIXELS around it: a thin line stands out."""
    margin = LINE_MARGIN_PIXELS
    around = sum(np.roll(values, side * k, axis) for k in range(LINE_GAP_PIXELS, margin + 1) for side in (-1, 1)) / (
        2 * (margin - LINE_GAP_PIXELS + 1)
    )
    jitter = range(-LINE_JITTER_PIXELS, LINE_JITTER_PIXELS + 1)
    return around - np.minimum.reduce([np.roll(values, side, axis) for side in jitter])


def line_contrast(gray: np.ndarray, y: int, h: int, first: int, last: int) -> np.ndarray:
    """For each x from `first` to `last`, how much darker the column-mean grey level over the middle of the row is than
    the columns LINE_GAP_PIXELS to LINE_MARGIN_PIXELS pixels to either side: a thin grid line stands out, a handwritten
    stroke hardly."""
    margin = LINE_MARGIN_PIXELS
    column = gray[y + h // 8 : y + h - h // 8, first - margin : last + margin + 1].mean(axis=0)
    return surrounding_contrast(column)[margin:-margin]


def line_contrasts(
    gray: np.ndarray,
    areas: list[tuple[str, Box]],
    rights: list[int],
    reach: int,
    jitter_pixels: int = LINE_JITTER_PIXELS,
) -> list[np.ndarray]:
    """The line contrast of each row from `reach` pixels left of its right border to the border, at most
    `jitter_pixels` off, indexed by x minus that start."""
    jitter = range(-jitter_pixels, jitter_pixels + 1)
    return [
        np.maximum.reduce([np.roll(c, shift) for shift in jitter])
        for c in (line_contrast(gray, y, h, right - reach, right) for (_, (_, y, _, h)), right in zip(areas, rights))
    ]


def digit_box_width(
    gray: np.ndarray,
    areas: list[tuple[str, Box]],
    rights: list[int],
    boxes: int,
    jitter_pixels: int = LINE_JITTER_PIXELS,
) -> int | None:
    """The width in pixels of the digit boxes of the printed grid left of the rows' right borders: the width at which
    the grid's `boxes` lines stand out most, the weakest row counting so that handwriting over a line does not. None
    unless the outer line and all but one of the others reach MIN_LINE_CONTRAST."""
    low, high = DIGIT_BOX_WIDTH_RANGE
    reach = boxes * high + 2 * jitter_pixels
    if min(rights) - reach < LINE_MARGIN_PIXELS or max(rights) + LINE_MARGIN_PIXELS >= gray.shape[1]:
        return None
    contrasts = line_contrasts(gray, areas, rights, reach, jitter_pixels)
    best, best_strength = None, 0.0
    for width in range(low, high + 1):
        lines = np.min([[c[reach - k * width] for k in range(1, boxes + 1)] for c in contrasts], axis=0)
        present = lines >= MIN_LINE_CONTRAST
        if present[-1] and present.sum() >= boxes - 1 and lines.sum() > best_strength:
            best, best_strength = width, float(lines.sum())
    return best


def digit_boxes(
    gray: np.ndarray,
    areas: list[tuple[str, Box]],
    rights: list[int],
    counts: tuple[int, ...],
    jitter_pixels: int = LINE_JITTER_PIXELS,
) -> tuple[int, int] | None:
    """The number of digit boxes and the width of each of the grid of a count page, one of `counts`. The width comes
    from the fewest. A line one box further left, looked for up to MAX_EXTRA_LINE_OFFSET_PIXELS from where the
    width puts it, that shows in every row adds a box; one clearly absent keeps the count; in between the grid is not
    known. None where no grid is found."""
    width = digit_box_width(gray, areas, rights, counts[0], jitter_pixels)
    if width is None:
        return None
    if len(counts) == 1:
        return counts[0], width
    if (extra := near_line_contrasts(gray, areas, rights, width, counts[1])) is None:
        return None
    if min(extra) >= MIN_LINE_CONTRAST:
        return counts[1], width
    return (counts[0], width) if np.median(extra) < MAX_ABSENT_LINE_CONTRAST else None


def shown_digit_boxes(
    gray: np.ndarray,
    areas: list[tuple[str, Box]],
    rights: list[int],
    counts: tuple[int, ...],
    jitter_pixels: int = LINE_JITTER_PIXELS,
) -> tuple[int, int] | None:
    """The number of digit boxes, one of `counts`, and the width of each of a count page's printed grid, found where
    the grid's lines show in MIN_GRID_ROW_SHARE of the rows and no line of a further box shows in over
    MAX_ABSENT_GRID_ROW_SHARE, within MAX_EXTRA_LINE_OFFSET_PIXELS of where the pitch puts it. Faint or dashed lines and
    handwriting over a line in a row do not hide the grid, as with `digit_boxes`, which wants them in every row. None
    where no such grid is found, or a fifth box may be printed."""
    low, high = DIGIT_BOX_WIDTH_RANGE
    most = counts[-1]
    if len(areas) < MIN_GRID_ROWS:
        return None
    reach = min((most + 1) * high + 2 * LINE_JITTER_PIXELS, min(rights) - LINE_MARGIN_PIXELS)
    if reach < low or max(rights) + LINE_MARGIN_PIXELS >= gray.shape[1]:
        return None
    contrasts = np.array(line_contrasts(gray, areas, rights, reach, jitter_pixels))
    row_share = (contrasts >= MIN_LINE_CONTRAST).mean(axis=0)
    # The line of a further box is looked for within MAX_EXTRA_LINE_OFFSET_PIXELS: the pitch is not exact.
    offset = MAX_EXTRA_LINE_OFFSET_PIXELS
    near = np.maximum.reduce([np.roll(contrasts, shift, axis=1) for shift in range(-offset, offset + 1)])
    near_share = (near >= MIN_LINE_CONTRAST).mean(axis=0)
    strength = np.median(contrasts, axis=0)
    best, best_strength = None, 0.0
    for width in np.arange(low, high + DIGIT_BOX_WIDTH_STEP, DIGIT_BOX_WIDTH_STEP):
        at = [reach - round(k * width) for k in range(1, most + 2)]
        if at[-1] < offset:
            continue
        boxes = 0
        while boxes <= most and row_share[at[boxes]] >= MIN_GRID_ROW_SHARE:
            boxes += 1
        if not counts[0] <= boxes <= most or near_share[at[boxes]] > MAX_ABSENT_GRID_ROW_SHARE:
            continue
        if (total := float(sum(strength[at[:boxes]]))) > best_strength:
            best, best_strength = (boxes, float(width)), total
    return best


def near_line_contrasts(
    gray: np.ndarray,
    areas: list[tuple[str, Box]],
    rights: list[int],
    width: float,
    boxes: int,
    offset: int = MAX_EXTRA_LINE_OFFSET_PIXELS,
) -> np.ndarray | None:
    """For each row, the strongest line contrast within `offset` pixels of `boxes` boxes of `width` left of its right
    border; None where that lies off the page."""
    reach = round(boxes * width) + offset + LINE_JITTER_PIXELS
    if min(rights) - reach < LINE_MARGIN_PIXELS:
        return None
    at = reach - round(boxes * width)
    return np.array([c[at - offset : at + offset + 1].max() for c in line_contrasts(gray, areas, rights, reach)])


def line_share_near(
    gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], width: float, boxes: int
) -> float | None:
    """The share of the rows with a line, MIN_LINE_CONTRAST dark, near the place of the `boxes`th box's line."""
    near = near_line_contrasts(gray, areas, rights, width, boxes)
    return None if near is None else float((near >= MIN_LINE_CONTRAST).mean())


def line_strength(
    gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], width: float, boxes: int
) -> float | None:
    """The median over the rows of the line contrast within MAX_PITCH_ERROR_PIXELS of the `boxes`th box's line."""
    near = near_line_contrasts(gray, areas, rights, width, boxes, MAX_PITCH_ERROR_PIXELS)
    return None if near is None else float(np.median(near))


def with_further_box(
    gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], grid: tuple[int, float]
) -> tuple[int, float] | None:
    """The `grid` with one box more where a template prints a fifth box: a line shows in MIN_GRID_ROW_SHARE of the rows
    one box further left, at least MIN_FRAME_CONTRAST_RATIO times as dark as the grid's own lines, which are dotted or
    thin where its frame is solid, and none follows one box further. Otherwise the line is of another grid, as in a
    template that prints the original and the corrected counts side by side, whose right border is as dark as the
    corrected grid's lines or is followed by more lines; `grid` stays then. None where a line shows one box left in
    over MAX_ABSENT_GRID_ROW_SHARE of the rows without filling MIN_GRID_ROW_SHARE, or the lines cannot be looked for."""
    boxes, width = grid
    near = line_share_near(gray, areas, rights, width, boxes + 1)
    if near is None or MAX_ABSENT_GRID_ROW_SHARE < near < MIN_GRID_ROW_SHARE:
        return None
    if near < MIN_GRID_ROW_SHARE:
        return grid
    beyond = line_share_near(gray, areas, rights, width, boxes + 2)
    strengths = [line_strength(gray, areas, rights, width, k) for k in range(1, boxes + 2)]
    if beyond is None or None in strengths or beyond > MAX_ABSENT_GRID_ROW_SHARE:
        return grid
    return (boxes + 1, width) if strengths[-1] >= MIN_FRAME_CONTRAST_RATIO * np.median(strengths[:-1]) else grid


def inked_share(gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], width: float, box: int) -> float:
    """The share of the rows with ink in the `box`th box of `width` left of their right border, clear of its lines."""
    inked = []
    for (_, (_, y, _, h)), right in zip(areas, rights):
        left, end = (
            round(right - box * width) + LINE_MARGIN_PIXELS,
            round(right - (box - 1) * width) - LINE_MARGIN_PIXELS,
        )
        cell = gray[y + h // 4 : y + h - h // 4, max(left, 0) : max(end, 0)]
        inked.append(int((cell < BLACK).sum()) > MIN_INK_PIXELS)
    return float(np.mean(inked))


def original_values_grid(
    gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], counts: tuple[int, ...]
) -> tuple[int, float] | None:
    """The fewest boxes of the grid of a template that prints the original counts in a column left of it, as the
    Na14-1 of some gemeenten does: the lines of that many boxes show in every row, as `digit_box_width` wants, and the
    box left of them holds ink in MIN_GRID_ROW_SHARE of the rows, the printed value. The column's own line can look like
    the line of one more box, so the grid is not left to its count. Only where no other search finds a grid; None where
    the lines or the ink are missing."""
    for jitter in (LINE_JITTER_PIXELS, MAX_BOX_WIDTH_SPREAD_PIXELS):
        if (width := digit_box_width(gray, areas, rights, counts[0], jitter)) is not None:
            if inked_share(gray, areas, rights, width, counts[0] + 1) >= MIN_GRID_ROW_SHARE:
                return counts[0], width
    return None


def without_original_values(
    gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], grid: tuple[int, float]
) -> tuple[int, float]:
    """The `grid` of five boxes or more without its leftmost where that holds the printed original values of an Na14-1
    that prints them left of the grid: it holds ink in MIN_GRID_ROW_SHARE of the rows and its line is under
    MAX_ORIGINAL_LINE_RATIO of the contrast of the others, where a fifth box has a solid frame or as dark a line."""
    boxes, width = grid
    strengths = [line_strength(gray, areas, rights, width, k) for k in range(1, boxes + 1)]
    if boxes < 5 or None in strengths:
        return grid
    weak = strengths[-1] < MAX_ORIGINAL_LINE_RATIO * float(np.median(strengths[:-1]))
    return (boxes - 1, width) if weak and inked_share(gray, areas, rights, width, boxes) >= MIN_GRID_ROW_SHARE else grid


def framed_digit_boxes(
    gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], counts: tuple[int, ...]
) -> tuple[int, float] | None:
    """The number of digit boxes, one of `counts`, and the width of each of a grid that is a solid frame with faint
    lines between its boxes, as some scans print or lose them: a line at least MIN_FRAME_LINE_CONTRAST in every row
    where the boxes end, a faint line (MIN_FAINT_LINE_CONTRAST on average) at each box before it, and no line of a
    further box. None unless exactly one count fits."""
    low, high = DIGIT_BOX_WIDTH_RANGE
    offset = MAX_EXTRA_LINE_OFFSET_PIXELS
    reach = min((counts[-1] + 1) * high + offset, min(rights) - LINE_MARGIN_PIXELS)
    if reach < counts[0] * low or max(rights) + LINE_MARGIN_PIXELS >= gray.shape[1]:
        return None
    contrasts = np.array(line_contrasts(gray, areas, rights, reach))
    fits = []
    for boxes in counts:
        best = None
        for width in np.arange(low, high + DIGIT_BOX_WIDTH_STEP, DIGIT_BOX_WIDTH_STEP):
            at = [reach - round(k * width) for k in range(1, boxes + 2)]
            if at[-1] < offset:
                continue
            frame = contrasts[:, at[boxes - 1]].min()
            inner = [contrasts[:, i].mean() for i in at[: boxes - 1]]
            further = (
                contrasts[:, at[boxes] - offset : at[boxes] + offset + 1].max(axis=1) >= MIN_LINE_CONTRAST
            ).mean()
            if (
                frame >= MIN_FRAME_LINE_CONTRAST
                and min(inner, default=1.0) >= MIN_FAINT_LINE_CONTRAST
                and further <= MAX_ABSENT_GRID_ROW_SHARE
                and (best is None or frame > best[0])
            ):
                best = (float(frame), (boxes, float(width)))
        if best:
            fits.append(best[1])
    return fits[0] if len(fits) == 1 else None


def gridded_count_areas(
    gray: np.ndarray, areas: list[tuple[str, Box]], content: str, model: str
) -> list[tuple[str, Box]]:
    """The count areas of a page with their right side at the grey label cell's border and, where the printed digit
    grid and its number of boxes are known, their left side at its outer line: the detectors put the box a fixed
    distance left of the label, so it can end off the grid on either side. An area keeps its left side otherwise. On a
    page whose borders lie on a line the rows' boxes may differ a pixel in width, and the grid is looked for with that
    spread, and where that finds none the grid is sought by `shown_digit_boxes`, except for a model that prints the
    originals left of the grid, which keeps the fewest boxes, as their grid's line looks like one more."""
    if not areas or content not in DIGIT_BOXES:
        return areas
    shifts, on_line = border_shifts(gray, areas)
    rights = [x + w + shift for (_, (x, _, w, _)), shift in zip(areas, shifts)]
    counts = DIGIT_BOXES[content][:1] if model in PRINTED_ORIGINALS_MODELS else DIGIT_BOXES[content]
    grid = digit_boxes(gray, areas, rights, counts)
    if grid is None and on_line:
        grid = digit_boxes(gray, areas, rights, counts, MAX_BOX_WIDTH_SPREAD_PIXELS)
    if grid is not None and len(counts) == 1 and model not in PRINTED_ORIGINALS_MODELS:
        grid = with_further_box(gray, areas, rights, grid)
    shown = None
    if grid is None and model not in PRINTED_ORIGINALS_MODELS:
        grid = shown_digit_boxes(gray, areas, rights, counts)
        if grid is None:
            grid = shown_digit_boxes(gray, areas, rights, counts, MAX_BOX_WIDTH_SPREAD_PIXELS)
        shown = grid
    if grid is None:
        grid = original_values_grid(gray, areas, rights, counts)
    if grid is None and model not in PRINTED_ORIGINALS_MODELS:
        grid = framed_digit_boxes(gray, areas, rights, counts)
    elif model not in PRINTED_ORIGINALS_MODELS:
        grid = without_original_values(gray, areas, rights, grid)
    lefts = []
    for (_, (x, _, _, _)), right in zip(areas, rights):
        left = x if grid is None else round(right - grid[0] * grid[1])
        # A grid only the lenient search finds moves a side that lies off it by more than the lines' accuracy.
        lefts.append(x if shown and abs(left - x) < MIN_EDGE_MOVE_PIXELS else left)
    return [(field, (left, y, right - left, h)) for (field, (_, y, _, h)), left, right in zip(areas, lefts, rights)]


def total_on_black_box(gray: np.ndarray, areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The areas with the totals `E` and `H` put on the black label box beside them, as the detectors place them off
    their row by up to half the row, up or down. One with no black box of about its height beside it stays."""
    fitted = []
    for field, (x, y, w, h) in areas:
        strip = gray[:, x + w + CELL_GAP_PIXELS : x + w + CELL_GAP_PIXELS + LABEL_STRIP_PIXELS]
        if field in BLACK_BOX_FIELDS and strip.size:
            candidates = [
                (top, bottom)
                for top, bottom in runs(np.median(strip, axis=1) < BLACK)
                if top < y + h and bottom > y and MIN_BLACK_BOX_SHARE * h <= bottom - top <= MAX_BLACK_BOX_SHARE * h
            ]
            if candidates:
                top, bottom = max(candidates, key=lambda run: min(run[1], y + h) - max(run[0], y))
                y, h = top, bottom - top
        fitted.append((field, (x, y, w, h)))
    return fitted


def row_line_contrast(gray: np.ndarray, left: int, right: int, top: int, bottom: int) -> np.ndarray:
    """For each y from `top` to `bottom`, the `surrounding_contrast` of the median grey level across `left` to
    `right`: a printed row line stands out, handwriting over part of the columns does not."""
    margin = LINE_MARGIN_PIXELS
    rows = np.median(gray[top - margin : bottom + margin + 1, left:right], axis=1)
    return surrounding_contrast(rows)[margin:-margin]


def row_line_near(
    contrast: np.ndarray, first: int, y: float, spread: int, ruled: np.ndarray | None = None
) -> int | None:
    """The y of the row line nearest to `y` within `spread`, if there is a clear one; `contrast` starts at `first`.
    With `ruled`, from `ruled_line_share`, the darkest of the lines that are ruled all across instead: the printed
    border of a row, not a line of text or a dotted line inside it."""
    low = max(round(y) - spread - first, 0)
    window = contrast[low : max(round(y) + spread - first + 1, 0)]
    peaks = [low + start + int(window[start:end].argmax()) for start, end in runs(window >= MIN_BLOCK_LINE_CONTRAST)]
    if ruled is None:
        return first + min(peaks, key=lambda peak: abs(peak + first - y)) if peaks else None
    peaks = [peak for peak in peaks if ruled[peak] >= MIN_RULED_COLUMN_SHARE]
    return first + max(peaks, key=lambda peak: contrast[peak]) if peaks else None


def ruled_line_share(gray: np.ndarray, left: int, right: int, top: int, bottom: int) -> np.ndarray:
    """For each y from `top` to `bottom`, the share of the columns from `left` to `right` in which the
    `surrounding_contrast` reaches MIN_LINE_CONTRAST, not that of their median as in `row_line_contrast`: a ruled line
    is dark all across, where a line of text is dark only in parts."""
    margin = LINE_MARGIN_PIXELS
    rows = gray[top - margin : bottom + margin + 1, left:right].astype(np.float32)
    return (surrounding_contrast(rows) >= MIN_LINE_CONTRAST).mean(axis=1)[margin:-margin]


def row_lines_under(contrast: np.ndarray, first: int, top: float, step: float, count: int) -> int:
    """How many of `count` rows from `top` at `step` have a row line at their top, within the tolerance."""
    return sum(
        row_line_near(contrast, first, top + i * step, BLOCK_LINE_TOLERANCE_PIXELS) is not None for i in range(count)
    )


def row_pitch_on_lines(
    contrast: np.ndarray, first: int, top: float, count: int, pitch: float, whole_pitch: int
) -> float:
    """The pitch within PITCH_FACTOR_RANGE of `pitch` that puts most of `count` rows from `top` on a row line, the
    nearest to the pixel pitch `whole_pitch` of equals."""
    steps = np.linspace(*PITCH_FACTOR_RANGE, PITCH_FACTOR_STEPS) * pitch
    return max(steps, key=lambda step: (row_lines_under(contrast, first, top, step, count), -abs(step - whole_pitch)))


def rows_between_borders(
    gray: np.ndarray, rows: list[tuple[str, Box]], full_height: bool
) -> list[tuple[str, Box]] | None:
    """The `rows` of a block, top to bottom, spread evenly between the block's printed top and bottom border, so that
    a small error in the pitch cannot build up. Rows keep their height, or take the pitch if `full_height`; None where
    the borders are not clear, an end moves by MIN_BLOCK_SHIFT_PIXELS or less, or the new rows do not lie on more row
    lines than the old.

    A border is the row line nearest to the rows' end within BLOCK_BORDER_REACH_SHARE of the pitch. A list of rows with
    a line one row below its bottom border goes on past its rows, so only its top is kept and the pitch is fitted to the
    lines."""
    count = len(rows)
    left = min(x for _, (x, _, _, _) in rows) + CELL_GAP_PIXELS
    right = max(x + w for _, (x, _, w, _) in rows) - CELL_GAP_PIXELS
    first_top, last_bottom = rows[0][1][1], rows[-1][1][1] + rows[-1][1][3]
    pitch = round((last_bottom - first_top) / count)
    median_height = float(np.median([h for _, (_, _, _, h) in rows]))
    reach = round(BLOCK_BORDER_REACH_SHARE * pitch)
    first = first_top - reach - pitch - BLOCK_LINE_TOLERANCE_PIXELS
    last = last_bottom + reach + pitch + BLOCK_LINE_TOLERANCE_PIXELS
    if median_height < MIN_ROW_FILL_SHARE * pitch:
        return None
    if first < LINE_MARGIN_PIXELS or last + LINE_MARGIN_PIXELS >= gray.shape[0] or right <= left:
        return None
    contrast = row_line_contrast(gray, left, right, first, last)

    top = row_line_near(contrast, first, first_top, reach)
    bottom = row_line_near(contrast, first, last_bottom, reach)
    if top is None:
        return None
    if bottom is not None and (
        full_height
        or row_line_near(contrast, first, bottom + (bottom - top) / count, BLOCK_LINE_TOLERANCE_PIXELS) is None
    ):
        step = (bottom - top) / count
    elif full_height:
        return None
    else:
        step = row_pitch_on_lines(contrast, first, top, count, (last_bottom - first_top) / count, pitch)

    last_end = top + (count - 1) * step + step
    if max(abs(top - first_top), abs(last_end - last_bottom)) <= MIN_BLOCK_SHIFT_PIXELS:
        return None
    lines = row_lines_under(contrast, first, top, step, count)
    placed = sum(row_line_near(contrast, first, row[1][1], BLOCK_LINE_TOLERANCE_PIXELS) is not None for row in rows)
    if lines < MIN_BLOCK_LINE_SHARE * count or lines <= placed:
        return None
    height = round(step) if full_height else min(round(median_height), round(step))
    return [(field, (x, round(top + i * step), w, height)) for i, (field, (x, _, w, _)) in enumerate(rows)]


def count_rows_on_lines(gray: np.ndarray, areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The areas with the rows of each block of a votes-cast page spread between the block's borders: the `E.<list>`
    rows, if they are numbered from 1 without a gap, and `E`, `F` and `G`, which fill their block."""
    placed = dict(areas)
    list_rows = sorted((row for row in areas if row[0].startswith("E.")), key=lambda row: row[1][1])
    total_rows = sorted((row for row in areas if row[0] in ("E", "F", "G")), key=lambda row: row[1][1])
    blocks = [
        (list_rows, [f"E.{number}" for number in range(1, len(list_rows) + 1)], False),
        (total_rows, ["E", "F", "G"], True),
    ]
    for rows, expected, full_height in blocks:
        if len(rows) >= 2 and [field for field, _ in rows] == expected:
            if spread := rows_between_borders(gray, rows, full_height):
                placed.update(spread)
    return [(field, placed[field]) for field, _ in areas]


def box_centre(box: Box) -> float:
    """The y of the middle of a box."""
    return box[1] + box[3] / 2


def printed_slope(gray: np.ndarray, blocks: list[list[tuple[str, Box]]], lefts: list[float]) -> float:
    """The slope of the printed grid lines left of the rows of each block, `lefts` being where the block's rows have
    them level: the median of the slopes between lines found at least MIN_SKEW_SPAN_ROWS rows apart, within
    MAX_SKEW_DEGREES, and level where fewer than MIN_BORDER_ROWS lines are found or it moves them less than
    MIN_BORDER_DRIFT_PIXELS. The lines are sought within SLOPE_SEARCH_PIXELS of the level line, then within
    SLOPE_REFINE_PIXELS of the slope found, as a tilted page moves the rows' lines far from it."""
    limit = np.tan(np.radians(MAX_SKEW_DEGREES))
    span = MIN_SKEW_SPAN_ROWS * float(np.median([h for rows in blocks for _, (_, _, _, h) in rows]))
    slope = 0.0
    for reach in (SLOPE_SEARCH_PIXELS, SLOPE_REFINE_PIXELS):
        found = []
        for index, (rows, left) in enumerate(zip(blocks, lefts)):
            for _, (_, y, _, h) in rows:
                expected = round(left + slope * (y + h / 2))
                first = expected - reach
                if first < LINE_MARGIN_PIXELS or expected + reach + LINE_MARGIN_PIXELS >= gray.shape[1]:
                    continue
                contrast = line_contrast(gray, y, h, first, expected + reach)
                if contrast.max() >= MIN_LINE_CONTRAST:
                    found.append((index, y + h / 2, first + int(contrast.argmax())))
        if len(found) < MIN_BORDER_ROWS:
            return 0.0
        slopes = [
            (b[2] - a[2]) / (b[1] - a[1])
            for a, b in combinations(found, 2)
            if a[0] == b[0] and abs(b[1] - a[1]) >= span
        ]
        if not slopes:
            return 0.0
        slope = float(np.clip(np.median(slopes), -limit, limit))
    ys = [y for rows in blocks for _, (_, y, _, h) in rows]
    return slope if abs(slope) * (max(ys) - min(ys)) >= MIN_BORDER_DRIFT_PIXELS else 0.0


def straight_count_edges(gray: np.ndarray, areas: list[tuple[str, Box]], labelled: set[str]) -> list[tuple[str, Box]]:
    """The areas with the left and the right sides of each block, the `E.<list>` rows and the others, on a straight
    line: the median offset of the block's `labelled` rows' sides, along the slope of the printed grid lines. A
    labelled side within MAX_FITTED_EDGE_DEVIATION_PIXELS of its line goes onto it; a row that is not labelled, as
    those added for the printed `E.<list>` rows are, always does."""
    blocks = [
        rows
        for listed in (True, False)
        if (rows := [(f, b) for f, b in areas if f.startswith("E.") == listed and f in labelled])
    ]
    if not blocks:
        return areas
    everyone = {listed: [(f, b) for f, b in areas if f.startswith("E.") == listed] for listed in (True, False)}
    lefts = [float(np.median([b[0] for _, b in rows])) for rows in blocks]
    slope = printed_slope(gray, [everyone[rows[0][0].startswith("E.")] for rows in blocks], lefts)
    placed = {}
    for rows in blocks:
        listed = rows[0][0].startswith("E.")
        left = float(np.median([b[0] - slope * box_centre(b) for _, b in rows]))
        right = float(np.median([b[0] + b[2] - slope * box_centre(b) for _, b in rows]))
        for field, (x, y, w, h) in everyone[listed]:
            on_left, on_right = left + slope * box_centre((x, y, w, h)), right + slope * box_centre((x, y, w, h))
            own = field in labelled
            new_left = round(on_left) if not own or abs(on_left - x) <= MAX_FITTED_EDGE_DEVIATION_PIXELS else x
            new_right = (
                round(on_right) if not own or abs(on_right - (x + w)) <= MAX_FITTED_EDGE_DEVIATION_PIXELS else x + w
            )
            placed[field] = (new_left, y, new_right - new_left, h)
    return [(field, placed.get(field, box)) for field, box in areas]


def rows_on_row_lines(gray: np.ndarray, areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The rows of a differences page with each top and bottom moved onto the darkest printed row line within
    MAX_ROW_LINE_REACH_SHARE of the row's height: the detectors can place the rows a fraction of a row off. The rows
    stay as they are unless every top and bottom finds a line, no row's height changes beyond ROW_HEIGHT_CHANGE_RANGE,
    and a move is over MIN_BLOCK_SHIFT_PIXELS."""
    rows = sorted(areas, key=lambda row: row[1][1])
    low, high = ROW_HEIGHT_CHANGE_RANGE
    height = float(np.median([h for _, (_, _, _, h) in rows]))
    reach = round(MAX_ROW_LINE_REACH_SHARE * height)
    left = min(x for _, (x, _, _, _) in rows) + CELL_GAP_PIXELS
    right = max(x + w for _, (x, _, w, _) in rows) - CELL_GAP_PIXELS
    first = rows[0][1][1] - reach - BLOCK_LINE_TOLERANCE_PIXELS
    last = rows[-1][1][1] + rows[-1][1][3] + reach + BLOCK_LINE_TOLERANCE_PIXELS
    if first < LINE_MARGIN_PIXELS or last + LINE_MARGIN_PIXELS >= gray.shape[0] or right <= left:
        return areas
    contrast = row_line_contrast(gray, left, right, first, last)
    ruled = ruled_line_share(gray, left, right, first, last)
    moved = {}
    for field, (x, y, w, h) in rows:
        top, bottom = (row_line_near(contrast, first, edge, reach, ruled) for edge in (y, y + h))
        if top is None or bottom is None or not low * h <= bottom - top <= high * h:
            return areas
        moved[field] = (x, top, w, bottom - top)
    if max(abs(moved[f][i] - box[i]) for f, box in rows for i in (1, 3)) <= MIN_BLOCK_SHIFT_PIXELS:
        return areas
    return [(field, moved[field]) for field, _ in areas]


def count_page_areas(gray: np.ndarray, areas: list[tuple[str, Box]], content: str, model: str) -> list[tuple[str, Box]]:
    """The areas of a detector-placed count page: right and left sides at the cells and the grid, `E` and `H` on their
    black boxes, the printed `E.<list>` rows left out of the 510b added, the rows of each block spread between its
    borders and their sides on one straight line per block."""
    fitted = total_on_black_box(gray, gridded_count_areas(gray, areas, content, model))
    labelled = {field for field, _ in fitted}
    rows = count_rows_on_lines(gray, fitted + empty_count_rows(gray, fitted))
    if content == "differences":
        rows = rows_on_row_lines(gray, rows)
    return straight_count_edges(gray, rows, labelled)


def tables_at_first_top(areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The areas with the rows of a later table that lie over MAX_TABLE_TOP_DEVIATION_ROWS from where the same row of
    the first table is put there: the tables of a list stand side by side with their rows level, so a lone row the
    detectors found at the subtotal (as the one candidate of a short second table) is moved up to its row. The tables
    keep their x and height."""
    tables = tables_of(areas)
    if len(tables) < 2:
        return areas
    first = min(tables)
    if len(tables[first]) < 2 or (pitch := own_pitch(areas)) is None:
        return areas
    reference = {(candidate_number(field) - 1) % CANDIDATES_PER_TABLE: box for field, box in tables[first]}
    anchor, (_, anchor_top, _, anchor_height) = min(reference.items())

    def row_top(row: int) -> float:
        return reference[row][1] if row in reference else anchor_top + (row - anchor) * pitch

    moved = {}
    for table, rows in tables.items():
        if table == first:
            continue
        expected = [row_top((candidate_number(field) - 1) % CANDIDATES_PER_TABLE) for field, _ in rows]
        if (
            float(np.median([abs(box[1] - top) for (_, box), top in zip(rows, expected)]))
            > MAX_TABLE_TOP_DEVIATION_ROWS * pitch
        ):
            moved |= {
                field: (x, round(top), w, round(anchor_height)) for (field, (x, _, w, _)), top in zip(rows, expected)
            }
    return [(field, moved.get(field, box)) for field, box in areas]


def table_line_shift(gray: np.ndarray, rows: list[tuple[str, Box]]) -> int | None:
    """How far to move a table's rows down to put their tops LINE_TOP_OFFSET_SHARE of the row height above the lines
    most of them lie near, within MAX_TOP_SHIFT_SHARE of the row height; the table's first top is its border and does
    not count. None without a clear best shift."""
    x, width, height = (float(np.median([box[i] for _, box in rows])) for i in (0, 2, 3))
    tops = np.array([box[1] for field, box in rows if candidate_number(field) % CANDIDATES_PER_TABLE != 1])
    if (edge := line_edges(gray, x, width)) is None or len(tops) < 2:
        return None
    reach = round(MAX_TOP_SHIFT_SHARE * height)
    shifts = np.arange(-reach, reach + 1)
    scores = edge[np.clip(tops[None, :] + shifts[:, None], 0, len(edge) - 1)].sum(axis=1)
    if scores.max() < MIN_ALIGNMENT_PROMINENCE * scores.mean() or scores.max() < MIN_LINE_EDGE * len(tops):
        return None
    # Of the shifts as good as the best, the one nearest to none.
    return int(min(shifts[scores >= NEAR_BEST_SHARE * scores.max()], key=abs)) - round(LINE_TOP_OFFSET_SHARE * height)


def lines_visible(
    gray: np.ndarray, x: float, width: float, tops: list[float], height: float, floor: float = MIN_LINE_EDGE
) -> bool:
    """Whether the strip from `x` over `width` has row lines at the tops: the median over the rows after the first of
    the strongest line within MAX_SNAP_SHARE of the row height of a top is at least `floor` grey levels."""
    if (edge := line_edges(gray, x, width)) is None:
        return False
    reach = round(MAX_SNAP_SHARE * height)
    strengths = [float(edge[max(round(top) - reach, 0) : round(top) + reach + 1].max(initial=0.0)) for top in tops[1:]]
    return bool(strengths) and float(np.median(strengths)) >= floor


def line_snapped_tops(gray: np.ndarray, x: float, width: float, tops: list[float], height: float) -> list[float]:
    """The tops with all but the first moved onto the nearest row line in the strip from `x` over `width`, within
    MAX_SNAP_SHARE of the row height, to LINE_TOP_OFFSET_SHARE of the row height above it: printed rows are not at an
    even pitch, so each top follows its own line. The first top is the table's border and stays. All stay in a table
    whose windows' strongest lines have a median under MIN_SNAP_LINE_EDGE, as one printed without row lines, and a top
    stays whose window holds no line as strong as MIN_LINE_SHARE of that median."""
    if (edge := line_edges(gray, x, width)) is None:
        return tops
    reach = round(MAX_SNAP_SHARE * height)
    offset = round(LINE_TOP_OFFSET_SHARE * height)
    windows = [(max(round(top) - reach, 0), min(round(top) + reach + 1, len(edge))) for top in tops[1:]]
    strengths = [float(edge[first:last].max()) if last > first else 0.0 for first, last in windows]
    if not strengths or (typical := float(np.median(strengths))) < MIN_SNAP_LINE_EDGE:
        return tops
    snapped = [tops[0]]
    for top, (first, last), strength in zip(tops[1:], windows, strengths):
        if strength < MIN_LINE_SHARE * typical:
            snapped.append(top)
            continue
        # The middle of the strongest line, whose two edges a thick line shows apart.
        window = edge[first:last]
        strong = np.flatnonzero(window >= LINE_EDGE_SHARE * strength)
        snapped.append(first + float(np.average(strong, weights=window[strong])) - offset)
    return snapped


def line_aligned_tables(gray: np.ndarray, areas: list[tuple[str, Box]], labelled: set[str]) -> list[tuple[str, Box]]:
    """The areas with each table that has rows past the `labelled` ones and fewer than MIN_LABELLED_ROWS labelled ones
    moved onto its row lines. The detector's rows below a short first row lie a few pixels off the printed ones; a table
    with more labelled rows has that in the offset the rows past them move by, one with fewer has no such evidence."""
    moved = {}
    for rows in tables_of(areas).values():
        count = sum(field in labelled for field, _ in rows)
        if count < MIN_LABELLED_ROWS and count < len(rows):
            shift = table_line_shift(gray, rows)
            if shift is None or abs(shift) < MIN_LINE_SHIFT_PIXELS:
                continue
            # The first row keeps its top, under the table's border, and ends with the rows below it.
            moved |= {
                field: (x, y, w, h + shift)
                if candidate_number(field) % CANDIDATES_PER_TABLE == 1
                else (x, y + shift, w, h)
                for field, (x, y, w, h) in rows
            }
    return [(field, moved.get(field, box)) for field, box in areas]


def bottom_border(levels: np.ndarray, expected: int, reach: int) -> int | None:
    """The y of the thick line nearest to `expected` within `reach`, the darkest row of the nearest run of rows at most
    MAX_BORDER_LEVEL dark; None without one. A subtotal's line may lie further down."""
    window = np.arange(max(expected - reach, 0), min(expected + reach, len(levels)))
    dark = window[levels[window] <= MAX_BORDER_LEVEL]
    if not len(dark):
        return None
    stretches = np.split(dark, np.flatnonzero(np.diff(dark) > 1) + 1)
    run = min(stretches, key=lambda run: np.min(np.abs(run - expected)))
    return int(run[np.argmin(levels[run])])


def border_filled_rows(
    gray: np.ndarray, areas: list[tuple[str, Box]], pitch: float, reference: float
) -> list[tuple[str, Box]]:
    """The rows left of each table past its last area, up to its 25th, where the table's bottom border lies where they
    end: the thick line under the 25th row, found within BORDER_REACH_SHARE of the row height from where the rows at
    `pitch` would end, dark enough (at most MAX_BORDER_LEVEL). The rows are spread evenly from the last area to
    BORDER_GAP_SHARE of the row height above the border, at the last area's height, if that spacing is within
    MAX_BORDER_PITCH_SHARE of `pitch`, and if the numbers beside most of them are printed."""
    list_name = areas[0][0].rsplit("-", 1)[0]
    added = []
    for rows in tables_of(areas).values():
        last = max(rows, key=lambda row: candidate_number(row[0]))
        number = candidate_number(last[0])
        count = table_end(number) - number
        if not count:
            continue
        x, y, width, _ = last[1]
        height = round(float(np.median([box[3] for _, box in rows])))
        inset = round(LINE_STRIP_INSET_SHARE * width)
        levels = gray[:, x + inset : x + width - inset].mean(axis=1)
        border = bottom_border(levels, round(y + height + count * pitch), round(BORDER_REACH_SHARE * height))
        if border is None:
            continue
        spacing = (border - round(BORDER_GAP_SHARE * height) - height - y) / count
        if abs(spacing - pitch) > MAX_BORDER_PITCH_SHARE * pitch:
            continue
        new = [(f"{list_name}-{number + k}", (x, round(y + k * spacing), width, height)) for k in range(1, count + 1)]
        # Most of their numbers must be printed: a template may print the last ones faint.
        if median_contrast(gray, new, "left") >= MIN_PRINTED_CONTRAST_SHARE * reference:
            added += new
    return added


def border_aligned_tables(gray: np.ndarray, areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The areas with each table that has its 25th row and no visible row lines (`lines_visible`) moved onto the printed
    table's bottom border, the thick line under that row (`bottom_border`). The row ends BORDER_GAP_SHARE of the row
    height short of it. The move is clipped to MAX_BORDER_MOVE_SHARE and made if at least MIN_BORDER_MOVE_SHARE. The
    rows below the first move together, as the detector's lie a constant few pixels high where no row lines are
    visible; the first keeps its top."""
    moved = {}
    for rows in tables_of(areas).values():
        last = max(rows, key=lambda row: candidate_number(row[0]))
        if candidate_number(last[0]) % CANDIDATES_PER_TABLE:
            continue
        x, y, width, _ = last[1]
        # The 25th row may run down to the subtotal, so its bottom is a row height below its top.
        height = round(float(np.median([box[3] for _, box in rows])))
        # MIN_LINE_EDGE, not the stricter MIN_SNAP_LINE_EDGE of the template: a stricter gate moved correct tables.
        if lines_visible(gray, x, width, [box[1] for _, box in rows], height):
            continue
        inset = round(LINE_STRIP_INSET_SHARE * width)
        border = bottom_border(
            gray[:, x + inset : x + width - inset].mean(axis=1), y + height, round(BORDER_REACH_SHARE * height)
        )
        if border is None:
            continue
        move = border - round(BORDER_GAP_SHARE * height) - (y + height)
        move = int(np.clip(move, -MAX_BORDER_MOVE_SHARE * height, MAX_BORDER_MOVE_SHARE * height))
        if abs(move) >= MIN_BORDER_MOVE_SHARE * height:
            moved |= {
                field: (bx, by, bw, bh + move)
                if candidate_number(field) % CANDIDATES_PER_TABLE == 1
                else (bx, by + move, bw, bh)
                for field, (bx, by, bw, bh) in rows
            }
    return [(field, moved.get(field, box)) for field, box in areas]


def edge_aligned_tables(gray: np.ndarray, areas: list[tuple[str, Box]], labelled: set[str]) -> list[tuple[str, Box]]:
    """The areas with each table moved onto its printed sides, where a clear vertical edge lies near enough. A table
    with no `labelled` row is translated, its width kept, to the border of the grey number column at its left. A table
    wider than the narrowest of the page's tables by MIN_WIDTH_EXCESS_PIXELS is cut at a border near that width, so one
    the detectors made too wide gets its width and none is widened. Moves under MIN_EDGE_MOVE_PIXELS stay."""
    tables = tables_of(areas)
    widths = {index: float(np.median([w for _, (_, _, w, _) in rows])) for index, rows in tables.items()}
    narrowest = min(widths.values())
    moved = {}
    for index, rows in tables.items():
        boxes = [box for _, box in rows]
        x, width = float(np.median([box[0] for box in boxes])), widths[index]
        left = x
        if not any(field in labelled for field, _ in rows):
            edge = vertical_border(gray, boxes, x, width)
            left = edge if edge is not None and abs(edge - x) >= MIN_EDGE_MOVE_PIXELS else x
        new_width = width
        if width - narrowest >= MIN_WIDTH_EXCESS_PIXELS:
            right = vertical_border(gray, boxes, left + narrowest, narrowest)
            if right is not None and width - (right - left) >= MIN_EDGE_MOVE_PIXELS:
                new_width = right - left
        if left != x or new_width != width:
            moved |= {field: (round(left), y, round(new_width), h) for field, (_, y, _, h) in rows}
    return [(field, moved.get(field, box)) for field, box in areas]


def widened_tables(areas: list[tuple[str, Box]], templates: dict[int, TableTemplate]) -> list[tuple[str, Box]]:
    """The areas with the rows of a later table that is narrower than its template by over MAX_NARROW_TABLE_SHARE at the
    template's width: the detectors end a table whose right border is faint short, inside the digits written there."""
    tables = tables_of(areas)
    first = min(tables)
    widened = {}
    for table, rows in tables.items():
        template = templates.get(table - first)
        if template and np.median([w for _, (_, _, w, _) in rows]) < (1 - MAX_NARROW_TABLE_SHARE) * template.width:
            widened |= {field: (x, y, round(template.width), h) for field, (x, y, _, h) in rows}
    return [(field, widened.get(field, box)) for field, box in areas]


def corrected_areas(
    page: dict,
    gray: np.ndarray,
    labelled: list[tuple[str, Box]],
    added: list[tuple[str, Box]],
    pitch: float | None,
    templates: dict[int, TableTemplate],
) -> tuple[list[tuple[str, Box]], list[tuple[str, Box]]]:
    """The page's areas, and the rows past the list among them, on the page as it is labelled. A count page gets the
    `E.<list>` rows left out of the 510b. A list page loses the detectors' rows past the list with no printed number,
    gains the unlabelled rows of its tables and the template's whole tables where their numbers are printed (given a
    pitch, and unless it forbids labelling past the list), and has its tables moved, narrowed, cut, filled and aligned
    to their printed lines and borders, except those drawn by hand.

    `past_list` is the rows the detector found and numbered past the list; the rows added count off it all, as they
    lie where it would have them ignored."""
    if not labelled:
        return labelled, added
    if PageContent(page["content"]) not in LIST_CONTENTS:
        if page["source"] == "hand":
            return labelled + empty_count_rows(gray, labelled), added
        return count_page_areas(gray, labelled, page["content"], page["model"]), added
    reference = median_contrast(gray, labelled, "left")
    past_list = printed_rows(gray, added, reference)
    # A row height is no pitch: the first row under a header is short.
    if (step := pitch or own_pitch(labelled + past_list)) and page.get("label_past_list", True):
        # Without detector rows past the list, a row fitted below a table snaps onto its bottom border or subtotal.
        if labels_past_list(page):
            past_list += printed_rows(gray, unlabelled_table_rows(gray, labelled + past_list, step), reference)
        if page["source"] != "hand":
            past_list += border_filled_rows(gray, labelled + past_list, step, reference)
        past_list += missing_table_rows(gray, labelled + past_list, templates, step, reference)
    areas = labelled + past_list
    if page["source"] != "hand":
        areas = line_aligned_tables(gray, tables_at_first_top(areas), {field for field, _ in labelled})
        areas = widened_tables(narrowed_tables(gray, areas), templates)
        areas = border_aligned_tables(gray, areas)
        areas = edge_aligned_tables(gray, areas, {field for field, _ in labelled})
    fields = {field for field, _ in past_list}
    return areas, [(field, box) for field, box in areas if field in fields]
