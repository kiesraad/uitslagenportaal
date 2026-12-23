from unittest import mock

import cv2
import numpy as np
import pytest

from pv_ocr.utils.vote_tables import (
    BorderedTableDetector,
    CountFieldDetector,
    GrayColumnDetector,
    Line,
    column_line,
    description_field,
    in_order,
    is_blank,
    main_column,
    on_grid,
    right_column,
    rotate,
    split_merged_rows,
)

# A4 at 300 dpi, as render_page gives it.
WIDTH, HEIGHT = 2481, 3508
ROW = 84


def blank_page() -> np.ndarray:
    return np.full((HEIGHT, WIDTH), 254, np.uint8)


def write(page: np.ndarray, text: str, x: int, y: int, colour: int = 0):
    cv2.putText(page, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 1.4, colour, 4)


def test_gray_column_detector_finds_a_row_per_printed_candidate_number():
    page = blank_page()
    left, top, width, rows = 900, 700, 100, 12
    page[top : top + rows * ROW, left : left + width] = 180
    for row in range(rows):
        write(page, str(row + 1), left + 20, top + row * ROW + 60)
    # The table's thin right border.
    page[top : top + rows * ROW, left + width + 220 : left + width + 223] = 150

    tables = GrayColumnDetector().detect(page).tables

    assert len(tables) == 1
    assert len(tables[0]) == rows
    x, y, w, _ = tables[0][0]
    assert x == left + width
    assert w == pytest.approx(220, abs=4)
    assert y == pytest.approx(top, abs=2)


def test_gray_column_detector_takes_rows_between_numbers_past_a_taller_row_and_faint_numbers():
    """Row 5 holds a name on two lines; numbers 17, 22 and 24 are printed too faint to find."""
    page = blank_page()
    left, top, width = 900, 600, 100
    heights = [ROW] * 4 + [round(1.4 * ROW)] + [ROW] * 20
    tops = top + np.cumsum([0, *heights[:-1]])
    page[top : top + sum(heights), left : left + width] = 180
    for number, (y, height) in enumerate(zip(tops, heights), 1):
        write(page, str(number), left + 20, int(y + height / 2 + 15), 176 if number in (17, 22, 24) else 0)
    page[top : top + sum(heights), left + width + 220 : left + width + 223] = 150

    table = GrayColumnDetector().detect(page).tables[0]

    assert len(table) == 25
    assert [area[1] for area in table[5::5]] == pytest.approx([tops[5], tops[10], tops[15], tops[20]], abs=10)


def test_gray_column_detector_takes_no_rows_from_marks_further_apart_than_a_row():
    """Specks of a halftone column, four rows apart, with one missed between two of them."""
    page = blank_page()
    left, top, width = 900, 600, 100
    page[top : top + 2100, left : left + width] = 180
    for y in (700, 1022, 1702, 1954):
        page[y : y + 15, left + 30 : left + 70] = 0

    assert GrayColumnDetector().rows_from_numbers(page, (left, top, width, 2100)) is None


def test_gray_column_detector_takes_the_first_number_above_where_the_column_fades_out():
    """The light column shows only from the bottom of the first row, leaving number 1 above the band."""
    page = blank_page()
    left, top, width, rows = 900, 700, 100, 12
    page[top + ROW - 4 : top + rows * ROW, left : left + width] = 215
    for row in range(rows):
        write(page, str(row + 1), left + 20, top + row * ROW + 60)
    page[top : top + rows * ROW, left + width + 220 : left + width + 223] = 150

    table = GrayColumnDetector().detect(page).tables[0]

    assert len(table) == rows
    assert table[0][1] == pytest.approx(top, abs=12)
    assert table[1][1] == pytest.approx(top + ROW, abs=6)


def test_gray_column_detector_measures_a_column_through_the_white_in_its_numbers():
    """A straight light column whose two-digit numbers, from 10 on, show white between and inside their digits."""
    page = blank_page()
    left, top, width, rows = 900, 600, 90, 25
    page[top : top + rows * ROW, left : left + width] = 215
    for row in range(9, rows):
        y = top + row * ROW + 25
        page[y : y + 35, left + 40 : left + 44] = 250
        page[y : y + 35, left + 62 : left + 66] = 250
    detector = GrayColumnDetector()

    band = detector.anchors(page)[0]

    assert band[0] == pytest.approx(left, abs=2)
    assert band[2] == pytest.approx(width, abs=3)
    assert detector.skew(page, band) == pytest.approx(0, abs=0.05)


def test_gray_column_detector_straightens_a_table_skewed_more_than_a_short_anchor_may_be():
    """A column of 25 rows, over half the page high, skewed 2.5°."""
    page = blank_page()
    left, top, width, rows = 900, 700, 100, 25
    page[top : top + rows * ROW, left : left + width] = 180
    for row in range(rows):
        write(page, str(row + 1), left + 20, top + row * ROW + 60)
    page[top : top + rows * ROW, left + width + 220 : left + width + 223] = 150

    detection = GrayColumnDetector().detect(rotate(page, 2.5))

    assert detection.rotation == pytest.approx(-2.5, abs=0.05)
    assert detection.estimated == 0
    assert len(detection.tables[0]) == rows
    assert detection.tables[0][0][2] == pytest.approx(220, abs=6)


def test_gray_column_detector_takes_no_rows_from_runs_too_tall_for_numbers():
    page = blank_page()
    band = (900, 700, 100, 3 * ROW)
    page[700 : 700 + 3 * ROW, 900:1000] = 180
    # Halftone speckle merging the numbers into a short run and one half again as tall as the spacing.
    page[703:743, 920:960] = 120
    page[750:945, 920:960] = 120

    assert GrayColumnDetector().rows_from_numbers(page, band) is None


def test_gray_column_detector_takes_rows_from_separator_lines():
    page = blank_page()
    for i in range(1, 10):
        page[700 + i * ROW, 900:1300] = 200

    rows = GrayColumnDetector.rows_from_lines(page, 700, 700 + 10 * ROW, 900, 1300)

    assert rows == [700 + i * ROW for i in range(11)]


