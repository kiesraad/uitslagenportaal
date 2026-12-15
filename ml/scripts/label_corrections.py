"""Corrections to the areas the field detector is labelled with: printed rows and tables the detectors missed."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from itertools import pairwise
from pathlib import PurePosixPath
from typing import NamedTuple

import numpy as np

from pv_ocr.utils.ocr import DPI
from pv_ocr.utils.pv_toc import LIST_CONTENTS, PageContent
from pv_ocr.utils.vote_tables import BLACK, Box, runs
from scripts.extract_crops import CANDIDATES_PER_TABLE, PRINTED_ORIGINALS_MODELS, candidate_table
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
"""How far a row's border may lie from the page's median shift before the median is used: skew moves it a few pixels."""
DIGIT_BOXES = {"admitted-voters": (4,), "votes-cast": (4, 5), "differences": (3, 4)}
"""How many digit boxes the printed grid of a count may have, by page content: templates print one more for some."""
DIGIT_BOX_WIDTH_RANGE = (50, 80)
"""The `(low, high)` width in pixels of a digit box: it follows the scan's scale."""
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


def fitted_tops(
    gray: np.ndarray, x: float, width: float, start: float, pitch: float, height: float, count: int
) -> tuple[list[float], float]:
    """The tops of `count` rows from `start` at about `pitch`, fitted to the horizontal lines in the strip from `x` over
    `width`, and the pitch fitted: the pitch factor and shift of all rows that put most tops on a strong vertical
    gradient of the strip's row-mean grey level."""
    inset = round(LINE_STRIP_INSET_SHARE * width)
    strip = gray[:, max(round(x) + inset, 0) : max(round(x + width) - inset, 0)]
    if strip.size == 0:
        return [start + i * pitch for i in range(count)], pitch
    gradient = np.abs(np.convolve(strip.mean(axis=1), [1, 0, -1], mode="same"))
    # A line may lie a pixel off the row top.
    edge = np.maximum.reduce([np.roll(gradient, shift) for shift in (-1, 0, 1)])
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
    the same row tops refined to the row lines in its own column."""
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
        rows = [
            (
                f"{list_name}-{table * CANDIDATES_PER_TABLE + 1 + i}",
                (left, round(top), round(template.width), row_height),
            )
            for i, top in enumerate(tops)
            if top + row_height <= bottom
        ]
        tables[table] = printed_rows(gray, rows, reference)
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


def right_border(gray: np.ndarray, rows: list[Box], expected: float, width: float) -> int:
    """The x of the table's right border: of the clear vertical edges in the column-mean grey level over the rows,
    within MAX_EDGE_SHIFT_SHARE of the width from `expected`, the one nearest to it; `expected` without one."""
    first = max(round(expected - MAX_EDGE_SHIFT_SHARE * width), 1)
    last = min(round(expected + MAX_EDGE_SHIFT_SHARE * width), gray.shape[1] - 2)
    top, bottom = min(y for _, y, _, _ in rows), max(y + h for _, y, _, h in rows)
    band = gray[max(top, 0) : bottom, first - 1 : last + 2]
    if band.shape[0] == 0 or band.shape[1] < 3:
        return round(expected)
    columns = band.mean(axis=0)
    gradient = np.abs(columns[2:] - columns[:-2])  # at x = first + index
    edges = np.flatnonzero(gradient >= max(MIN_EDGE_PROMINENCE * float(np.median(gradient)), MIN_EDGE_GRADIENT))
    if not len(edges):
        return round(expected)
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
        right = right_border(gray, boxes, float(np.median([x for x, _, _, _ in boxes])) + first, first)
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


def border_shifts(gray: np.ndarray, areas: list[tuple[str, Box]]) -> list[int]:
    """How far each area's right side moves to the left border of the grey label cell beside it, found per row so that
    it follows the skew of a page that is not deskewed. A row that finds none, or one over MAX_BORDER_DEVIATION_PIXELS
    from the median, takes the median; no area moves unless half of the rows agree with the median."""
    width = float(np.median([w for _, (_, _, w, _) in areas]))
    reach, limit = round(CELL_REACH_SHARE * width), round(MAX_BORDER_SHIFT_SHARE * width)
    shifts = []
    for _, (x, y, w, h) in areas:
        profile = np.percentile(gray[y + h // 4 : y + h - h // 4], BRIGHT_ROW_PERCENTILE, axis=0).astype(np.float32)
        border = cell_border(profile, x + w - limit, x + w + limit, reach)
        shifts.append(None if border is None else border - (x + w))
    found = [shift for shift in shifts if shift is not None]
    median = round(float(np.median(found))) if found else 0
    agreeing = [shift for shift in found if abs(shift - median) <= MAX_BORDER_DEVIATION_PIXELS]
    if len(agreeing) * 2 < len(areas):
        return [0] * len(areas)
    return [s if s is not None and abs(s - median) <= MAX_BORDER_DEVIATION_PIXELS else median for s in shifts]


def line_contrast(gray: np.ndarray, y: int, h: int, first: int, last: int) -> np.ndarray:
    """For each x from `first` to `last`, how much darker the column-mean grey level over the middle of the row is than
    the columns LINE_GAP_PIXELS to LINE_MARGIN_PIXELS pixels to either side: a thin grid line stands out, a handwritten
    stroke hardly."""
    margin = LINE_MARGIN_PIXELS
    column = gray[y + h // 8 : y + h - h // 8, first - margin : last + margin + 1].mean(axis=0)
    around = sum(np.roll(column, side * k) for k in range(LINE_GAP_PIXELS, margin + 1) for side in (-1, 1)) / (
        2 * (margin - LINE_GAP_PIXELS + 1)
    )
    jitter = range(-LINE_JITTER_PIXELS, LINE_JITTER_PIXELS + 1)
    return (around - np.minimum.reduce([np.roll(column, side) for side in jitter]))[margin:-margin]


def line_contrasts(gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], reach: int) -> list[np.ndarray]:
    """The line contrast of each row from `reach` pixels left of its right border to the border, at most
    LINE_JITTER_PIXELS off, indexed by x minus that start."""
    jitter = range(-LINE_JITTER_PIXELS, LINE_JITTER_PIXELS + 1)
    return [
        np.maximum.reduce([np.roll(c, shift) for shift in jitter])
        for c in (line_contrast(gray, y, h, right - reach, right) for (_, (_, y, _, h)), right in zip(areas, rights))
    ]


def digit_box_width(gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], boxes: int) -> int | None:
    """The width in pixels of the digit boxes of the printed grid left of the rows' right borders: the width at which
    the grid's `boxes` lines stand out most, the weakest row counting so that handwriting over a line does not. None
    unless the outer line and all but one of the others reach MIN_LINE_CONTRAST."""
    low, high = DIGIT_BOX_WIDTH_RANGE
    reach = boxes * high + 2 * LINE_JITTER_PIXELS
    if min(rights) - reach < LINE_MARGIN_PIXELS or max(rights) + LINE_MARGIN_PIXELS >= gray.shape[1]:
        return None
    contrasts = line_contrasts(gray, areas, rights, reach)
    best, best_strength = None, 0.0
    for width in range(low, high + 1):
        lines = np.min([[c[reach - k * width] for k in range(1, boxes + 1)] for c in contrasts], axis=0)
        present = lines >= MIN_LINE_CONTRAST
        if present[-1] and present.sum() >= boxes - 1 and lines.sum() > best_strength:
            best, best_strength = width, float(lines.sum())
    return best


def digit_boxes(
    gray: np.ndarray, areas: list[tuple[str, Box]], rights: list[int], counts: tuple[int, ...]
) -> tuple[int, int] | None:
    """The number of digit boxes and the width of each of the grid of a count page, one of `counts`. The width comes
    from the fewest. A line one box further left, looked for up to MAX_EXTRA_LINE_OFFSET_PIXELS from where the
    width puts it, that shows in every row adds a box; one clearly absent keeps the count; in between the grid is not
    known. None where no grid is found."""
    width = digit_box_width(gray, areas, rights, counts[0])
    if width is None:
        return None
    if len(counts) == 1:
        return counts[0], width
    offset = MAX_EXTRA_LINE_OFFSET_PIXELS
    reach = counts[1] * width + offset + LINE_JITTER_PIXELS
    if min(rights) - reach < LINE_MARGIN_PIXELS:
        return None
    at = reach - counts[1] * width
    extra = [c[at - offset : at + offset + 1].max() for c in line_contrasts(gray, areas, rights, reach)]
    if min(extra) >= MIN_LINE_CONTRAST:
        return counts[1], width
    return (counts[0], width) if np.median(extra) < MAX_ABSENT_LINE_CONTRAST else None


def gridded_count_areas(
    gray: np.ndarray, areas: list[tuple[str, Box]], content: str, model: str
) -> list[tuple[str, Box]]:
    """The count areas of a page with their right side at the grey label cell's border and, where the printed digit
    grid and its number of boxes are known, their left side at its outer line: the detectors put the box a fixed
    distance left of the label, so it can end off the grid on either side. An area keeps its left side otherwise. A
    model that prints the originals left of the grid keeps the fewest boxes, as their grid's line looks like one
    more."""
    if not areas or content not in DIGIT_BOXES:
        return areas
    shifts = border_shifts(gray, areas)
    rights = [x + w + shift for (_, (x, _, w, _)), shift in zip(areas, shifts)]
    counts = DIGIT_BOXES[content][:1] if model in PRINTED_ORIGINALS_MODELS else DIGIT_BOXES[content]
    grid = digit_boxes(gray, areas, rights, counts)
    lefts = [x if grid is None else right - grid[0] * grid[1] for (_, (x, _, _, _)), right in zip(areas, rights)]
    return [(field, (left, y, right - left, h)) for (field, (_, y, _, h)), left, right in zip(areas, lefts, rights)]


def total_on_black_box(gray: np.ndarray, areas: list[tuple[str, Box]]) -> list[tuple[str, Box]]:
    """The areas with the total `E` put on the black label box beside it, as the detectors place it off its row by up to
    half the row, up or down. An `E` with no black box of about its height beside it stays."""
    fitted = []
    for field, (x, y, w, h) in areas:
        strip = gray[:, x + w + CELL_GAP_PIXELS : x + w + CELL_GAP_PIXELS + LABEL_STRIP_PIXELS]
        if field == "E" and strip.size:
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
    """The page's areas, and the rows past the list among them, on the page as it is labelled. On a count page the
    `E.<list>` rows left out of the 510b are added. On a list page the detectors' rows past the list with no printed
    number are dropped; the unlabelled rows of a table, if the detectors found rows past the list, and whole tables the
    template prints are added where their numbers are printed, if the page gives a pitch and does not forbid labelling
    past the list; and the tables the
    detectors made wider than the first are narrowed, except those drawn by hand. `past_list` is the rows the detector
    found and numbered past the list; the rows added count off it all, as they lie where it would have them
    ignored."""
    if not labelled:
        return labelled, added
    if PageContent(page["content"]) not in LIST_CONTENTS:
        fitted = (
            labelled
            if page["source"] == "hand"
            else total_on_black_box(gray, gridded_count_areas(gray, labelled, page["content"], page["model"]))
        )
        return fitted + empty_count_rows(gray, fitted), added
    reference = median_contrast(gray, labelled, "left")
    past_list = printed_rows(gray, added, reference)
    # A row height is no pitch: the first row under a header is short.
    if (step := pitch or own_pitch(labelled + past_list)) and page.get("label_past_list", True):
        # Without detector rows past the list, a row fitted below a table snaps onto its bottom border or subtotal.
        if labels_past_list(page):
            past_list += printed_rows(gray, unlabelled_table_rows(gray, labelled + past_list, step), reference)
        past_list += missing_table_rows(gray, labelled + past_list, templates, step, reference)
    areas = labelled + past_list
    if page["source"] != "hand":
        areas = widened_tables(narrowed_tables(gray, tables_at_first_top(areas)), templates)
    fields = {field for field, _ in past_list}
    return areas, [(field, box) for field, box in areas if field in fields]
