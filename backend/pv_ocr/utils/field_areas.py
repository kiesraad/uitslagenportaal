"""Turn the fields the field detector finds on a PV page into named vote areas.

Each area is named from the page alone: a candidate's by the position of its row and table, a count's by its printed
description. Whether a page holds the fields its 510b expects is for the caller to check."""

from collections.abc import Callable, Hashable
from itertools import pairwise
from typing import NamedTuple

import numpy as np

from pv_ocr.utils.detected_field import Field
from pv_ocr.utils.vote_tables import Box, CountFieldDetector, Line, in_order

CANDIDATES_PER_TABLE = 25
RIGHT_TABLE_SHARE = 0.6
"""From this share of the page width on, a table is the right-hand one, which holds the next 25 candidates."""
MIN_COLUMN_GAP_ROWS = 2
"""How many row heights apart the left edges of two boxes must lie for them to be in different tables."""
MAX_WIDTH_DEVIATION_SHARE = 0.2
"""How much the widths in a column may differ, as a share of the median box height."""
MIN_STEP_PITCHES = 0.5
"""How many pitches the step between consecutive boxes of a column must be, or one of them is not a row."""
MAX_STEP_PITCHES = 1.5
"""How many pitches the step between consecutive boxes of a column may be before a row is taken as missing."""
MAX_ALIGNMENT_PITCHES = 0.5
"""How far the first row of a table may lie from the row beside it in the table next to it, in pitches."""
MAX_COUNT_OVERLAP_SHARE = 0.5
"""How much of the smaller of two count boxes may lie in the other before they are taken to hold the same count."""
COUNT_DETECTOR = CountFieldDetector()
"""Reads the descriptions that name the count boxes; `extract_crops --areas rules` places the counts with it too."""


class UnevenColumn(Exception):
    """A column of boxes misses a row, has a box between its rows, or boxes of different widths."""


def split_columns(boxes: list[Box]) -> list[list[int]]:
    """The indices of the boxes by table, left to right, each from top to bottom."""
    if not boxes:
        return []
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
    """Raise `UnevenColumn` when the widths in the column differ, a row looks missing or a box is not a row, as each of
    them would shift the numbers below it."""
    widths = [boxes[i][2] for i in column]
    height = float(np.median([boxes[i][3] for i in column]))
    if max(widths) - min(widths) > MAX_WIDTH_DEVIATION_SHARE * height:
        raise UnevenColumn(
            f"widths {min(widths):.0f} to {max(widths):.0f} in the column at x={boxes[column[0]][0]:.0f}"
        )
    if any(step > MAX_STEP_PITCHES * pitch for step in column_steps(boxes, column)):
        raise UnevenColumn(f"a row missing in the column at x={boxes[column[0]][0]:.0f}")
    if any(step < MIN_STEP_PITCHES * pitch for step in column_steps(boxes, column)):
        raise UnevenColumn(f"a box between the rows of the column at x={boxes[column[0]][0]:.0f}")


def list_tables(fields: list[Field], width: int) -> list[tuple[int, list[Box]]]:
    """The candidate tables on a list page, each as its column (0 left, 1 right) and its rows top to bottom. A table
    that misses a row, or whose first row is not level with the table beside it, is left out, as its rows would be
    numbered wrong."""
    boxes = [field.box for field in fields if field.kind == "list"]
    columns = split_columns(boxes)
    page_steps = [step for column in columns for step in column_steps(boxes, column)]
    page_pitch = float(np.median(page_steps)) if page_steps else 0.0
    tables = []
    for column in columns:
        steps = column_steps(boxes, column)
        column_pitch = float(np.median(steps)) if steps else page_pitch
        try:
            check_column(boxes, column, column_pitch)
        except UnevenColumn:
            continue
        tables.append((int(boxes[column[0]][0] > RIGHT_TABLE_SHARE * width), [boxes[i] for i in column], column_pitch))
    if len(tables) == 2 and tables[0][0] != tables[1][0]:
        (_, left, left_pitch), (_, right, right_pitch) = tables
        # The table starting lower missed its first row.
        if abs(left[0][1] - right[0][1]) > MAX_ALIGNMENT_PITCHES * min(left_pitch, right_pitch):
            tables = [min(tables, key=lambda table: table[1][0][1])]
    return [(column, rows) for column, rows, _ in tables]


def number_tables(tables: list[tuple[int, list[Box]]], first_table: int) -> list[tuple[int, Box]] | None:
    """The candidate number and box of each row of a list page's tables, given as (column, rows), the left column being
    table `first_table` of the list; None when two tables are in one column, which would give their rows the same
    numbers."""
    columns = [column for column, _ in tables]
    if len(set(columns)) < len(columns):
        return None
    # A subtotal row can be taken for a 26th.
    return [
        ((first_table + column) * CANDIDATES_PER_TABLE + row, box)
        for column, rows in tables
        for row, box in enumerate(rows[:CANDIDATES_PER_TABLE], 1)
    ]


