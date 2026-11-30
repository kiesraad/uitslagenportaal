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


def test_bordered_table_detector_keeps_a_line_broken_by_handwriting():
    page = blank_page()
    draw_bordered_table(page, [150, 700, 780, 860, 940, 1020, 1100], 600, 25)
    # More than a subtotal row apart, so the pieces stay separate lines.
    page[1300:1700, 860:863] = 254

    tables = BorderedTableDetector().detect(page).tables

    assert [len(table) for table in tables] == [25]
    assert tables[0][0][0] == pytest.approx(780, abs=2)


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
    # Both runs take the gap as a box; one goes on to the next table's border, the other to a line further on and down
    # to a subtotal row. Moved, they are the same boxes.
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
    # A digit-box line at 1190, the border at 1212 and the next table's left border at 1256, the cap at 1205.
    page = page_with_vertical_lines({1190: 210, 1212: 170, 1256: 170})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1205, x1=1400, box=30)

    assert right == pytest.approx(1212, abs=1)


def test_right_border_keeps_to_the_cap_before_a_darker_next_table():
    # The border at 1202 and the next table's darker left border further on than `box`.
    page = page_with_vertical_lines({1202: 214, 1247: 190})

    right = GrayColumnDetector.right_border(page, y0=700, y1=1700, x0=1150, cap=1230, x1=1400, box=30)

    assert right == pytest.approx(1202, abs=1)


def test_right_border_ignores_a_cap_before_the_search():
    # The border near the end of the search, where a slice to a cap before x0 would cut it off.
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
    # Too dark to pass for faint grid lines, so only their even spacing tells them from writing.
    assert is_blank(digit_grid_in_count_field(level=60))


def test_is_blank_ignores_faint_lines_ending_on_the_ruled_lines_of_a_lower_grid():
    # Unevenly spaced, so only where they end tells them from writing.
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
    # One pitch from the border at 300, but off the pitch of the other lines.
    crop = candidate_row((20, 100, 180, 300))
    crop[10 : ROW - 10, 218:223] = 40

    assert not is_blank(crop)


def test_is_blank_takes_a_1_touching_the_bottom_edge_as_written():
    # Lines found only in the first boxes, and the 1 on their pitch: with the edge as paper, it is shorter than a line.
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
    # Off the pitch of the digit boxes, so only being ruler-straight tells it from a 1.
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
    # Two 1s of an 11 as far apart as the second is from the border.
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
    # Handwriting read into a description moves its start left; a box can be measured wrong either way.
    assert right_column([400, 560, 565, 570], 20) == 565
    assert main_column([400, 405, 410, 560], 20) == 405


def test_column_line_follows_the_slant_and_passes_over_wrong_positions():
    ys = [100, 200, 300, 400, 500, 600]
    # A slanted column, with one box measured a little wrong and one far off.
    xs = [440, 442, 462, 446, 448, 520]

    assert column_line(ys, xs, 25) == [440, 442, 444, 446, 448, 450]


def test_column_line_keeps_a_short_list_from_tilting():
    # Two of four boxes measured to the right, as on an admitted-voters page.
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


def test_gray_column_detector_reports_a_table_without_a_border_at_the_default_level_as_estimated():
    # Shaded rows reach past the column, so at the default level they widen it and push the window off the border.
    page = table_with_shaded_rows(900, 1050)

    assert GrayColumnDetector().detect(page).estimated == 1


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


def left_table_right(detection) -> int:
    x, _, w, _ = detection.tables[0][0]
    return x + w


def test_gray_column_detector_ends_a_table_at_its_own_border_not_the_next_tables_left_border():
    # Left table: solid left border, faint right border at 1000. Right table: its left border at 1150 is darker.
    detection = GrayColumnDetector().detect(two_tables(1500, {300: 0, 1000: 214, 1150: 202, 1820: 150}))

    assert detection.estimated == 0
    assert left_table_right(detection) == pytest.approx(1000, abs=3)


def test_gray_column_detector_ends_the_votes_at_the_tables_own_border_before_a_gap():
    detection = GrayColumnDetector().detect(tables_with_a_gap())

    assert detection.estimated == 0
    assert detection.tables[0][0][0] == pytest.approx(780, abs=2)
    assert left_table_right(detection) == pytest.approx(1020, abs=3)


def test_gray_column_detector_ends_a_table_at_the_border_it_shares_with_the_next():
    # No gap: the row lines run through to the shared border at 990, so it is this table's own, and the solid box line
    # before it is not. The right table's name column is narrower, so its gray column gives no cap.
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
    # Without a left border, the search reaches the page margin; the name column it gives is too narrow to tell where
    # the next table starts, and would cap the search before the border at 1000.
    detection = GrayColumnDetector().detect(two_tables(1600, {1000: 150, 1950: 150}))

    assert detection.estimated == 0
    assert left_table_right(detection) == pytest.approx(1000, abs=3)