def test_gray_column_detector_takes_no_rows_taller_than_a_row_from_lines():
    """25 rows of which every fifth separator and half of the others are found: the fifths alone would give 5 rows,
    each taller than a row can be."""
    page = blank_page()
    for i in range(1, 25):
        if i % 5 == 0 or i % 2:
            page[700 + i * ROW, 900:1300] = 200

    rows = GrayColumnDetector.rows_from_lines(page, 700, 700 + 25 * ROW, 900, 1300)

    assert len(rows) == 26


def test_gray_column_detector_keeps_rows_a_line_apart_past_lines_written_across_them():
    """21 rows a line apart, with short pairs of lines written halfway two rows, which match a row count of 24 about
    as well as 21."""
    page = blank_page()
    for i in range(1, 21):
        page[700 + i * ROW, 900:1300] = 200
    for y in (700 + 12 * ROW + 42, 700 + 12 * ROW + 49, 700 + 18 * ROW + 42, 700 + 18 * ROW + 50):
        page[y, 900:1300] = 200

    rows = GrayColumnDetector.rows_from_lines(page, 700, 700 + 21 * ROW, 900, 1300)

    assert rows == [700 + i * ROW for i in range(22)]


def test_gray_column_detector_follows_the_lines_below_taller_rows_at_the_top():
    """Two rows of 100 and 23 of 84: an even split drifts a third of a row off the lines below them."""
    page = blank_page()
    lines = [700, 800, 900] + [900 + i * ROW for i in range(1, 24)]
    for y in lines[1:-1]:
        page[y, 900:1300] = 200

    rows = GrayColumnDetector.rows_from_lines(page, lines[0], lines[-1], 900, 1300)

    assert rows == lines


def test_gray_column_detector_takes_no_rows_from_lines_that_fit_no_spacing():
    page = blank_page()
    page[700 + 10 * ROW - 12, 900:1300] = 200

    rows = GrayColumnDetector.rows_from_lines(page, 700, 700 + 10 * ROW, 900, 1300)

    assert rows == [700, 700 + 10 * ROW]


def test_gray_column_detector_ignores_a_page_without_a_gray_column():
    page = blank_page()
    write(page, "Lijst 1", 200, 300)

    tables = GrayColumnDetector().detect(page).tables

    assert tables == []


def draw_bordered_table(page: np.ndarray, columns: list[int], top: int, rows: int):
    bottom = top + rows * ROW
    for x in columns:
        page[top:bottom, x : x + 3] = 0
    for y in range(top, bottom + 1, ROW):
        page[y : y + 3, columns[0] : columns[-1] + 3] = 0


def test_bordered_table_detector_takes_the_last_four_boxes_of_each_table():
    page = blank_page()
    # Name, number and four digit boxes; the second table holds fewer rows.
    draw_bordered_table(page, [150, 700, 780, 860, 940, 1020, 1100], 600, 25)
    draw_bordered_table(page, [1250, 1800, 1880, 1960, 2040, 2120, 2200], 600, 11)

    detection = BorderedTableDetector().detect(page)
    tables = detection.tables

    assert [len(table) for table in tables] == [25, 11]
    x, _, w, h = tables[0][0]
    assert x == pytest.approx(780, abs=2)
    assert w == pytest.approx(323, abs=3)
    assert h == pytest.approx(ROW, abs=3)
    assert tables[1][0][0] == pytest.approx(1880, abs=2)
    assert detection.estimated == 0


def test_bordered_table_detector_starts_the_boxes_after_a_thick_edge_of_the_number_column():
    """Boxes 120 wide, as Zandvoort prints them, after a number column ending in an edge 31 wide, which is the first
    box's left line."""
    page = blank_page()
    draw_bordered_table(page, [150, 700, 820, 940, 1060, 1180], 600, 20)
    page[600 : 600 + 20 * ROW, 672:703] = 120

    x, _, w, _ = BorderedTableDetector().detect(page).tables[0][0]

    assert x == pytest.approx(700, abs=4)
    assert x + w == pytest.approx(1183, abs=3)


def test_bordered_table_detector_keeps_a_line_broken_by_handwriting():
    page = blank_page()
    draw_bordered_table(page, [150, 700, 780, 860, 940, 1020, 1100], 600, 25)
    # More than a subtotal row apart, so the pieces stay separate lines.
    page[1300:1700, 860:863] = 254

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    assert tables[0][0][0] == pytest.approx(780, abs=2)


def test_bordered_table_detector_passes_over_handwriting_along_a_box_line():
    """A column of ones written against the border reads as a line 20 wide; counted as a box line, the boxes would
    take in the number column, which is about as wide."""
    page = blank_page()
    draw_bordered_table(page, [150, 700, 780, 844, 908, 972, 1036], 600, 25)
    page[600 : 600 + 25 * ROW, 703:780] = 200
    page[700 : 700 + 18 * ROW, 990:1010] = 60

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    x, _, w, _ = tables[0][0]
    assert x == pytest.approx(780, abs=2)
    assert x + w == pytest.approx(1039, abs=2)


def test_bordered_table_detector_keeps_box_lines_widened_by_handwriting():
    """Digits written against box lines widen them to the right, by up to half a box."""
    page = blank_page()
    draw_bordered_table(page, [150, 700, 780, 844, 908, 972, 1036], 600, 25)
    page[600 : 600 + 25 * ROW, 908:939] = 40
    page[600 : 600 + 25 * ROW, 844:859] = 40

    x, _, w, _ = BorderedTableDetector().detect(page).tables[0][0]

    assert x == pytest.approx(780, abs=2)
    assert x + w == pytest.approx(1039, abs=2)


def test_bordered_table_detector_keeps_digit_boxes_spaced_a_little_unevenly():
    """Boxes 68, 66, 61 and 75 wide, as a scan can stretch them."""
    page = blank_page()
    draw_bordered_table(page, [150, 700, 768, 834, 895, 970], 600, 25)

    x, _, w, _ = BorderedTableDetector().detect(page).tables[0][0]

    assert x == pytest.approx(700, abs=2)
    assert x + w == pytest.approx(973, abs=2)


