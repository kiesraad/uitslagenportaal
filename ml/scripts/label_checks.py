"""Checks of the areas on a page of `field_labels`, for areas placed wrongly where their count is right."""

from collections import defaultdict

import numpy as np

from scripts.extract_crops import candidate_table

Area = tuple[str, list[float]]

MAX_COLUMN_OFFSET_SHARE = 0.01
"""How far an area may start or end from the others in its column, as a share of the page width."""
HEIGHT_RANGE = (0.7, 1.4)
"""The height of an area against the median of its page, or of its table on a list page."""
MAX_WIDTH_DEVIATION = 0.1
"""How much a count area may be narrower or wider than the median of its page."""
MAX_OVERLAP_SHARE = 0.25
"""How much of its height an area may overlap the next."""
PITCH_RANGE = (0.75, 1.3)
"""The step from a candidate's row to the next against the median of its table; outside it a row is missed, merged
or taken twice."""
MAX_PITCH_DEVIATION = 0.15
"""How much the row pitch of a table may differ from that of the longest table on its page, which share their rows; a
short table squeezed evenly passes the steps within it."""


def median(values) -> float:
    return float(np.median(list(values)))


def column_failures(areas: list[Area], page_width: int, sides: tuple[str, ...]) -> list[str]:
    """The areas starting or ending off the median of their column, by `sides`: "starts", "ends" or both."""
    failures = []
    for side in sides:
        edges = [x if side == "starts" else x + w for _, (x, _, w, _) in areas]
        column = median(edges)
        failures += [
            f"{field} {side} {edge - column:+.0f} px off the column"
            for (field, _), edge in zip(areas, edges)
            if abs(edge - column) > MAX_COLUMN_OFFSET_SHARE * page_width
        ]
    return failures


def overlap_failures(areas: list[Area]) -> list[str]:
    return [
        f"{field} overlaps {next_field}"
        for (field, (_, y, _, h)), (next_field, (_, next_y, _, _)) in zip(areas, areas[1:])
        if y + h - next_y > MAX_OVERLAP_SHARE * h
    ]


def height_failures(areas: list[Area]) -> list[str]:
    height = median(h for _, (_, _, _, h) in areas)
    return [
        f"{field} {h / height:.2f} rows high"
        for field, (_, _, _, h) in areas
        if not HEIGHT_RANGE[0] <= h / height <= HEIGHT_RANGE[1]
    ]


def blocks(areas: list[Area]) -> list[list[Area]]:
    """Count areas in runs of adjoining rows, split where a gap of more than half a row lies between: E.1 to E.n, E to
    G and H. A template can print the label boxes of each run in its own column."""
    height = median(h for _, (_, _, _, h) in areas)
    runs = [[areas[0]]]
    for previous, area in zip(areas, areas[1:]):
        if area[1][1] - previous[1][1] - previous[1][3] > 0.5 * height:
            runs.append([])
        runs[-1].append(area)
    return runs


def count_page_failures(areas: list[Area], page_width: int) -> list[str]:
    """What is off within the count areas of a page: an area ending off the column of label boxes of its run of rows,
    of another height or width than the others, or overlapping the next."""
    width = median(w for _, (_, _, w, _) in areas)
    failures = [failure for run in blocks(areas) for failure in column_failures(run, page_width, ("ends",))]
    failures += height_failures(areas)
    failures += [
        f"{field} {w / width:.2f} times as wide"
        for field, (_, _, w, _) in areas
        if abs(w - width) > MAX_WIDTH_DEVIATION * width
    ]
    return failures + overlap_failures(areas)


def candidate(field: str) -> int:
    return int(field.split("-")[1])


def list_page_failures(areas: list[Area], page_width: int) -> list[str]:
    """What is off within each table of a list page: an area starting or ending off its column, of another height than
    the others, a step to the next row off the table's pitch, a candidate below a later one, or an overlap; and a table
    whose pitch is off that of the longest table."""
    tables = defaultdict(list)
    for area in areas:
        tables[candidate_table(area[0])].append(area)
    failures, pitches = [], {}
    for table in tables.values():
        rows = sorted(table, key=lambda area: candidate(area[0]))
        failures += column_failures(rows, page_width, ("starts", "ends"))
        failures += height_failures(rows)
        if [field for field, _ in rows] != [field for field, _ in sorted(rows, key=lambda area: area[1][1])]:
            failures.append(f"candidates out of order in {rows[0][0]}…{rows[-1][0]}")
        steps = [
            (field, next_field, next_y - y, candidate(next_field) - candidate(field))
            for (field, (_, y, _, _)), (next_field, (_, next_y, _, _)) in zip(rows, rows[1:])
        ]
        if steps:
            pitch = median(step / count for _, _, step, count in steps)
            pitches[rows[0][0]] = (len(rows), pitch)
            failures += [
                f"{field} to {next_field} {step / count / pitch:.2f} rows apart"
                for field, next_field, step, count in steps
                if not PITCH_RANGE[0] <= step / count / pitch <= PITCH_RANGE[1]
            ]
        failures += overlap_failures(sorted(table, key=lambda area: area[1][1]))
    if pitches:
        _, longest = max(pitches.values())
        failures += [
            f"table from {first} at {pitch / longest:.2f} of the page's pitch"
            for first, (_, pitch) in pitches.items()
            if abs(pitch - longest) > MAX_PITCH_DEVIATION * longest
        ]
    return failures


def page_failures(fields: list[str], boxes: list[list[float]], page_width: int, list_page: bool) -> list[str]:
    """What is off on a page, as `count_page_failures` or `list_page_failures` find it; nothing when it looks right."""
    areas = sorted(zip(fields, boxes), key=lambda item: item[1][1])
    if not areas:
        return []
    return list_page_failures(areas, page_width) if list_page else count_page_failures(areas, page_width)
