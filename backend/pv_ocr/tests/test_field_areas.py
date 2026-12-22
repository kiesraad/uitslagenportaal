from unittest import mock

import numpy as np
import pytest

from pv_ocr.utils.detected_field import Field
from pv_ocr.utils.field_areas import (
    CANDIDATES_PER_TABLE,
    ListPageTables,
    UnevenColumn,
    check_column,
    count_names,
    list_tables,
    list_total,
    multi_row_table_count,
    number_tables,
    split_columns,
    table_count,
    table_ranges,
)
from pv_ocr.utils.vote_tables import CountFieldDetector, Line

WIDTH = 2481
HEIGHT = 80
PITCH = 90


def list_column(x: float, rows: int = 8, top: float = 300, width: float = 300) -> list[Field]:
    """Candidate boxes whose left edge is at x."""
    return [Field("list", (x, top + i * PITCH, width, HEIGHT), 0.9) for i in range(rows)]


def count_column(edge: float, rows: int = 8) -> list[Field]:
    """Count boxes whose right edge is at `edge`; widths alternate."""
    fields = []
    for i in range(rows):
        width = 300 + 40 * (i % 2)
        y = 300 + i * PITCH
        fields.append(Field("count", (edge - width, y, width, HEIGHT), 0.9))
    return fields


def boxes_of(fields: list[Field]) -> list[tuple]:
    return [field.box for field in fields]


def test_split_columns_gives_no_columns_without_boxes():
    assert split_columns([]) == []


def test_split_columns_groups_boxes_by_table_and_orders_each_from_top_to_bottom():
    left = boxes_of(list_column(200, rows=3))
    right = boxes_of(list_column(1400, rows=3))
    boxes = [right[1], left[2], right[0], left[0], right[2], left[1]]

    assert split_columns(boxes) == [[3, 5, 1], [2, 0, 4]]


def test_check_column_accepts_an_even_column():
    boxes = boxes_of(list_column(200))

    check_column(boxes, list(range(len(boxes))), PITCH)


def test_check_column_rejects_a_missing_row():
    boxes = boxes_of(list_column(200))
    del boxes[3]

    with pytest.raises(UnevenColumn, match="row missing"):
        check_column(boxes, list(range(len(boxes))), PITCH)


def test_check_column_rejects_a_box_between_rows():
    boxes = boxes_of(list_column(200))
    boxes.insert(3, (200, boxes[2][1] + 20, 300, HEIGHT))

    with pytest.raises(UnevenColumn, match="between the rows"):
        check_column(boxes, list(range(len(boxes))), PITCH)


def test_check_column_rejects_differing_widths():
    boxes = boxes_of(list_column(200))
    x, y, _, h = boxes[4]
    boxes[4] = (x, y, 340, h)

    with pytest.raises(UnevenColumn, match="widths"):
        check_column(boxes, list(range(len(boxes))), PITCH)


def test_list_tables_numbers_the_left_and_right_table():
    fields = list_column(200) + list_column(1500)

    tables = list_tables(fields, WIDTH)

    assert [column for column, _ in tables] == [0, 1]
    assert all(len(rows) == 8 for _, rows in tables)
    assert tables[0][1][0][1] == 300


def test_list_tables_takes_a_lone_table_at_the_right_as_the_right_table():
    assert [column for column, _ in list_tables(list_column(1500), WIDTH)] == [1]


def test_list_tables_drops_a_table_that_misses_a_row():
    short = list_column(200)
    del short[3]

    tables = list_tables(short + list_column(1500), WIDTH)

    assert [column for column, _ in tables] == [1]


def test_list_tables_drops_the_table_starting_lower_than_the_one_beside_it():
    tables = list_tables(list_column(200) + list_column(1500, rows=5, top=300 + 3 * PITCH), WIDTH)

    assert [column for column, _ in tables] == [0]


def test_list_tables_ignores_count_boxes():
    assert list_tables(count_column(1500), WIDTH) == []


def table(column: int, rows: int = CANDIDATES_PER_TABLE) -> tuple[int, list[tuple]]:
    return column, boxes_of(list_column(200 + 1300 * column, rows=rows))


@pytest.mark.parametrize("first_table", [0, 2])
def test_number_tables_numbers_both_columns_on_from_the_first_table(first_table):
    left, right = table(0), table(1)

    numbered = number_tables([left, right], first_table)

    first = first_table * CANDIDATES_PER_TABLE + 1
    assert [number for number, _ in numbered] == list(range(first, first + 2 * CANDIDATES_PER_TABLE))
    assert [box for _, box in numbered] == left[1] + right[1]