def test_bordered_table_detector_keeps_a_row_with_a_dash_across_it():
    page = blank_page()
    draw_bordered_table(page, [150, 700, 780, 860, 940, 1020, 1100], 600, 25)
    # A dash for 0 across the digit boxes of row 17.
    page[600 + 16 * ROW + 40 : 600 + 16 * ROW + 44, 790:1095] = 0

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    assert tables[0][17][1] == pytest.approx(600 + 17 * ROW, abs=3)


def test_bordered_table_detector_passes_over_printed_original_boxes():
    page = blank_page()
    # Name, number, four boxes for the original count and four for the corrected one.
    draw_bordered_table(page, [150, 660, 780, 860, 940, 1020, 1100, 1130, 1210, 1290, 1370, 1450], 600, 25)

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    assert tables[0][0][0] == pytest.approx(1130, abs=2)


def test_bordered_table_detector_passes_over_narrower_original_boxes():
    page = blank_page()
    # Name, number, four narrow boxes for the original count and, a little further, four wide ones for the corrected.
    draw_bordered_table(page, [150, 600, 640, 680, 720, 760], 600, 25)
    draw_bordered_table(page, [810, 870, 930, 990, 1050], 600, 25)

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    assert tables[0][0][0] == pytest.approx(810, abs=2)


def test_bordered_table_detector_drops_the_subtotal_boxes_below_a_table():
    page = blank_page()
    draw_bordered_table(page, [150, 700, 780, 860, 940, 1020, 1100], 600, 25)
    draw_bordered_table(page, [150, 780, 860, 940, 1020, 1100], 600 + 26 * ROW, 1)

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]


def test_bordered_table_detector_keeps_a_left_table_close_to_the_next():
    page = blank_page()
    # The right table has no name column, only candidate numbers before its boxes.
    draw_bordered_table(page, [150, 700, 780, 860, 940, 1020, 1100], 600, 25)
    draw_bordered_table(page, [1300, 1380, 1460, 1540, 1620, 1700], 600, 25)

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25, 25]


@pytest.mark.parametrize("degrees", [0.5, -0.5])
def test_bordered_table_detector_measures_the_skew_next_to_a_gray_column(degrees):
    page = blank_page()
    # The candidate numbers in a gray column, whose right edge is the first line of the digit boxes.
    page[600 : 600 + 25 * ROW, 700:780] = 170
    draw_bordered_table(page, [150, 700, 780, 860, 940, 1020, 1100], 600, 25)
    page = rotate(page, degrees)
    detector = BorderedTableDetector()

    assert detector.skew(page, detector.anchors(page)[0]) == pytest.approx(degrees, abs=0.05)


def draw_dotted_lines(page: np.ndarray, xs: list[int], top: int, rows: int):
    for x in xs:
        for y in range(top, top + rows * ROW, 10):
            page[y : y + 3, x : x + 3] = 0


def tables_with_a_gap() -> np.ndarray:
    """Two tables of name, gray column and four digit boxes, the first box with only the column's edge on its left. A
    box-wide gap follows the left table, whose right border is lighter than the right table's left border and whose
    name column is narrower."""
    page = blank_page()
    for name, column, border in ((150, 700, 1020), (1080, 1680, 2000)):
        draw_bordered_table(page, [name, column, border], 600, 25)
        page[600 : 600 + 25 * ROW, column : column + 80] = 170
        draw_dotted_lines(page, [column + 140, column + 200, column + 260], 600, 25)
    page[600 : 600 + 25 * ROW, 1020:1023] = 120
    return page


def test_bordered_table_detector_ends_the_boxes_at_the_tables_own_border():
    tables = BorderedTableDetector().detect(tables_with_a_gap()).tables

    assert [len(table) for table in tables] == [25, 25]
    assert [(x, x + w) for x, _, w, _ in (table[0] for table in tables)] == [
        (pytest.approx(780, abs=2), pytest.approx(1023, abs=2)),
        (pytest.approx(1760, abs=2), pytest.approx(2003, abs=2)),
    ]


def test_bordered_table_detector_keeps_one_table_of_two_runs_on_the_same_boxes():
    """Two runs, ending at the next table's border and at a subtotal row's line, cover the same boxes once moved."""
    page = tables_with_a_gap()
    anchors = [(840, 600, 243, 25 * ROW), (840, 600, 263, 27 * ROW)]

    tables = BorderedTableDetector().vote_areas(page, anchors)

    assert len(tables) == 1
    assert tables[0][0][0][0] == pytest.approx(780, abs=2)


def test_bordered_table_detector_keeps_the_boxes_of_a_gray_column_at_another_height():
    page = tables_with_a_gap()
    detector = BorderedTableDetector()
    anchor = (840, 600, 243, 25 * ROW)
    # A gray column ending a box before the boxes, but below the table.
    band = (700, 600 + 30 * ROW, 80, 25 * ROW)

    assert detector.from_number_column(page, anchor, [band], detector.vertical_lines(page)) == anchor


def test_bordered_table_detector_keeps_boxes_right_after_the_gray_column():
    page = blank_page()
    draw_bordered_table(page, [150, 700, 1080], 600, 25)
    page[600 : 600 + 25 * ROW, 700:840] = 170
    draw_dotted_lines(page, [900, 960, 1020], 600, 25)

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    x, _, w, _ = tables[0][0]
    assert x == pytest.approx(840, abs=2)
    assert x + w == pytest.approx(1083, abs=2)


def test_bordered_table_detector_keeps_a_narrow_original_column_out_of_the_boxes():
    page = blank_page()
    draw_bordered_table(page, [150, 700, 1080], 600, 25)
    # The number column, then apart from it a gray column of the original count, too narrow to be found as a column.
    page[600 : 600 + 25 * ROW, 700:775] = 170
    page[600 : 600 + 25 * ROW, 785:840] = 200
    draw_dotted_lines(page, [840, 900, 960, 1020], 600, 25)

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    assert tables[0][0][0] == pytest.approx(840, abs=2)