def table_count(tables: list[tuple[int, list[Box]]]) -> int:
    """The tables a list page holds as far as found: up to its rightmost column with a table."""
    return max((column for column, _ in tables), default=-1) + 1


def multi_row_table_count(tables: list[tuple[int, list[Box]]]) -> int:
    """`table_count` without tables of one row, so a stray box does not add a table to every page of the PV.

    A real one-row right table counts as none too: candidate 26 of a 26-candidate list where no list is longer."""
    return table_count([(column, rows) for column, rows in tables if len(rows) > 1])


class ListPageTables(NamedTuple):
    """A list page, as far as numbering its tables goes."""

    model: Hashable  # pages of one model share a layout
    list_number: int
    tables: int  # found on it, as `multi_row_table_count` gives


def table_ranges(
    pages: list[ListPageTables], starts_over: Callable[[int, int], bool] = lambda page, first: False
) -> list[range]:
    """The tables of its list each page holds, in order of the pages: a list carries on over its pages, and every page
    of a model holds as many tables as the most found on any of them, so a page where a table was missed keeps the
    pages after it in step. `starts_over(page, first)` says whether the page at that index starts its list over,
    rather than carrying on from table `first`, as where a PV holds a list twice."""
    most = {}
    for page in pages:
        most[page.model] = max(most.get(page.model, 0), page.tables)
    next_tables, ranges = {}, []
    for index, page in enumerate(pages):
        key = (page.model, page.list_number)
        first = next_tables.get(key, 0)
        if starts_over(index, first):
            first = 0
        ranges.append(range(first, first + most[page.model]))
        next_tables[key] = ranges[-1].stop
    return ranges


def overlap_share(first: Box, second: Box) -> float:
    """The area two boxes have in common, as a share of the smaller box's area."""
    x, y, w, h = first
    other_x, other_y, other_w, other_h = second
    common_width = max(0, min(x + w, other_x + other_w) - max(x, other_x))
    common_height = max(0, min(y + h, other_y + other_h) - max(y, other_y))
    return common_width * common_height / min(w * h, other_w * other_h)


def distinct_count_boxes(fields: list[Field]) -> list[Box]:
    """The `count` boxes, leaving out each that mostly overlaps one with a higher score, or an earlier one with the
    same score: the detector can box one count twice, around its digits and around its whole cell."""
    counts = [field for field in fields if field.kind == "count"]
    kept = []
    for index in sorted(range(len(counts)), key=lambda i: counts[i].score, reverse=True):
        if all(overlap_share(counts[index].box, counts[i].box) <= MAX_COUNT_OVERLAP_SHARE for i in kept):
            kept.append(index)
    return [counts[i].box for i in sorted(kept)]


def list_total(fields: list[Field]) -> Box | None:
    """The box of the list's total on a list page: its one distinct count box, if there is one."""
    totals = distinct_count_boxes(fields)
    return totals[0] if len(totals) == 1 else None


def printed_position(field: str) -> tuple[int, int]:
    """Where a count is printed among the others: A–D, E.1…E.n, E–H, then I and J."""
    if field.startswith("E."):
        return 1, int(field[2:])
    if field in "ABCD":
        return 0, ord(field)
    return (2 if field in "EFGH" else 3), ord(field)


def count_names(gray: np.ndarray, fields: list[Field]) -> list[tuple[str, Box]]:
    """The field and box of each distinct count box on a count page, in printed order, named by the description whose
    line has its vertical centre in the box's row. A box without a description, with different ones, or out of order is
    left out."""
    lines = COUNT_DETECTOR.description_lines(gray)
    boxes = distinct_count_boxes(fields)

    def centre(line: Line) -> float:
        return line.top + line.height / 2

    def inside(box: Box, line: Line) -> bool:
        return box[1] <= centre(line) < box[1] + box[3]

    named = {}
    for box in boxes:
        found = [(name, line) for name, line in lines if inside(box, line)]
        if len({name for name, _ in found}) != 1:
            continue
        # One description can be read at several heights.
        nearest = min(found, key=lambda item: abs(centre(item[1]) - (box[1] + box[3] / 2)))
        # A description read in two boxes, where they overlap, names neither.
        if sum(inside(other, nearest[1]) for other in boxes) == 1:
            named[nearest] = box
    order = sorted({name for name, _ in named}, key=printed_position)
    candidates = sorted(named, key=lambda item: (printed_position(item[0]), item[1].top))
    return [(name, named[name, line]) for name, line in in_order(candidates, order)]