def test_number_tables_does_not_number_a_row_after_the_last_candidate_of_a_table():
    column, rows = table(0, rows=CANDIDATES_PER_TABLE + 1)

    numbered = number_tables([(column, rows)], 0)

    assert [box for _, box in numbered] == rows[:CANDIDATES_PER_TABLE]


def test_number_tables_is_none_for_two_tables_in_one_column():
    assert number_tables([table(0), table(0)], 0) is None


def test_number_tables_numbers_a_lone_right_table_as_the_second():
    numbered = number_tables([table(1, rows=3)], 0)

    assert [number for number, _ in numbered] == [26, 27, 28]


@pytest.mark.parametrize(
    "columns, count",
    [([], 0), ([0], 1), ([1], 2), ([0, 1], 2)],
    ids=["empty", "left only", "right only", "both"],
)
def test_table_count_counts_up_to_the_rightmost_table(columns, count):
    assert table_count([table(column, rows=1) for column in columns]) == count


@pytest.mark.parametrize(
    "tables, count",
    [([table(0), table(1, rows=1)], 1), ([table(0), table(1)], 2), ([], 0)],
    ids=["stray one-row right table", "two full tables", "empty"],
)
def test_multi_row_table_count_counts_the_tables_of_more_than_one_row(tables, count):
    assert multi_row_table_count(tables) == count


def test_table_ranges_continues_at_candidate_26_after_a_page_with_a_stray_one_row_table():
    second = [table(0)]
    pages = [ListPageTables("N", 1, multi_row_table_count(tables)) for tables in ([table(0), table(1, rows=1)], second)]

    ranges = table_ranges(pages)

    assert ranges == [range(0, 1), range(1, 2)]
    assert number_tables(second, ranges[1].start)[0][0] == 26


def test_table_ranges_keeps_the_next_page_in_step_when_a_table_was_missed():
    pages = [ListPageTables("N", 1, 1), ListPageTables("N", 1, 2)]

    assert table_ranges(pages) == [range(0, 2), range(2, 4)]


def test_table_ranges_advances_one_table_per_page_for_a_single_table_model():
    pages = [ListPageTables("N", 1, 1)] * 3

    assert table_ranges(pages) == [range(0, 1), range(1, 2), range(2, 3)]


def test_table_ranges_carries_on_each_list_separately():
    pages = [ListPageTables("N", number, 2) for number in (1, 2, 1, 2)]

    assert table_ranges(pages) == [range(0, 2), range(0, 2), range(2, 4), range(2, 4)]


def test_table_ranges_counts_an_attached_original_by_its_own_model():
    pages = [ListPageTables(model, 1, tables) for model, tables in (("N", 2), ("O", 1), ("N", 1), ("O", 1))]

    assert table_ranges(pages) == [range(0, 2), range(0, 1), range(2, 4), range(1, 2)]


def test_table_ranges_starts_a_list_over_when_told_to():
    pages = [ListPageTables("N", 1, 2)] * 4

    def starts_over(page: int, first: int) -> bool:
        return page == 2 and first == 4

    assert table_ranges(pages, starts_over) == [range(0, 2), range(2, 4), range(0, 2), range(2, 4)]


INNER_BOX = (388, 905, 193, 83)
OUTER_BOX = (284, 895, 295, 113)
"""Two detections of one count, the inner one almost wholly inside the outer one."""

DOUBLE_BOX_SCORES = pytest.mark.parametrize(
    "inner_score, outer_score, kept",
    [(0.69, 1.0, OUTER_BOX), (1.0, 0.69, INNER_BOX), (0.9, 0.9, INNER_BOX)],
    ids=["outer scores higher", "inner scores higher", "same score, inner first"],
)


def double_box(inner_score: float, outer_score: float) -> list[Field]:
    return [Field("count", INNER_BOX, inner_score), Field("count", OUTER_BOX, outer_score)]


def test_list_total_is_none_without_a_count_box():
    assert list_total(list_column(200, rows=2)) is None


def test_list_total_is_the_one_count_box():
    total = Field("count", (1500, 1200, 300, HEIGHT), 0.9)

    assert list_total([*list_column(200, rows=2), total]) == total.box


def test_list_total_is_none_with_several_count_boxes():
    assert list_total(count_column(1500, rows=2)) is None