def test_bordered_table_detector_ends_the_boxes_at_a_wider_column():
    page = blank_page()
    # Original and corrected boxes sharing a line, and the border of the next table further on.
    draw_bordered_table(page, [150, 660, 720, 780, 840, 900, 960, 1020, 1080, 1140, 1200], 600, 25)
    page[600 : 600 + 25 * ROW, 1300:1303] = 0

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    assert tables[0][0][0] == pytest.approx(960, abs=2)


@pytest.mark.parametrize(
    ("words", "field"),
    [
        (["Stempassen"], "A"),
        (["Totaal", "toegelaten", "kiezers", "(A+B)"], "D"),
        (["Totaal", "lijst", "12", "-", "CDA"], "E.12"),
        (["Totaal", "lijst", "l2", "-", "CDA"], "E.12"),
        (["Aantal", "méér", "getelde", "stemmen"], "I"),
        (["Aantal", "minder", "getelde", "stemmen"], "J"),
        (["Tel", "het", "aantal", "geldige", "stempassen"], None),
        # "Totaal" misread against its black box.
        (["Frea", "toegelaten", "kiezers", "(A+B)"], "D"),
        (["free", "stemmen", "op", "kandidaten"], "E"),
        (["Jp", "ren", "uitgebrachte", "stemmen", "(E+F+G)"], "H"),
        (["toegelaten", "kiezers", "opnieuw", "geteld?"], None),
        (["Uitgebrachte", "stemmen"], None),
    ],
)
def test_description_field(words, field):
    assert description_field(words) == field


def test_in_order_drops_a_field_read_out_of_order():
    fields = ["A", "B", "D"]
    # The instruction above the counts also mentions volmachtbewijzen.
    candidates = [("A", Line(670, 30, 500, None)), ("B", Line(540, 30, 850, None)), ("B", Line(760, 30, 500, None))]
    candidates.append(("D", Line(900, 30, 500, None)))

    assert [(field, line.top) for field, line in in_order(candidates, fields)] == [("A", 670), ("B", 760), ("D", 900)]


def test_count_field_detector_detect_keeps_the_asked_fields_in_their_order():
    lines = [("D", Line(1020, 40, 720, None)), ("Z", Line(920, 40, 720, None)), ("A", Line(820, 40, 720, None))]

    with mock.patch.object(CountFieldDetector, "description_lines", return_value=lines):
        areas = CountFieldDetector().detect(blank_page(), ["A", "B", "D"])

    assert [field for field, _ in areas] == ["A", "D"]


def description_lines_of(first_mode: Line, second_mode: Line) -> list[tuple[str, Line]]:
    """The description lines when each segmentation mode reads field A on one line."""
    read = dict(zip(CountFieldDetector.PAGE_SEGMENTATION_MODES, ([("A", first_mode)], [("A", second_mode)])))
    with mock.patch.object(CountFieldDetector, "read_lines", side_effect=lambda part, mode: read[mode]):
        return CountFieldDetector().description_lines(blank_page())


@pytest.mark.parametrize("lefts", [(700, 720), (720, 700)])
def test_count_field_detector_keeps_the_rightmost_start_of_a_line_both_modes_read(lefts):
    first_left, second_left = lefts

    lines = description_lines_of(Line(820, 40, first_left, None), Line(820 + HEIGHT // 200, 40, second_left, None))

    assert [(field, line.description_left) for field, line in lines] == [("A", 720)]


def test_count_field_detector_keeps_both_lines_of_a_field_further_apart():
    first, second = Line(820, 40, 720, None), Line(820 + HEIGHT // 50, 40, 720, None)

    assert description_lines_of(first, second) == [("A", first), ("A", second)]


def test_count_field_detector_ends_the_area_at_the_label_box():
    page = blank_page()
    # A gray A box and a black D box, with the descriptions starting right of them.
    page[800 : 800 + ROW, 600:700] = 200
    page[1000 : 1000 + ROW, 600:700] = 20
    lines = [("A", Line(820, 40, 720, None)), ("D", Line(1020, 40, 720, None))]

    with mock.patch.object(CountFieldDetector, "read_lines", return_value=lines):
        areas = CountFieldDetector().detect(page, ["A", "B", "D"])

    assert [field for field, _ in areas] == ["A", "D"]
    for _, (x, y, w, h) in areas:
        assert x + w == pytest.approx(600, abs=10)
        assert w == pytest.approx(CountFieldDetector.COUNT_WIDTH * WIDTH, abs=10)


def test_count_field_detector_keeps_an_off_white_digit_box_out_of_the_gray_label_box():
    page = blank_page()
    # The last digit box a scan made off-white, before a gray label box.
    page[800 : 800 + ROW, 580:640] = 247
    page[800 : 800 + ROW, 640:740] = 218
    lines = [("A", Line(820, 40, 760, None))]

    with mock.patch.object(CountFieldDetector, "read_lines", return_value=lines):
        ((_, (x, _, w, _)),) = CountFieldDetector().detect(page, ["A"])

    assert x + w == pytest.approx(640, abs=10)


def test_count_field_detector_ends_the_area_at_a_white_label_box():
    page = blank_page()
    # A white label box ruled from 600 to 720, its label at 640, the description further on at 840.
    for x in (540, 600, 720):
        page[800 : 800 + ROW, x : x + 3] = 0
    lines = [("A", Line(820, 40, 840, (640, 30)))]

    with mock.patch.object(CountFieldDetector, "read_lines", return_value=lines):
        ((_, (x, _, w, _)),) = CountFieldDetector().detect(page, ["A"])

    assert x + w == pytest.approx(600, abs=10)


def test_count_field_detector_takes_a_black_box_cut_by_its_label_as_one():
    page = blank_page()
    # A black I box, its white label running across the middle half of its height.
    page[800 : 800 + ROW, 600:720] = 20
    page[815 : 800 + ROW - 15, 655:663] = 254
    lines = [("I", Line(820, 40, 740, None))]

    with mock.patch.object(CountFieldDetector, "read_lines", return_value=lines):
        ((_, (x, _, w, _)),) = CountFieldDetector().detect(page, ["I"])

    assert x + w == pytest.approx(600, abs=10)


@pytest.mark.parametrize(
    "stroke",
    [
        # A thick 1 in the first box, which blurs into something like gray fill.
        (420, 436),
        # A 1 against the left line of the first box, and one in the last.
        (410, 418),
        (625, 632),
    ],
)
def test_count_field_detector_takes_the_digit_boxes_over_handwriting(stroke):
    page = blank_page()
    for x in (400, 460, 520, 580, 640):
        page[800 : 800 + ROW, x : x + 3] = 0
    page[800 : 800 + ROW, 640:740] = 200
    page[810 : 800 + ROW - 10, stroke[0] : stroke[1]] = 120
    lines = [("A", Line(820, 40, 760, None))]

    with mock.patch.object(CountFieldDetector, "read_lines", return_value=lines):
        ((_, (x, _, _, _)),) = CountFieldDetector().detect(page, ["A"], originals=True)

    assert x == pytest.approx(400, abs=4)


def test_count_field_detector_starts_the_area_at_the_digit_boxes():
    page = blank_page()
    # A printed original count in a wider box, then four digit boxes and the label box.
    for x in (200, 400, 460, 520, 580, 640):
        page[800 : 800 + ROW, x : x + 3] = 0
    page[800 : 800 + ROW, 640:740] = 200
    lines = [("A", Line(820, 40, 760, None))]

    with mock.patch.object(CountFieldDetector, "read_lines", return_value=lines):
        ((_, (x, _, w, _)),) = CountFieldDetector().detect(page, ["A"], originals=True)
        ((_, (full_x, _, _, _)),) = CountFieldDetector().detect(page, ["A"])

    assert x == pytest.approx(400, abs=4)
    assert x + w == pytest.approx(640, abs=10)
    # Without printed originals, a wide written number is not cut at the boxes.
    assert full_x == pytest.approx(640 - CountFieldDetector.COUNT_WIDTH * WIDTH, abs=10)


def test_count_field_detector_inverts_a_black_box_cut_by_its_label_whole():
    part = blank_page()[:, :1736]
    part[800 : 800 + ROW, 600:720] = 20
    # The white label, too tall to leave more than a thin strip of box above and below it.
    part[815 : 800 + ROW - 15, 655:670] = 254

    inverted = CountFieldDetector.invert_black_boxes(part)

    # No black left above the label, where it would read into the description.
    assert inverted[805, 600:720].min() > 200
    assert inverted[800 + ROW // 2, 655:670].max() < 50


def test_count_field_detector_aligns_a_row_with_the_ruled_digit_boxes():
    page = blank_page()
    for y in (800, 800 + ROW):
        page[y : y + 3, 400:640] = 0

    # The description sits a quarter of a row low.
    assert CountFieldDetector.ruled_row(page, 400, 640, (821, 821 + ROW)) == (801, 801 + ROW)
    # Without ruled lines the row stays.
    assert CountFieldDetector.ruled_row(page, 1000, 1240, (821, 821 + ROW)) == (821, 821 + ROW)


def test_count_field_detector_keeps_a_row_with_a_dash_near_its_top():
    page = blank_page()
    page[800 + ROW : 800 + ROW + 3, 400:640] = 0
    # A dash for 0 a third of a row below the top line, which is too faint to find.
    page[828:832, 410:630] = 0

    assert CountFieldDetector.ruled_row(page, 400, 640, (821, 821 + ROW)) == (821, 821 + ROW)


def test_is_blank_ignores_the_ruled_digit_boxes():
    crop = np.full((ROW, 320), 254, np.uint8)
    crop[[0, -1], :] = 0
    crop[:, ::80] = 0

    assert is_blank(crop)

    write(crop, "17", 120, 65)
    assert not is_blank(crop)


def page_with_vertical_lines(lines: dict[int, int]) -> np.ndarray:
    page = blank_page()
    for x, level in lines.items():
        page[700:1700, x : x + 2] = level
    return page


def test_right_border_passes_a_cap_just_before_the_border():
    """A digit-box line at 1190, the border at 1212 and the next table's left border at 1256, the cap at 1205."""
    page = page_with_vertical_lines({1190: 210, 1212: 170, 1256: 170})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1205, x1=1400, box=30)

    assert right == pytest.approx(1212, abs=1)


def test_right_border_takes_no_shaded_strip_before_the_border():
    """A strip shaded 207 from 1160 up to the border at 1210, the cap at 1205 and the window from 1182."""
    page = page_with_vertical_lines({1210: 172, 1256: 180})
    page[700:1700, 1160:1208] = 207

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1182, cap=1205, x1=1415, box=28, start=1028)

    assert right == pytest.approx(1210, abs=2)


def test_right_border_takes_no_next_table_past_a_cap_after_paper():
    """The window starts past the border at 1211, with paper up to the cap and the next table's left border past it."""
    page = page_with_vertical_lines({1211: 160, 1256: 150})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1217, cap=1247, x1=1506, box=35, start=1025)

    assert right is None


def test_right_border_keeps_to_the_cap_before_a_darker_next_table():
    """The border at 1202 and the next table's darker left border further on than `box`."""
    page = page_with_vertical_lines({1202: 214, 1247: 190})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1230, x1=1400, box=30)

    assert right == pytest.approx(1202, abs=1)


def test_right_border_takes_the_last_of_ruled_digit_boxes():
    """Digit boxes 65 wide from the column at 1000 on, their lines as dark as the border at 1260."""
    page = page_with_vertical_lines({1065: 150, 1130: 150, 1195: 150, 1260: 152})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1400, x1=1400, box=20, start=1000)

    assert right == pytest.approx(1260, abs=2)