@DOUBLE_BOX_SCORES
def test_list_total_takes_the_higher_scoring_of_two_boxes_around_one_count(inner_score, outer_score, kept):
    assert list_total(double_box(inner_score, outer_score)) == kept


GRAY = np.full((10, 10), 255, np.uint8)


def count_box(top: int) -> Field:
    return Field("count", (1000, top, 200, 60), 0.9)


def line_at(top: int) -> Line:
    return Line(top, 40, 1300, None)


def named(fields: list[Field], lines: list[tuple[str, Line]]) -> list[tuple[str, tuple]]:
    with mock.patch.object(CountFieldDetector, "description_lines", return_value=lines):
        return count_names(GRAY, fields)


@DOUBLE_BOX_SCORES
def test_count_names_keeps_the_higher_scoring_of_two_boxes_around_one_count(inner_score, outer_score, kept):
    below = Field("count", (286, 1139, 294, 112), 1.0)
    lines = [("I", Line(940, 27, 1300, None)), ("J", Line(1183, 26, 1300, None))]

    assert named([*double_box(inner_score, outer_score), below], lines) == [("I", kept), ("J", below.box)]


def test_count_names_keeps_boxes_of_adjacent_rows_that_overlap_slightly():
    fields = [count_box(100), count_box(150)]
    lines = [("A", line_at(110)), ("B", line_at(160))]

    assert named(fields, lines) == [("A", fields[0].box), ("B", fields[1].box)]


def test_count_names_names_a_box_with_two_lines_of_one_description_once():
    fields = [Field("count", (331, 677, 204, 87), 1.0), Field("count", (331, 920, 204, 87), 1.0)]
    lines = [("I", Line(672, 96, 1300, None)), ("I", Line(712, 28, 1300, None)), ("J", Line(957, 26, 1300, None))]

    assert named(fields, lines) == [("I", fields[0].box), ("J", fields[1].box)]


def test_count_names_goes_by_the_line_nearest_the_middle_of_the_box():
    fields = [count_box(100), count_box(150)]
    # The second A also lies in the box below, which its first line does not.
    lines = [("A", line_at(110)), ("A", line_at(135)), ("B", line_at(170))]

    assert named(fields, lines) == [("A", fields[0].box)]


def test_count_names_names_each_box_by_the_description_at_its_row():
    fields = [count_box(100), count_box(200), count_box(300)]
    lines = [("A", line_at(110)), ("B", line_at(210)), ("C", line_at(310))]

    assert named(fields, lines) == [("A", fields[0].box), ("B", fields[1].box), ("C", fields[2].box)]


def test_count_names_leaves_out_a_box_without_a_description():
    fields = [count_box(100), count_box(200), count_box(300)]
    lines = [("A", line_at(110)), ("C", line_at(310))]

    assert [name for name, _ in named(fields, lines)] == ["A", "C"]


def test_count_names_leaves_out_a_box_with_two_descriptions():
    fields = [count_box(100), count_box(200), count_box(300)]
    lines = [("A", line_at(110)), ("B", line_at(200)), ("C", line_at(220)), ("D", line_at(310))]

    assert [name for name, _ in named(fields, lines)] == ["A", "D"]


def test_count_names_leaves_out_a_description_in_two_overlapping_boxes():
    fields = [count_box(100), count_box(150), count_box(300)]
    lines = [("A", line_at(135)), ("B", line_at(310))]

    assert [name for name, _ in named(fields, lines)] == ["B"]


def test_count_names_ignores_list_boxes():
    lines = [("A", line_at(110))]

    assert named([Field("list", (1000, 100, 200, 60), 0.9)], lines) == []


def test_count_names_leaves_out_a_description_read_out_of_order():
    fields = [count_box(100), count_box(200), count_box(300), count_box(400)]
    lines = [("A", line_at(110)), ("C", line_at(210)), ("D", line_at(310)), ("B", line_at(410))]

    assert [name for name, _ in named(fields, lines)] == ["A", "C", "D"]


def test_count_names_keeps_every_box_in_printed_order():
    printed = ["E.1", "E.2", "E.10", "E", "F", "G", "H", "I", "J"]
    fields = [count_box(100 * row) for row in range(1, len(printed) + 1)]
    lines = [(name, line_at(field.box[1] + 10)) for name, field in zip(printed, fields)]
    # `description_lines` gives them by field name, not by position.
    lines.sort()

    assert named(fields, lines) == [(name, field.box) for name, field in zip(printed, fields)]