def test_right_border_takes_the_fourth_ruled_digit_box_past_the_cap():
    """The cap, from the next table, falls in the last digit box."""
    page = page_with_vertical_lines({1065: 150, 1130: 150, 1195: 150, 1260: 152})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1210, x1=1400, box=20, start=1000)

    assert right == pytest.approx(1260, abs=2)


def test_right_border_ends_ruled_digit_boxes_after_the_fourth():
    """A line a box past the fourth digit box, such as the next table's left border, is not the border."""
    page = page_with_vertical_lines({1065: 150, 1130: 150, 1195: 150, 1260: 152, 1325: 150})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1400, x1=1400, box=20, start=1000)

    assert right == pytest.approx(1260, abs=2)


def test_right_border_takes_ruled_digit_boxes_with_one_line_darker():
    page = page_with_vertical_lines({1065: 180, 1130: 180, 1195: 110, 1260: 180})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1400, x1=1400, box=20, start=1000)

    assert right == pytest.approx(1260, abs=2)


def test_right_border_keeps_the_border_before_the_next_tables_as_dark_one():
    """The border at 1190 and the next table's left border at 1244, without digit boxes before them."""
    page = page_with_vertical_lines({1190: 150, 1244: 150})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1400, x1=1400, box=20, start=1000)

    assert right == pytest.approx(1190, abs=2)


def test_right_border_ignores_a_cap_before_the_search():
    """The border near the end of the search, where a slice to a cap before x0 would cut it off."""
    page = page_with_vertical_lines({1395: 170})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1140, x1=1400, box=30)

    assert right == pytest.approx(1395, abs=1)


def empty_vote_area() -> np.ndarray:
    crop = np.full((ROW, 320), 254, np.uint8)
    crop[[0, -1], :] = 0
    return crop


def test_is_blank_ignores_a_stroke_of_the_number_above_entering_from_the_top():
    crop = empty_vote_area()
    crop[0:16, 240:252] = 40

    assert is_blank(crop)


def test_is_blank_takes_a_thin_1_written_low_against_the_bottom_as_written():
    crop = empty_vote_area()
    crop[40:ROW, 260:264] = 40

    assert not is_blank(crop)


def test_is_blank_takes_a_1_written_high_in_its_row_as_written():
    crop = empty_vote_area()
    crop[6:45, 260:265] = 40

    assert not is_blank(crop)


def test_is_blank_takes_a_bold_1_filling_the_row_as_written():
    crop = empty_vote_area()
    # A stem from line to line, leaning a little, as a ruled line never does.
    cv2.line(crop, (262, 0), (268, ROW - 1), 30, 6)
    cv2.line(crop, (248, 22), (262, 4), 30, 4)

    assert not is_blank(crop)


def digit_grid_in_count_field(lines: tuple[int, ...] = (80, 140, 200, 260, 314), level: int = 170) -> np.ndarray:
    """Digit boxes lower than the area, as a count field is cut around them, ruled in lines too wide to be dropped as
    specks."""
    crop = np.full((ROW + 30, 320), 254, np.uint8)
    crop[[10, 10 + ROW], lines[0] : lines[-1] + 4] = level
    for x in lines:
        crop[10 : 11 + ROW, x : x + 4] = level
    return crop


def test_is_blank_ignores_an_empty_digit_grid_lower_than_the_area():
    crop = digit_grid_in_count_field()

    assert is_blank(crop)

    write(crop, "17", 210, 80)
    assert not is_blank(crop)


def test_is_blank_ignores_a_dark_digit_grid_lower_than_the_area():
    """Too dark to pass for faint grid lines, so only their even spacing tells them from writing."""
    assert is_blank(digit_grid_in_count_field(level=60))


def test_is_blank_ignores_faint_lines_ending_on_the_ruled_lines_of_a_lower_grid():
    """Unevenly spaced, so only where they end tells them from writing."""
    crop = digit_grid_in_count_field((40, 118, 175, 231, 300))

    assert is_blank(crop)


@pytest.mark.parametrize("box", [2, 3])
@pytest.mark.parametrize("lean", [0, 4])
def test_is_blank_takes_a_straight_1_in_a_digit_box_as_written(box, lean):
    crop = digit_grid_in_count_field()
    x = 80 + 60 * (box - 1) + 28
    cv2.line(crop, (x, 16), (x + lean, 4 + ROW), 40, 5)

    assert not is_blank(crop)


def test_is_blank_takes_a_straight_1_as_high_as_its_box_as_written():
    crop = digit_grid_in_count_field()
    crop[14 : 7 + ROW, 290:294] = 40

    assert not is_blank(crop)


def candidate_row(lines: tuple[int, ...] = (0, 80, 160, 240, 316)) -> np.ndarray:
    """A row of a candidate table cut to its four digit boxes, ruled in thin lines from top to bottom."""
    crop = np.full((ROW, 320), 254, np.uint8)
    for x in lines:
        crop[:, x : x + 2] = 150
    return crop


def test_is_blank_takes_a_1_in_the_second_box_of_a_candidate_row_as_written():
    crop = candidate_row()
    crop[10 : ROW - 10, 118:123] = 40

    assert not is_blank(crop)


def test_is_blank_takes_a_1_against_the_left_line_of_its_box_as_written():
    crop = candidate_row()
    cv2.line(crop, (246, 8), (248, ROW - 8), 40, 5)

    assert not is_blank(crop)


def test_is_blank_takes_a_1_a_pitch_from_only_one_line_as_written():
    """One pitch from the border at 300, but off the pitch of the other lines."""
    crop = candidate_row((20, 100, 180, 300))
    crop[10 : ROW - 10, 218:223] = 40

    assert not is_blank(crop)


def test_is_blank_takes_a_1_touching_the_bottom_edge_as_written():
    """Lines found only in the first boxes, and the 1 on their pitch: with the edge as paper, it is shorter than a
    line."""
    crop = candidate_row((0, 80, 160))
    crop[ROW - 38 :, 238:243] = 40

    assert not is_blank(crop)


def test_is_blank_takes_a_dash_against_the_side_edge_as_written():
    crop = empty_vote_area()
    crop[40:45, 190:320] = 40

    assert not is_blank(crop)


def test_is_blank_takes_a_straight_1_crossing_a_candidate_row_as_written():
    crop = candidate_row((20, 120, 220, 316))
    # Written by hand, so a little off vertical.
    cv2.line(crop, (268, 0), (272, ROW - 1), 40, 5)

    assert not is_blank(crop)


def test_is_blank_takes_a_wavering_1_on_the_pitch_of_the_digit_boxes_as_written():
    crop = candidate_row((20, 80, 140, 316))
    for y in range(12, ROW - 8):
        wobble = 4 if 30 <= y < 50 else 0
        crop[y, 197 + wobble : 203 + wobble] = 40

    assert not is_blank(crop)


def test_is_blank_ignores_a_thick_border_crossing_the_area():
    """Off the pitch of the digit boxes, so only being ruler-straight tells it from a 1."""
    crop = candidate_row((40, 110, 180))
    crop[:, 265:271] = 120

    assert is_blank(crop)


def test_is_blank_ignores_a_thin_wavering_line_crossing_the_area():
    crop = np.full((ROW, 320), 254, np.uint8)
    for y in range(ROW):
        x = 230 + (y // 6) % 3
        crop[y, x : x + 2] = 150
    # A speck on it, which the line would join into a piece too large to drop.
    crop[40:46, 228:236] = 150

    assert is_blank(crop)


def test_is_blank_ignores_a_ruled_line_drifting_across_rows():
    crop = np.full((ROW, 320), 254, np.uint8)
    cv2.line(crop, (0, ROW - 12), (319, ROW - 6), 150, 2)

    assert is_blank(crop)


def test_is_blank_ignores_a_ruled_line_lighter_than_ink_in_places():
    crop = np.full((ROW, 320), 254, np.uint8)
    for x in range(0, 320, 20):
        crop[ROW - 10 : ROW - 6, x : x + 8] = 180
        crop[ROW - 10 : ROW - 6, x + 8 : x + 20] = 200

    assert is_blank(crop)


def test_is_blank_takes_writing_on_grey_paper_as_written():
    crop = np.full((ROW, 320), 178, np.uint8)
    crop[[4, ROW - 6], :] = 120
    write(crop, "573", 160, 70)

    assert not is_blank(crop)

    blank = np.full((ROW, 320), 178, np.uint8)
    blank[[4, ROW - 6], :] = 120
    assert is_blank(blank)


def test_is_blank_takes_an_11_next_to_the_border_as_written():
    crop = np.full((ROW, 213), 254, np.uint8)
    crop[:, 211:213] = 150
    crop[12:76, 171:176] = 40
    # The first 1 is too thin to count as writing on its own, so only the second, a pitch from it and the border, can.
    crop[27:ROW, 130:133] = 40

    assert not is_blank(crop)


def test_is_blank_takes_a_crop_too_narrow_to_hold_writing_as_blank():
    assert is_blank(np.full((ROW, 8), 40, np.uint8))


def test_on_grid_passes_over_a_1_centred_in_a_box():
    assert not on_grid(170, [81, 141, 170, 201, 261, 319], 48, inner=(19, 310))


def test_on_grid_takes_the_middle_of_three_unevenly_spaced_lines():
    assert on_grid(151, [75, 151, 224], 45, inner=(18, 289))


def test_on_grid_needs_a_longer_row_to_count_the_border_at_the_edge():
    """Two 1s of an 11 as far apart as the second is from the border."""
    assert not on_grid(131, [131, 171, 211], 32, inner=(13, 206))
    assert on_grid(52, [1, 52, 104, 158], 24, inner=(10, 156))


def test_is_blank_ignores_a_faint_broken_ruled_line():
    crop = np.full((ROW, 320), 254, np.uint8)
    for x in range(0, 320, 30):
        crop[ROW - 4 : ROW - 1, x : x + 18] = 150

    assert is_blank(crop)


def test_is_blank_takes_a_short_dash_in_the_middle_as_written():
    crop = empty_vote_area()
    crop[40:45, 200:240] = 40

    assert not is_blank(crop)


def test_is_blank_ignores_specks():
    crop = empty_vote_area()
    for x in range(40, 300, 20):
        crop[30:33, x : x + 3] = 40
        crop[55:58, x + 10 : x + 13] = 40

    assert is_blank(crop)


def test_split_merged_rows_splits_a_row_twice_as_high():
    rows = [(0, 0, 50, 80), (0, 80, 50, 160), (0, 240, 50, 80), (0, 320, 50, 80)]

    assert split_merged_rows(rows) == [
        (0, 0, 50, 80),
        (0, 80, 50, 80),
        (0, 160, 50, 80),
        (0, 240, 50, 80),
        (0, 320, 50, 80),
    ]


def test_split_merged_rows_keeps_a_row_of_another_height():
    rows = [(0, 0, 50, 80), (0, 80, 50, 120), (0, 200, 50, 80)]

    assert split_merged_rows(rows) == rows


def test_columns():
    """Handwriting read into a description moves its start left, a missed first word right; a box can be measured
    wrong either way."""
    assert right_column([400, 560, 565, 570], 20) == 565
    assert right_column([560, 565, 570, 700], 20) == 565
    assert right_column([500, 505, 640, 645], 20) == 642
    assert main_column([400, 405, 410, 560], 20) == 405


def test_column_line_follows_the_slant_and_passes_over_wrong_positions():
    ys = [100, 200, 300, 400, 500, 600]
    # A slanted column, with one box measured a little wrong and one far off.
    xs = [440, 442, 462, 446, 448, 520]

    assert column_line(ys, xs, 25) == [440, 442, 444, 446, 448, 450]


def test_column_line_keeps_a_short_list_from_tilting():
    """Two of four boxes measured to the right, as on an admitted-voters page."""
    line = column_line([100, 185, 270, 355], [440, 461, 440, 464], 25)

    assert line[-1] - line[0] <= 0.02 * 255 + 1


def test_column_line_takes_the_median_of_too_few_positions_for_a_slope():
    assert column_line([100, 300], [440, 446], 25) == [443, 443]


def test_gray_column_detector_numbers_rows_of_white_on_black():
    page = blank_page()
    left, top, width, rows = 900, 700, 100, 10
    page[top : top + rows * ROW, left : left + width] = 20
    for row in range(rows):
        write(page, str(row + 1), left + 20, top + row * ROW + 60, colour=255)

    tables = GrayColumnDetector().detect(page).tables

    assert [len(table) for table in tables] == [rows]


def test_gray_column_detector_ignores_a_piece_of_a_black_bar():
    page = blank_page()
    # A black "Totaal lijst" bar, cut up by its white text.
    page[3000:3090, 300:2200] = 20
    write(page, "Totaal lijst", 1600, 3060, colour=255)

    assert GrayColumnDetector().anchors(page) == []


def table_with_shaded_rows(shade_from: int, shade_to: int) -> np.ndarray:
    """A gray column at 900–1000 with its border at 1220, every other row shaded over [shade_from, shade_to)."""
    page = blank_page()
    left, top, width, rows = 900, 700, 100, 12
    for row in range(0, rows, 2):
        page[top + row * ROW : top + (row + 1) * ROW, shade_from:shade_to] = 220
    page[top : top + rows * ROW, left : left + width] = 160
    for row in range(rows):
        write(page, str(row + 1), left + 20, top + row * ROW + 60)
    page[top : top + rows * ROW, left + width + 220 : left + width + 223] = 150
    return page


def test_gray_column_detector_at_a_lower_level_separates_the_column_from_shaded_rows():
    page = table_with_shaded_rows(200, 1400)

    detection = GrayColumnDetector(level=200).detect(page)

    assert [len(table) for table in detection.tables] == [12]
    x, _, w, _ = detection.tables[0][0]
    assert x == 1000
    assert x + w == pytest.approx(1220, abs=3)
    assert detection.estimated == 0


@pytest.mark.parametrize("shade", [(900, 1050), (800, 1400)])
def test_gray_column_detector_measures_the_column_between_shaded_rows_at_the_default_level(shade):
    """Shaded rows merge with the column at the default level; the rows between them show its edges."""
    page = table_with_shaded_rows(*shade)

    detection = GrayColumnDetector().detect(page)

    assert detection.estimated == 0
    x, _, w, _ = detection.tables[0][0]
    assert x == pytest.approx(1000, abs=2)
    assert x + w == pytest.approx(1220, abs=3)


def test_gray_column_detector_measures_the_skew_of_a_column_between_shaded_rows():
    """The shaded rows start left of the column, so their edge leans otherwise than the column's."""
    page = rotate(table_with_shaded_rows(800, 1400), 1.5)
    detector = GrayColumnDetector()

    assert abs(detector.skew(page, detector.anchors(page)[0])) == pytest.approx(1.5, abs=0.15)


def two_tables(right_table: int, borders: dict[int, int]) -> np.ndarray:
    """A gray column at 650–750 and one at `right_table`, each with a row per number, and the given vertical lines."""
    page = blank_page()
    top, width, rows = 700, 100, 12
    height = rows * ROW
    for left in (650, right_table):
        page[top : top + height, left : left + width] = 160
        for row in range(rows):
            write(page, str(row + 1), left + 20, top + row * ROW + 60)
    for x, level in borders.items():
        page[top : top + height, x : x + 3] = level
    return page


def test_gray_column_detector_passes_over_a_patch_of_shading_in_a_vote_area():
    """A patch one row high in the left table's vote area, which is as wide as a column and left of the right one."""
    page = two_tables(1700, {970: 150, 2020: 150})
    page[900:976, 800:890] = 180

    tables = GrayColumnDetector().detect(page).tables

    assert [table[0][0] for table in tables] == [750, 1800]


def left_table_right(detection) -> int:
    x, _, w, _ = detection.tables[0][0]
    return x + w


def test_gray_column_detector_ends_a_table_at_its_own_border_not_the_next_tables_left_border():
    """Left table: solid left border, faint right border at 1000. Right table: its left border at 1150 is darker."""
    detection = GrayColumnDetector().detect(two_tables(1500, {300: 0, 1000: 214, 1150: 202, 1820: 150}))

    assert detection.estimated == 0
    assert left_table_right(detection) == pytest.approx(1000, abs=3)


def test_gray_column_detector_ends_the_votes_at_the_tables_own_border_before_a_gap():
    detection = GrayColumnDetector().detect(tables_with_a_gap())

    assert detection.estimated == 0
    assert detection.tables[0][0][0] == pytest.approx(780, abs=2)
    assert left_table_right(detection) == pytest.approx(1020, abs=3)


def test_gray_column_detector_ends_a_table_at_the_border_it_shares_with_the_next():
    """No gap: row lines run through to the shared border at 990; the right table's narrower name column gives no
    cap."""
    page = blank_page()
    top, rows = 700, 12
    for left in (650, 1390):
        page[top : top + rows * ROW, left : left + 100] = 160
        for row in range(rows):
            write(page, str(row + 1), left + 20, top + row * ROW + 60)
    for x, level in {150: 0, 810: 150, 870: 150, 930: 150, 990: 0, 1550: 150, 1730: 0}.items():
        page[top : top + rows * ROW, x : x + 3] = level
    for row in range(rows + 1):
        page[top + row * ROW, 150:1733] = 200

    detection = GrayColumnDetector().detect(page)

    assert detection.estimated == 0
    assert left_table_right(detection) == pytest.approx(990, abs=3)


def test_gray_column_detector_does_not_cap_a_table_whose_left_border_is_cut_off():
    """Without a left border, the cut-off name column would cap the search before the border at 1000."""
    detection = GrayColumnDetector().detect(two_tables(1600, {1000: 150, 1950: 150}))

    assert detection.estimated == 0
    assert left_table_right(detection) == pytest.approx(1000, abs=3)
