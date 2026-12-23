"""Find where the handwritten numbers are on a vote count page of a PV (Kiesraad models of November 2025).

One detector per page layout, each giving the areas a number is written in:

- GrayColumnDetector: candidate tables of name | number in a gray column | votes (N 10-1, Na 31-2 Bijlage 1). Ported
  from the gray column detector of kr-ocr-uitslagenportaal.
- BorderedTableDetector: candidate tables drawn in lines, the votes in the last four boxes (Na 14-1, Na 14-2 Bijlage 1).
- CountFieldDetector: the counts A–J, each written left of a label box and found by its printed description.

Pages are greyscale arrays, as `render_page` gives. Thresholds without a measurement in their note were set by running
`extract_crops` on a sample set of PVs and adjusting them until the areas and blank flags came out right.
"""

import math
import re
from abc import ABC, abstractmethod
from collections import defaultdict
from collections.abc import Iterator
from itertools import combinations
from typing import NamedTuple

import cv2
import numpy as np
import pytesseract
import regex

from pv_ocr.utils.ocr import OCR_DIGIT, TO_DIGIT, letters_only
from pv_ocr.utils.orientation import tesseract_image
from pv_ocr.utils.pv_toc import title_pattern

type Box = tuple[int, int, int, int]  # x, y, width, height

MAX_SKEW = 2.0
"""Degrees; more is a misreading of a short anchor, not a skewed scan."""
MAX_TALL_ANCHOR_SKEW = 4.0
"""Degrees, for an anchor at least `TALL_ANCHOR_SHARE` of the page high, whose edge is long enough to measure that."""
TALL_ANCHOR_SHARE = 0.3
BLACK = 120
"""Below this a label box is black, above it gray."""
MIN_GRAY_BOX_CONTRAST = 15
"""How much darker than the paper a gray label box is at least: 30–40 on most templates, where the paper in the digit
boxes can be off-white by 10."""
MAX_ROW = 0.045
"""Maximum height of a candidate row, as a share of the page height; they are about 0.025–0.03."""
MIN_ROW = 0.018
"""Minimum height of a candidate row, as a share of the page height; the lowest measure 0.02."""
INK_LEVEL = 190
"""Below this a pixel is ink.

The darkest 1% of a handwritten vote area measures below 160; the median along the faintest printed lines 190 and up."""
LINE_LEVEL = 205
"""Below this a pixel can be part of a ruled line: printed lines are often lighter than ink, and faint ones would
otherwise break up into dashes."""
PAPER = {"borderType": cv2.BORDER_CONSTANT, "borderValue": 0}
"""Outside a crop is paper: OpenCV otherwise opens as if ink went on, and a stroke at the edge passes for a longer
line."""
PAPER_LEVEL = 230
"""From this an area's median is paper, not a gray column; the median of a vote area on paper measures 240 and up."""
DIGIT_BOXES = 4
"""A candidate's votes are written in four digit boxes of the same width, where the template prints them."""
SIMILAR_WIDTH = 0.3
"""Digit boxes are within 30% of each other's width."""
MAX_MISSED_NUMBERS = 2
"""Candidate numbers in a row printed too faint to find, as on Tilburg's column that fades to the bottom."""
MAX_MISSED_NUMBERS_SHARE = 0.25
"""Of the numbers found, the share that can be filled in as missed."""
MAX_BOX_LINE_SHIFT = 0.15
"""How far a line of ruled digit boxes can be off even spacing, as a share of a box."""
MIN_LINE_DIP = 10
"""How much darker a column median of a line is than the paper or shading on both sides of it."""


def runs(flags: np.ndarray) -> list[tuple[int, int]]:
    """(start, end) of each run of True values, end exclusive."""
    d = np.diff(np.r_[False, flags, False].astype(np.int8))
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


def pairwise(values: list[int]) -> list[tuple[int, int]]:
    return list(zip(values[:-1], values[1:]))


def components(mask: np.ndarray) -> list[Box]:
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    return [(int(x), int(y), int(w), int(h)) for x, y, w, h, _ in stats[1:n]]


def kernel(width: float, height: float) -> np.ndarray:
    return cv2.getStructuringElement(cv2.MORPH_RECT, (max(1, int(width)), max(1, int(height))))


def rotate(gray: np.ndarray, degrees: float) -> np.ndarray:
    h, w = gray.shape
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), degrees, 1.0)
    return cv2.warpAffine(gray, matrix, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)


def fit_skew(ys: list[float], xs: list[float]) -> float:
    """Skew in degrees of a vertical edge through the points; positive leans right going down."""
    if len(ys) < 10:
        return 0.0
    ys, xs = np.array(ys, float), np.array(xs, float)
    slope, intercept = np.polyfit(ys, xs, 1)
    # Refit once without outliers, such as handwriting touching the edge.
    keep = np.abs(xs - (slope * ys + intercept)) < 3
    if keep.sum() >= 10:
        slope = np.polyfit(ys[keep], xs[keep], 1)[0]
    return float(np.degrees(np.arctan(slope)))


def line_dips(profile: np.ndarray, reach: int) -> np.ndarray:
    """How much darker each position of a profile is than the lightest within `reach` on its lighter side: high on a
    line, low within or on the edge of a shaded strip."""
    padded = np.pad(profile.astype(float), reach, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, reach)
    before, after = windows[: len(profile)].max(axis=1), windows[reach + 1 :].max(axis=1)
    return np.minimum(before, after) - profile


def last_digit_box_line(profile: np.ndarray, level: float) -> tuple[int, int] | None:
    """The run in a column profile, starting where the digit boxes do, of the line ending the last of them: lines at or
    below `level`, the first a box from the start and the others evenly spaced."""
    lines = runs(profile <= level)
    if len(lines) < DIGIT_BOXES:
        return None
    centres = [(a + b) / 2 for a, b in lines]
    width = centres[1] - centres[0]
    if abs(centres[0] - width) > MAX_BOX_LINE_SHIFT * width:
        return None
    last = 0
    for _ in range(DIGIT_BOXES - 1):
        target = centres[last] + width
        last = min(range(len(lines)), key=lambda k: abs(centres[k] - target))
        if abs(centres[last] - target) > MAX_BOX_LINE_SHIFT * width:
            return None
    return lines[last]


def with_missed_numbers(centres: list[float]) -> list[float]:
    """The centres of evenly spaced numbers, with those of a few numbers missed in between filled in: a gap of about
    two or three of the usual gap. Missing more, the centres are not those of the numbers, but of halftone speckle."""
    if len(centres) < 3:
        return centres
    usual = float(np.median(np.diff(centres)))
    filled = centres[:1]
    for centre in centres[1:]:
        previous = filled[-1]
        count = round((centre - previous) / usual)
        if 2 <= count <= MAX_MISSED_NUMBERS + 1 and abs(centre - previous - count * usual) <= 0.1 * count * usual:
            filled += [previous + (centre - previous) * k / count for k in range(1, count)]
        filled.append(centre)
    return filled if len(filled) - len(centres) <= MAX_MISSED_NUMBERS_SHARE * len(centres) else centres


def split_merged_rows(table: list[Box]) -> list[Box]:
    """The rows, with one that is a whole number of rows high, where a line between them was missed, split up."""
    if len(table) < 3:
        return table
    pitch = float(np.median([h for _, _, _, h in table]))
    rows = []
    for x, y, w, h in table:
        n = round(h / pitch)
        if n >= 2 and abs(h - n * pitch) < 0.15 * pitch:
            rows += [(x, round(y + i * h / n), w, round(h / n)) for i in range(n)]
        else:
            rows.append((x, y, w, h))
    return rows


class Detection(NamedTuple):
    page: np.ndarray  # deskewed
    tables: list[list[Box]]  # vote areas, as columns top to bottom, left to right
    estimated: int  # tables whose right border was estimated rather than found
    rotation: float = 0.0  # degrees `rotate` turned the upright page by to deskew it


class VoteAreaDetector(ABC):
    """Finds the anchors of a layout, turns the page straight on them, and lays out the vote areas from them."""

    def detect(self, gray: np.ndarray) -> Detection:
        anchors = self.anchors(gray)
        if not anchors:
            return Detection(gray, [], 0)
        # Even one degree of skew shifts a vote area by much of a digit over the height of a table.
        tallest = max(anchors, key=lambda anchor: anchor[3])
        skew = self.skew(gray, tallest)
        max_skew = MAX_TALL_ANCHOR_SKEW if tallest[3] >= TALL_ANCHOR_SHARE * gray.shape[0] else MAX_SKEW
        rotation = -skew if 0.05 < abs(skew) <= max_skew else 0.0
        if rotation:
            gray = rotate(gray, rotation)
            anchors = self.anchors(gray)
        # A row taller than any candidate row means rows were missed from there on; the rows above it keep their
        # numbers, those below would get the wrong ones.
        tables, estimated = [], 0
        for table, guessed in self.vote_areas(gray, anchors):
            # A filled header row above the candidates ("Stemmen" in white on black) is not one of them.
            while (
                table
                and np.median(gray[table[0][1] : table[0][1] + table[0][3], table[0][0] : table[0][0] + table[0][2]])
                < BLACK
            ):
                table = table[1:]
            table = split_merged_rows(table)
            tall = [i for i, (_, _, _, h) in enumerate(table) if h > MAX_ROW * gray.shape[0]]
            if table := table[: tall[0]] if tall else table:
                tables.append(table)
                estimated += guessed
        return Detection(gray, tables, estimated, rotation)

    @abstractmethod
    def anchors(self, gray: np.ndarray) -> list[Box]:
        """What the layout hangs on, left to right."""

    @abstractmethod
    def vote_areas(self, gray: np.ndarray, anchors: list[Box]) -> list[tuple[list[Box], bool]]:
        """Each table's vote areas, and whether its right border was estimated."""

    def skew(self, gray: np.ndarray, band: Box) -> float:
        """Skew from the left edge of a solid band: the start of the dark run through its middle on each line, on the
        lines where that run is no wider than most, as a shaded row merged with the band starts further left."""
        x, y, bw, bh = band
        mask = self.mask(gray)
        x0, middle = max(0, x - bw), x + bw // 2
        ys, xs, widths = [], [], []
        for yy in range(y + bh // 20, y + bh - bh // 20, 4):
            for a, b in runs(mask[yy, x0 : x + 2 * bw]):
                if x0 + a <= middle < x0 + b:
                    ys.append(yy)
                    xs.append(x0 + a)
                    widths.append(b - a)
        if not widths:
            return 0.0
        narrow = np.array(widths) <= 1.1 * np.percentile(widths, 25)
        return fit_skew(np.array(ys)[narrow].tolist(), np.array(xs)[narrow].tolist())

    def mask(self, gray: np.ndarray) -> np.ndarray:
        """Where the page is dark enough to be part of an anchor."""
        return cv2.medianBlur(gray, 5) < 200

    def solid_bands(self, gray: np.ndarray) -> list[Box]:
        """Areas of the mask that are solid over a rectangle lower than one row, so no text, lines or bars, and as wide
        as a number column or label box."""
        h, w = gray.shape
        solid = cv2.morphologyEx(self.mask(gray).astype(np.uint8), cv2.MORPH_OPEN, kernel(0.012 * w, 0.02 * h))
        bands = [self.without_shaded_rows(solid, box) for box in components(solid)]
        # Narrower areas are heavy handwriting, wider ones are bars.
        return sorted(box for box in bands if 0.028 * w < box[2] < 0.08 * w and box[3] >= 0.6 * box[2])

    @staticmethod
    def without_shaded_rows(solid: np.ndarray, box: Box) -> Box:
        """The box around the lines of the area no wider than most: shaded rows merged with a column widen the lines
        they cross, and the lines between them show the column, straight or skewed. Unless those lines start or end
        off a straight edge, as in a block of halftone shading, which is no column."""
        x, y, bw, bh = box
        region = solid[y : y + bh, x : x + bw] > 0
        filled = region.any(axis=1)
        if filled.sum() < 3:
            return box
        firsts = region.argmax(axis=1)[filled]
        lasts = bw - 1 - region[:, ::-1].argmax(axis=1)[filled]
        widths = lasts - firsts
        narrow = widths <= 1.1 * np.percentile(widths, 25)
        lines = np.flatnonzero(filled)[narrow]
        if len(lines) < 3:
            return box
        edges = []
        for found in (firsts[narrow], lasts[narrow]):
            fitted = np.polyval(np.polyfit(lines, found, 1), lines)
            if np.ptp(np.percentile(found - fitted, [10, 90])) > 0.15 * np.median(widths[narrow]):
                return box
            edges.append(fitted)
        left, right = round(edges[0].min()), round(edges[1].max()) + 1
        return (x + left, y, right - left, bh)

    @staticmethod
    def inner(gray: np.ndarray, band: Box) -> np.ndarray:
        """The band without its edges, which blur into the page."""
        x, y, bw, bh = band
        return gray[y : y + bh, x + bw // 6 : x + bw - bw // 6]


class GrayColumnDetector(VoteAreaDetector):
    """Candidate tables anchored on the gray column with the candidate numbers. The votes are written right of it, up
    to the table's thin right border; some gemeenten print row lines and digit boxes, others neither."""

    VOTES_WIDTH = 2.2
    """The vote area is 2–4.5 times as wide as the number column, mostly about 2.2."""
    MAX_VOTES_WIDTH = 4.5

    def __init__(self, level: int = 230):
        # Scans print the column anywhere from black to about 225. Where rows are shaded too, at about 220, only a
        # lower level tells them apart.
        self.level = level

    def mask(self, gray: np.ndarray) -> np.ndarray:
        # Bridge the thin light row separators in the column, and the white inside its numbers.
        mask = (cv2.medianBlur(gray, 5) < self.level).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel(1, 0.006 * gray.shape[0]))
        # An odd width keeps the edges in place.
        return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel(0.003 * gray.shape[1] // 1 * 2 + 1, 1)) > 0

    def anchors(self, gray: np.ndarray) -> list[Box]:
        """The number columns, gray or black, with the names to their left, which rules out the label boxes of the
        counts. The two tallest, as a patch of shading in a vote area can pass for a short one; a band within the vote
        area of a taller one is none."""
        w = gray.shape[1]
        bands = [band for band in self.solid_bands(gray) if band[0] >= 0.25 * w and self.stands_free(gray, band)]
        columns: list[Box] = []
        for band in sorted(bands, key=lambda band: -band[3]):
            if len(columns) < 2 and not any(self.in_vote_area(band, column) for column in columns):
                columns.append(band)
        return sorted(columns)

    def in_vote_area(self, band: Box, column: Box) -> bool:
        """Whether the band starts within the furthest a vote area can reach right of the column."""
        return column[0] <= band[0] < column[0] + column[2] * (1 + self.MAX_VOTES_WIDTH)

    @staticmethod
    def stands_free(gray: np.ndarray, band: Box) -> bool:
        """Whether the band has paper on both sides, unlike a piece of a black bar cut out by its white text."""
        x, y, bw, bh = band
        sides = [gray[y : y + bh, max(0, x - 8) : x - 3], gray[y : y + bh, x + bw + 3 : x + bw + 8]]
        return all(side.size and np.median(side) > BLACK for side in sides)

    def vote_areas(self, gray: np.ndarray, anchors: list[Box]) -> list[tuple[list[Box], bool]]:
        binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
        w = gray.shape[1]
        tables = []
        prev_right = 0
        for band, next_band in zip(anchors, [*anchors[1:], None]):
            x, top, bw, bh = band
            bottom, votes_left = top + bh, x + bw
            # The left border is the last solid vertical line left of the name column.
            search_from = max(prev_right + bw // 2, x - int(0.4 * w))
            left = self.last_solid_vertical_line(binary, top, bottom, search_from, x - bw // 2)
            found_left = left is not None and x - left >= 3 * bw
            if not found_left:
                left = max(search_from, x - int(0.28 * w))
            # An estimated left border cut off at the edge of the search gives no name column to go by.
            clipped = not found_left and left == search_from
            # From just under 2 to 4.5 column widths, off the page margin, where a scan can have a dark edge.
            x0, x1 = votes_left + int(1.8 * bw), min(votes_left + int(self.MAX_VOTES_WIDTH * bw), int(0.97 * w))
            # Stop before the next table's left border, which can be darker than this one's right border.
            cap = x1
            if next_band:
                nx, ntop, nbw, nbh = next_band
                next_left = self.last_solid_vertical_line(binary, ntop, ntop + nbh, votes_left + bw, nx - nbw // 2)
                # After a gap, that border is where row lines start.
                if (
                    next_left is not None
                    and nx - next_left >= 3 * nbw
                    and self.row_lines(gray, ntop, ntop + nbh, next_left - 4 - bw // 3, next_left - 4) < 3
                    and self.row_lines(gray, ntop, ntop + nbh, next_left + 8, next_left + 8 + bw // 3) >= 3
                ):
                    cap = next_left - bw // 4
                elif not clipped:
                    # Tables without a gap share a layout, so the next name column is as wide as this one.
                    cap = nx - (x - left) - bw // 4
            right = self.right_border(
                gray, y0=top, y1=bottom, x0=x0, cap=min(cap, x1), x1=x1, box=bw // 3, start=votes_left
            )
            estimated = right is None
            if estimated:
                right = votes_left + int(self.VOTES_WIDTH * bw)
            prev_right = right
            rows = self.rows_from_numbers(gray, band) or self.rows_from_lines(
                gray, top, bottom, left + bw // 4, x - bw // 4
            )
            tables.append(([(votes_left, a, right - votes_left, b - a) for a, b in pairwise(rows)], estimated))
        return tables

    @staticmethod
    def row_lines(gray: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> int:
        """The number of lines across [x0, x1) in [y0, y1): rows darker than the strip's median, as row lines can be
        fainter than any fixed level and a vertical line darkens the whole strip."""
        profile = np.median(gray[y0:y1, x0:x1], axis=1)
        return len(runs(profile < np.median(profile) - 8))

    @staticmethod
    def right_border(
        gray: np.ndarray,
        y0: int,
        y1: int,
        x0: int,
        cap: int,
        x1: int,
        box: int,
        max_median=225,
        start: int | None = None,
    ) -> int | None:
        """The x in [x0, x1) of the darkest line over [y0, y1), if dark enough, preferring one before the cap.

        Borders are thin gray lines, darker than dotted ones, that stand out in the median, not after binarisation:
        their column medians measure 200–215, against 238 where the window holds only paper; a shaded strip is no line.
        A shaded strip up to the cap ends at the border. A cap at or before x0 is ignored. A darker line within `box`
        after the pick before the cap is the border, and the pick a box line. Ruled digit boxes from `start` on have
        lines as dark as the border: the border is the line after the fourth box, also past the cap."""
        x0, x1 = max(0, x0), min(gray.shape[1], x1)
        if x1 <= x0:
            return None
        start = x0 if start is None else max(0, min(start, x0))
        profile = np.median(gray[y0:y1, start:x1], axis=0)
        offset = x0 - start
        darkest = offset + int(np.argmin(profile[offset:]))
        end = cap - start if cap > x0 else len(profile)
        lines = offset + np.flatnonzero(line_dips(profile, max(1, box // 2))[offset:] >= MIN_LINE_DIP)
        before = lines[lines < end]
        if len(before):
            best = int(before[np.argmin(profile[before])])
        else:
            best = offset + int(np.argmin(profile[offset:end]))
            # A shaded strip up to the cap ends at the border just past it, as the cap is estimated.
            if profile[best] <= max_median and len(lines) and lines[0] < end + box:
                best = int(lines[0])
        # Ruled lines of one table differ in darkness, but all stand out from the paper.
        ruled = last_digit_box_line(profile, min((profile[best] + np.median(profile)) / 2, max_median))
        if ruled is not None and ruled[0] >= offset:
            a, b = ruled
            best = a + int(np.argmin(profile[a:b]))
        elif 0 < darkest - best < box:
            best = darkest
        return x0 + best - offset if profile[best] <= max_median else None

    @staticmethod
    def last_solid_vertical_line(binary: np.ndarray, y0: int, y1: int, x0: int, x1: int, min_fill=0.85) -> int | None:
        x0, x1 = max(0, x0), min(binary.shape[1], x1)
        if x1 <= x0:
            return None
        hits = np.flatnonzero((binary[y0:y1, x0:x1] > 0).mean(axis=0) >= min_fill)
        return x0 + int(hits[-1]) if len(hits) else None

    NUMBER_CONTRASTS = (30, 40, 60, 80)
    """How much a printed number differs from the column: from faint gray on light gray to white on black."""

    def rows_from_numbers(self, gray: np.ndarray, band: Box) -> list[int] | None:
        """Row boundaries halfway between the candidate numbers printed in the column, which works with or without
        row lines, and with a row made taller by a name on two lines. The numbers are evenly spaced, but for numbers
        too faint to find; None when they are not at any contrast, such as with handwriting in the band."""
        x, y, bw, bh = band
        # A light column can fade out at the top of its first row, leaving that number above the band.
        above = min(y, round(MAX_ROW * gray.shape[0]))
        min_height = max(3, int(0.004 * gray.shape[0]))
        best: list[float] = []
        for contrast in self.NUMBER_CONTRASTS:
            numbers = self.number_runs(gray, (x, y - above, bw, bh + above), contrast, min_height)
            inside = [(a, b) for a, b in numbers if (a + b) / 2 >= y]
            centres = with_missed_numbers([(a + b) / 2 for a, b in inside])
            gaps = np.diff(centres)
            # A run taller than a row is halftone speckle merging numbers, not a number or a shaded row with its number;
            # numbers further apart than the tallest row are speckle too.
            if (
                len(centres) > len(best)
                and (not len(gaps) or gaps.max() <= min(1.5 * gaps.min(), MAX_ROW * gray.shape[0]))
                and max(b - a for a, b in inside) <= 1.2 * (gaps.mean() if len(gaps) else bh)
            ):
                best = centres
                if len(gaps):
                    gap = float(np.median(gaps))
                    first = [c for a, b in numbers if abs((c := (a + b) / 2) - (centres[0] - gap)) <= 0.15 * gap]
                    best = [*first[-1:], *centres]
        if not best:
            return None
        top = round(best[0] - (best[1] - best[0]) / 2) if best[0] < y else y
        return [top] + [round((a + b) / 2) for a, b in pairwise(best)] + [y + bh]

    def number_runs(self, gray: np.ndarray, band: Box, contrast: int, min_height: int) -> list[tuple[int, int]]:
        """The rows, in page coordinates, where something in the column differs from it by `contrast`."""
        # Blurring takes out the speckle of a halftone column.
        inner = cv2.medianBlur(self.inner(gray, band), 3).astype(int)
        deviation = np.abs(inner - np.median(inner, axis=1, keepdims=True))
        ink = (deviation > contrast).sum(axis=1) > 1
        return [(band[1] + a, band[1] + b) for a, b in runs(ink) if b - a >= min_height]

    @staticmethod
    def rows_from_lines(gray: np.ndarray, top: int, bottom: int, x0: int, x1: int) -> list[int]:
        """Row boundaries from the light row separator lines across the name column."""
        profile = np.median(gray[top:bottom, x0:x1], axis=1).astype(float)
        d = 4
        score = np.zeros_like(profile)
        score[d:-d] = (profile[: -2 * d] + profile[2 * d :]) / 2 - profile[d:-d]
        candidates = [y for a, b in runs(score > 8) if top + 8 < (y := top + (a + b) // 2) < bottom - 8]
        if not candidates:
            return [top, bottom]

        height = bottom - top
        lines = np.array(candidates)
        # An absolute tolerance: one relative to the pitch would let coarse splits always match.
        tolerance = 0.004 * gray.shape[0]

        def match_ratio(n: int) -> float:
            inner = top + (height / n) * np.arange(1, n)
            return float((np.abs(inner[:, None] - lines[None, :]).min(axis=1) < tolerance).mean())

        ratios = {n: match_ratio(n) for n in range(2, max(2, int(height / (MIN_ROW * gray.shape[0]))) + 1)}
        # Lines that no split mostly matches are not row separators.
        if max(ratios.values()) < 0.5:
            return [top, bottom]
        # A divisor of the row count matches everywhere too, a multiple only half: take the largest n that matches,
        # of those whose rows are no taller than MAX_ROW. Rows half as high match lines written across a row.
        fewest = math.ceil(height / (MAX_ROW * gray.shape[0]))
        ratios = {n: ratio for n, ratio in ratios.items() if n >= fewest} or ratios
        best = max(ratios.values())
        n = max(k for k, ratio in ratios.items() if ratio >= min(0.9, best - 0.05))
        pitch = height / n
        # Where most lines are a row apart, the rows have that height, or a whole fraction of it when lines are missed;
        # otherwise they would drift off the lines.
        gaps = np.diff(lines)
        support = [int((np.abs(gaps - gap) <= 0.05 * gap).sum()) for gap in gaps]
        if len(gaps) >= 3 and max(support) >= len(gaps) / 3:
            common = gaps[int(np.argmax(support))] / pitch
            if abs(common - round(common)) > 0.1 or round(common) == 0:
                return [top, bottom]

        # Each a pitch below the one before, so rows of another height near the top don't shift those below off their
        # lines.
        rows = [top]
        for _ in range(1, n):
            y = round(rows[-1] + pitch)
            near = int(lines[np.abs(lines - y).argmin()])
            rows.append(near if abs(near - y) < 0.25 * pitch else y)
        return rows + [bottom]


class BorderedTableDetector(VoteAreaDetector):
    """Candidate tables drawn in lines, ending in four digit boxes. Those are anchored on their five vertical lines,
    the rows on the horizontal lines between them. Na 14-2 Bijlage 1 prints the original count before them, in a gray
    column or in boxes of its own; only the last boxes are handwritten."""

    DIGIT_WIDTH = (0.012, 0.06)
    """Digit boxes are 1.2–6% of the page wide."""

    def vertical_lines(self, gray: np.ndarray) -> list[Box]:
        """Vertical lines taller than one row, left to right. Widening them first keeps a thin line that leans a
        little."""
        h, w = gray.shape
        mask = cv2.dilate((gray < 200).astype(np.uint8), kernel(3, 1))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel(1, 0.006 * h))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel(1, 0.04 * h))
        # A shaded column, such as one with the candidate numbers, ends in a line on its right.
        boxes = [box if box[2] < 0.02 * w else (box[0] + box[2] - 3, box[1], 3, box[3]) for box in components(mask)]
        # A scanned line can break up into pieces, less than a row apart at the same x. A subtotal row is further off.
        lines: list[Box] = []
        for x, y, lw, lh in sorted((box for box in boxes if box[2] < 0.02 * w), key=lambda box: (box[1], box[0])):
            for i, (px, py, pw, ph) in enumerate(lines):
                if abs(x - px) <= 0.004 * w and max(py, y) - min(py + ph, y + lh) <= 0.03 * h:
                    top, bottom = min(py, y), max(py + ph, y + lh)
                    lines[i] = (min(px, x), top, max(px + pw, x + lw) - min(px, x), bottom - top)
                    break
            else:
                lines.append((x, y, lw, lh))
        return sorted(lines)

    def anchors(self, gray: np.ndarray) -> list[Box]:
        """The digit boxes of each table: four boxes as wide as the last, between lines of about the same height,
        found from the right. Lines in between, of a subtotal row or of handwriting along a box line, and those of
        boxes found already are passed over."""
        w = gray.shape[1]
        low, high = self.DIGIT_WIDTH[0] * w, self.DIGIT_WIDTH[1] * w

        def same_height(a: Box, b: Box) -> bool:
            # Handwriting can break a line, here or further than a subtotal row; its pieces count together.
            pieces = [line for line in lines if abs(line[0] - b[0]) <= 0.004 * w]
            overlap = sum(max(0, min(a[1] + a[3], p[1] + p[3]) - max(a[1], p[1])) for p in pieces)
            return overlap >= 0.6 * max(a[3], b[3])

        def off_line(k: int, x: float) -> float:
            # Handwriting along a line widens it, as can the edge of a shaded column; x can be anywhere on it.
            return max(lines[k][0] - x, 0, x - lines[k][0] - lines[k][2])

        def box_run(i: int, j: int) -> list[int] | None:
            # The lines of boxes as wide as from line j to line i, leftwards, measured from the lines' right edges or,
            # where handwriting widens line j, their left.
            for edge in (lambda k: lines[k][0] + lines[k][2], lambda k: lines[k][0]):
                width = edge(i) - edge(j)
                run, x = [i, j], edge(j)
                while 0 < width and len(run) <= DIGIT_BOXES:
                    x -= width
                    near = [
                        k
                        for k in range(run[-1])
                        if k not in used
                        and off_line(k, x) <= MAX_BOX_LINE_SHIFT * width
                        and same_height(lines[i], lines[k])
                    ]
                    if not near:
                        break
                    run.append(min(near, key=lambda k: off_line(k, x)))
                    # Step on from the line found, as a scan spaces the boxes a little unevenly.
                    x = min(max(x, lines[run[-1]][0]), lines[run[-1]][0] + lines[run[-1]][2])
                if len(run) > DIGIT_BOXES:
                    return run
            return None

        lines = self.vertical_lines(gray)
        anchors, used = [], set()
        for i in reversed(range(len(lines))):
            if i in used:
                continue
            run = None
            for j in reversed(range(i)):
                gap = lines[i][0] - lines[j][0]
                if gap > high:
                    break
                if gap >= low and j not in used and same_height(lines[i], lines[j]) and (run := box_run(i, j)):
                    break
            if run:
                used.update(run)
                boxes = [lines[k] for k in reversed(run)]
                # The first line can take in the edge of a shaded column before it, as on Zandvoort's; the box starts
                # where a line as wide as the others would.
                first = boxes[0][0] + boxes[0][2] - int(np.median([box[2] for box in boxes]))
                left, right = max(boxes[0][0], first), boxes[-1][0] + boxes[-1][2]
                # A line can fade out before the end of the table.
                top = min(box[1] for box in boxes)
                bottom = max(box[1] + box[3] for box in boxes)
                anchors.append((left, top, right - left, bottom - top))
        anchors.sort()

        def printed(a: Box, b: Box) -> bool:
            # Na 14-2 Bijlage 1 can print the original count in boxes right before the handwritten ones, which can be
            # wider.
            box = max(a[2], b[2]) / DIGIT_BOXES
            overlap_y = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
            return -box < b[0] - (a[0] + a[2]) < box and overlap_y > a[3] / 2

        def below(a: Box, b: Box) -> bool:
            # The digit boxes of a subtotal, or the same boxes found again, start below those of their table.
            return b[1] < a[1] and b[0] < a[0] + a[2] and a[0] < b[0] + b[2]

        anchors = [a for a in anchors if not any(printed(a, b) for b in anchors)]
        return [a for a in anchors if not any(below(a, b) for b in anchors)]

    def from_number_column(self, gray: np.ndarray, anchor: Box, bands: list[Box], lines: list[Box]) -> Box:
        """The digit boxes, moved to start at a gray column ending one box of paper before them.

        The first box has only the column's edge on its left, so the four boxes `anchors` takes from the right are the
        last three and the gap before the next table. A box that is not paper is one of its own, such as a printed
        original count."""
        x, y, w, h = anchor
        box = w / DIGIT_BOXES
        for bx, by, bw, bh in bands:
            start = bx + bw
            gap = x - start
            if (
                abs(gap - box) <= SIMILAR_WIDTH * box
                and min(y + h, by + bh) - max(y, by) > h / 2
                and np.median(gray[y : y + h, start + 3 : x - 3]) >= PAPER_LEVEL
            ):
                # The table's own right border is the last line before the one that ends the anchor.
                ends = [
                    lx + lw
                    for lx, ly, lw, lh in lines
                    if x + box / 2 < lx + lw < x + w - box / 2 and min(y + h, ly + lh) - max(y, ly) > h / 2
                ]
                if ends:
                    return (start, y, max(ends) - start, h)
        return anchor

    def distinct(self, anchors: list[Box]) -> list[Box]:
        """The anchors less any on the same boxes as an earlier one, as two runs that went on past the table into
        different lines can give once moved."""
        kept: list[Box] = []
        for x, y, w, h in anchors:
            box = w / DIGIT_BOXES
            if not any(abs(x - kx) < box / 2 and abs(x + w - kx - kw) < box / 2 for kx, _, kw, _ in kept):
                kept.append((x, y, w, h))
        return kept

    def skew(self, gray: np.ndarray, area: Box) -> float:
        """Skew from the rightmost vertical line of the digit boxes; the leftmost can be the edge of a shaded column,
        which `vertical_lines` gives as upright."""
        x, y, w, h = area
        # A subtotal row can end in a line at the same x.
        line = max((line for line in self.vertical_lines(gray) if line[0] + line[2] == x + w), key=lambda line: line[3])
        lx, ly, lw, lh = line
        ys, xs = [], []
        for yy in range(ly, ly + lh, 4):
            dark = np.flatnonzero(gray[yy, lx : lx + lw] < 180)
            if len(dark):
                ys.append(yy)
                xs.append(lx + dark.mean())
        return fit_skew(ys, xs)

    def vote_areas(self, gray: np.ndarray, anchors: list[Box]) -> list[tuple[list[Box], bool]]:
        if anchors:
            lines, bands = self.vertical_lines(gray), GrayColumnDetector().anchors(gray)
            anchors = self.distinct(sorted(self.from_number_column(gray, anchor, bands, lines) for anchor in anchors))
        tables = []
        for x, y, w, h in anchors:
            # Horizontal lines run across most of the boxes; their centres bound the rows.
            dark = (gray[y : y + h, x : x + w] < 180).mean(axis=1) >= 0.6
            lines = [y + (a + b) // 2 for a, b in runs(dark)]
            if not lines or lines[0] - y > 0.01 * gray.shape[0]:
                lines.insert(0, y)
            rows = [(a, b) for a, b in pairwise(lines) if b - a >= 0.012 * gray.shape[0]]
            if len(rows) > 1:
                pitch = np.median([b - a for a, b in rows])
                # A dash written for 0 across the boxes splits its row in two.
                merged = []
                for a, b in pairwise(lines):
                    if merged and abs(b - merged[-1][0] - pitch) < 0.15 * pitch:
                        merged[-1] = (merged[-1][0], b)
                    else:
                        merged.append((a, b))
                # The lines can run up through a lower header row ("Stemmen").
                rows = [(a, b) for a, b in merged if b - a >= 0.7 * pitch]
            if not rows:
                rows = self.rows_from_number_column(gray, x)
            if rows:
                tables.append(([(x, a, w, b - a) for a, b in rows], False))
        return tables

    @staticmethod
    def rows_from_number_column(gray: np.ndarray, x: int) -> list[tuple[int, int]]:
        """Rows from the candidate numbers in a gray column right before the boxes, where shading marks the rows
        instead of lines."""
        column = GrayColumnDetector()
        for band in column.anchors(gray):
            if abs(band[0] + band[2] - x) < 0.02 * gray.shape[1]:
                return pairwise(column.rows_from_numbers(gray, band) or [])
        return []


class Line(NamedTuple):
    """Where Tesseract read the description of a count, and the label before it."""

    top: int
    height: int
    description_left: int
    label: tuple[int, int] | None  # left and width


DESCRIPTIONS = [
    ("A", "stempassen"),
    ("B", "volmachtbewijzen"),
    ("C", "kiezerspassen"),
    ("D", "totaaltoegelatenkiezers"),
    ("E", "totaalstemmenopkandidaten"),
    ("F", "blancostemmen"),
    ("G", "ongeldigestemmen"),
    ("H", "totaaluitgebrachtestemmen"),
    ("E.", "totaallijst"),
]
"""The description after each label box, which names the count.

E.<n> is "Totaal lijst <n>"; I and J share theirs but for méér or minder, which OCR cannot tell apart reliably by
spelling alone."""
DESCRIPTION_KEYS = [(field, title_pattern(key)) for field, key in DESCRIPTIONS]
TOTAL_KEYS = [
    ("D", regex.compile(r"[a-z]{0,5}?(?:toegelatenkiezers){e<=2}ab")),
    ("E", regex.compile(r"[a-z]{0,5}?(?:stemmenopkandidaten){e<=2}")),
    ("H", regex.compile(r"[a-z]{0,5}?(?:uitgebrachtestemmen){e<=2}efg")),
]
"""The totals D, E and H without "Totaal", which is bold against a black box and read as up to five other letters.

The "(A+B)" and "(E+F+G)" endings keep out running text ("het aantal toegelaten kiezers") and the heading "Uitgebrachte
stemmen"; "stemmen op kandidaten" is found nowhere else."""
DIFFERENCE_RE = regex.compile(r"(?:aantal){e<=1}(\w{1,8}?)(?:getelde){e<=1}")
PUNCTUATION = "_-–—‚,.'\"(|"
LABEL_RE = re.compile(r"^\W?(?:[A-J]|E\.?\d{1,2})\W?$")
"""A label as OCR reads it: "E.1", "E1", "(D", "H"."""
LIST_NUMBER_RE = re.compile(rf"[lLtI]ijs[tl]\s*({OCR_DIGIT}{{1,2}})")


class CountFieldDetector:
    """The counts A–J: each is written left of a label box, followed by its description ("Blanco stemmen", "Totaal
    lijst 3"). Templates differ in how they draw the boxes, but not in the descriptions, so Tesseract reads those to
    find and name the fields."""

    PAGE_SEGMENTATION_MODES = (3, 12)
    """Each segmentation mode misses lines the other finds; together they find about 95% of the counts."""
    COUNT_WIDTH = 0.12
    """The number is written in up to 12% of the page width left of its box."""
    LABEL_WIDTH = 0.05
    """The width of a label box, with its margins, where no label on the page is read."""

    def detect(self, gray: np.ndarray, fields: list[str], originals: bool = False) -> list[tuple[str, Box]]:
        """The area of each of the fields found, in the order of `fields`; a field read out of order is left out.
        With `originals`, a printed original count before each field is left out of its area."""
        h, w = gray.shape
        candidates = [(field, line) for field, line in self.description_lines(gray) if field in fields]
        found = in_order(sorted(candidates, key=lambda c: (fields.index(c[0]), c[1].top)), fields)
        if not found:
            return []
        # The descriptions start in one column, or in two where E–H are printed further right. Handwriting read into the
        # first word ("lTotaal") moves a start left, a missed first word ("Totaal") right.
        column = right_column([line.description_left for _, line in found], 0.02 * w)
        found = [(field, line._replace(description_left=max(line.description_left, column))) for field, line in found]

        centres = [line.top + line.height / 2 for _, line in found]
        gaps = [b - a for a, b in pairwise(centres)]
        half = float(np.clip(np.median(gaps) / 2, 0.010 * h, 0.016 * h)) if gaps else 0.0125 * h
        rows = [(max(0, round(c - half)), min(h, round(c + half))) for c in centres]
        rights = [self.label_box_left(gray, row, line) for (_, line), row in zip(found, rows)]
        # Where a box is not found, it is as far from its description as the others.
        spans = [line.description_left - right for (_, line), right in zip(found, rights) if right is not None]
        span = np.median(spans) if spans else self.LABEL_WIDTH * w
        rights = [
            right if right is not None else round(line.description_left - span)
            for (_, line), right in zip(found, rights)
        ]
        # The label boxes are in one column too, slanting with the scan; a box can be measured wrong either way, so each
        # area ends at the line through most of them.
        areas = []
        for (field, line), row, right in zip(found, rows, column_line(centres, rights, 0.01 * w)):
            top, bottom = self.ruled_row(gray, right - round(self.COUNT_WIDTH * w), right, row)
            bounds = (max(0, right - round(self.COUNT_WIDTH * w)), top, right, bottom)
            left = bounds[0]
            if originals:
                # Handwriting in the first box can pass for gray fill, so the digit boxes go first.
                left = self.digit_boxes_start(gray, bounds)
                if left == bounds[0]:
                    left = self.after_gray_fill(gray, bounds)
            if right - left > 0.02 * w:
                areas.append((field, (left, top, right - left, bottom - top)))
        return areas

    def description_lines(self, gray: np.ndarray) -> list[tuple[str, Line]]:
        """Each count description read on the page and its line, by field and top to bottom."""
        h, w = gray.shape
        part = self.invert_black_boxes(gray[:, : int(0.7 * w)].copy())
        candidates = [
            (field, line) for mode in self.PAGE_SEGMENTATION_MODES for field, line in self.read_lines(part, mode)
        ]
        # Both modes mostly read the same line; a stray word merged in only moves its start left.
        candidates.sort(key=lambda c: (c[0], c[1].top))
        unique = []
        for field, line in candidates:
            if unique and unique[-1][0] == field and line.top - unique[-1][1].top < 0.01 * h:
                if line.description_left > unique[-1][1].description_left:
                    unique[-1] = (field, line)
            else:
                unique.append((field, line))
        return unique

    @staticmethod
    def ruled_row(gray: np.ndarray, x0: int, x1: int, row: tuple[int, int]) -> tuple[int, int]:
        """The row centred between the ruled lines of its digit boxes nearest its top and bottom, where both are within
        a third of a row; a description can be printed off the middle of its row. Lines closer together than most of
        a row include a dash written for 0, and digits can stick out of their boxes, so the row keeps its height."""
        top, bottom = row
        h = bottom - top
        y0, y1 = max(0, top - h // 2), min(gray.shape[0], bottom + h // 2)
        dark = (gray[y0:y1, max(0, x0) : x1] < 160).mean(axis=1) >= 0.6
        lines = [y0 + (a + b) // 2 for a, b in runs(dark)]

        def nearest(y: int) -> int | None:
            return min((line for line in lines if abs(line - y) < h / 3), key=lambda line: abs(line - y), default=None)

        ruled_top, ruled_bottom = nearest(top), nearest(bottom)
        if ruled_top is None or ruled_bottom is None or ruled_bottom - ruled_top < 0.8 * h:
            return row
        shift = (ruled_top + ruled_bottom) // 2 - (top + bottom) // 2
        return top + shift, bottom + shift

    @staticmethod
    def label_box_left(gray: np.ndarray, row: tuple[int, int], line: Line) -> int | None:
        """The left edge of the label box before a description: of a black or gray box, or else of a white box around
        the label in it. None when neither is found. The box is the run nearest the description."""
        w = gray.shape[1]
        top, bottom = row
        quarter = (bottom - top) // 4
        x0, x1 = max(0, line.description_left - round(0.1 * w)), line.description_left

        def nearest(dark: np.ndarray) -> tuple[int, int] | None:
            # A wide white label ("I") can cut a box in two; a grid line or pen stroke next to it is too thin to join.
            merged: list[tuple[int, int]] = []
            for a, b in runs(dark):
                if merged and a - merged[-1][1] < 0.005 * w and min(b - a, merged[-1][1] - merged[-1][0]) >= 0.01 * w:
                    merged[-1] = (merged[-1][0], b)
                else:
                    merged.append((a, b))
            for a, b in reversed(merged):
                if x1 - (x0 + b) < 0.05 * w and 0.015 * w < b - a < 0.09 * w:
                    return a, b
            return None

        # A black box first, as its white label cuts its height in two: the digit grid next to it is as dark as a
        # gray box.
        profile = np.median(cv2.blur(gray[top + quarter : bottom - quarter, x0:x1], (15, 15)), axis=0)
        if box := nearest(profile < BLACK):
            return x0 + box[0]
        # A gray box is dark over almost all of its height, unlike handwriting touching it. A white box is found by the
        # label printed in it, about as wide.
        band = cv2.medianBlur(gray[top + quarter : bottom - quarter, x0:x1], 5)
        paper = np.median(gray)
        if box := nearest((band < paper - 4).mean(axis=0) > 0.8):
            # An off-white digit box can run into it: the box starts at the first clearly gray column from which almost
            # all of a box width or more is. Light speckled gray never is, and keeps its start.
            a, b = box
            gray_columns = (band < paper - MIN_GRAY_BOX_CONTRAST).mean(axis=0) > 0.8
            starts = (x for x in range(a, b - round(0.015 * w)) if gray_columns[x] and gray_columns[x:b].mean() >= 0.9)
            return x0 + next(starts, a)
        if line.label:
            # Mirrored around the label up to the description, the box is as wide as it can be: the description can be
            # printed further on. Its left border is the line nearest the label from there.
            label_left, label_width = line.label
            widest = min(2 * label_left + label_width - line.description_left, label_left)
            lines = (band < paper - MIN_GRAY_BOX_CONTRAST).mean(axis=0) > 0.8
            borders = [x0 + a for a, b in runs(lines) if widest <= x0 + a and x0 + b <= label_left]
            return borders[-1] if borders else widest
        return None

    @staticmethod
    def invert_black_boxes(part: np.ndarray) -> np.ndarray:
        """Turn the white labels on black boxes dark on white, which Tesseract reads."""
        h, w = part.shape
        black = cv2.morphologyEx(
            (cv2.medianBlur(part, 5) < 100).astype(np.uint8), cv2.MORPH_OPEN, kernel(0.012 * w / 0.7, 0.012 * h)
        )
        # The label can cut its box in two; inverted apart, the black between them reads into the description.
        black = cv2.morphologyEx(black, cv2.MORPH_CLOSE, kernel(0.012 * w / 0.7, 1))
        for x, y, bw, bh in components(black):
            if bw < 0.08 * w / 0.7:
                part[y : y + bh, x : x + bw] = 255 - part[y : y + bh, x : x + bw]
        return part

    @staticmethod
    def read_lines(part: np.ndarray, mode: int) -> Iterator[tuple[str, Line]]:
        data = pytesseract.image_to_data(
            tesseract_image(part), lang="nld", config=f"--psm {mode}", output_type=pytesseract.Output.DICT
        )
        lines = defaultdict(list)
        for i, text in enumerate(data["text"]):
            if text.strip():
                lines[(data["block_num"][i], data["par_num"][i], data["line_num"][i])].append(i)
        for words in lines.values():
            texts = [data["text"][i] for i in words]
            match = None
            for k, i in enumerate(words):
                # A description follows a label ("E‚3 {Totaal lijst 3"), or starts the line; in running text it
                # follows a lowercase word ("aantal geldige stempassen en volmachtbewijzen"), where a misread label
                # is capitalised ("ES Totaal lijst 5"). The label and handwriting read as words ("W, 5", "Ò"), or
                # glued to it ("|__\Aantal"), can match along with it, so the rightmost start that matches wins.
                previous = texts[k - 1].strip(PUNCTUATION) if k else ""
                if (
                    not re.sub(r"^[\W_]+", "", texts[k])[:1].isalpha()
                    or len(previous) > 4
                    or len(previous) > 1
                    and previous.isalpha()
                    and previous.islower()
                ):
                    continue
                if field := description_field(texts[k : k + 6]):
                    labelled = k and LABEL_RE.match(texts[k - 1])
                    label = (data["left"][words[k - 1]], data["width"][words[k - 1]]) if labelled else None
                    match = field, Line(data["top"][i], data["height"][i], data["left"][i], label)
            if match:
                yield match

    @staticmethod
    def after_gray_fill(gray: np.ndarray, bounds: tuple[int, int, int, int]) -> int:
        """Where the area within bounds (x0, y0, x1, y1) starts: past the last gray fill in its left half, which holds
        a printed original count (Na 14-2 Bijlage 1)."""
        x0, y0, x1, y1 = bounds
        paper = int(np.median(gray)) - 4
        profile = np.median(cv2.blur(gray[y0:y1, x0:x1], (15, 15)), axis=0)
        fills = [b for a, b in runs((profile >= BLACK) & (profile < paper)) if b - a >= 0.01 * gray.shape[1]]
        fills = [b for b in fills if b < (x1 - x0) / 2]
        return x0 + fills[-1] if fills else x0

    @staticmethod
    def digit_boxes_start(gray: np.ndarray, bounds: tuple[int, int, int, int]) -> int:
        """Where the area within bounds (x0, y0, x1, y1) starts: at the first of the digit boxes ending it, if it has
        three or more of the same width; a wider box before them holds a printed original count. A stroke written in a
        box can pass for a line, so each step goes to the line closest to one box further."""
        x0, y0, x1, y1 = bounds
        w = gray.shape[1]
        quarter = (y1 - y0) // 4
        dark = (gray[y0 + quarter : y1 - quarter, x0:x1] < 160).mean(axis=0) >= 0.8
        lines = [x0 + (a + b) // 2 for a, b in runs(dark)]

        def boxes_of(width: int) -> tuple[int, int]:
            start, boxes = len(lines) - 1, 0
            while fits := [i for i in range(start) if abs(lines[start] - lines[i] - width) <= 0.3 * width]:
                start = min(fits, key=lambda i: abs(lines[start] - lines[i] - width))
                boxes += 1
            return boxes, start

        widths = [lines[-1] - line for line in lines[:-1] if 0.012 * w <= lines[-1] - line <= 0.06 * w]
        boxes, start = max((boxes_of(width) for width in widths), key=lambda result: result[0], default=(0, 0))
        return lines[start] if boxes >= 3 else x0


def description_field(words: list[str]) -> str | None:
    """The count whose description the words start with, if any."""
    text = letters_only("".join(words))
    if match := DIFFERENCE_RE.match(text):
        return "J" if regex.search(r"(?:inder){e<=1}", match.group(1)) else "I"
    for field, pattern in DESCRIPTION_KEYS:
        if pattern.match(text):
            if field != "E.":
                return field
            number = LIST_NUMBER_RE.search(" ".join(words[:4]))
            return f"E.{int(number.group(1).translate(TO_DIGIT))}" if number else None
    return next((field for field, pattern in TOTAL_KEYS if pattern.match(text)), None)


def right_column(xs: list[int], tolerance: float) -> int:
    """Where the rightmost column is that more than one position is in: the median of the positions within `tolerance`
    of its rightmost one. A position alone right of all others is read wrong."""
    for right in sorted(xs, reverse=True):
        column = [x for x in xs if 0 <= right - x < tolerance]
        if len(column) > 1:
            return int(np.median(column))
    return int(np.median(xs))


def main_column(xs: list[int], tolerance: float) -> int:
    """Where most positions are, within `tolerance`; the rightmost such column on a tie."""
    clusters = [[x for x in xs if abs(x - start) < tolerance] for start in xs]
    return int(np.median(max(clusters, key=lambda c: (len(c), np.median(c)))))


def column_line(ys: list[float], xs: list[int], tolerance: float) -> list[int]:
    """Where a column is at each y: on the line through the positions within `tolerance` of the main column, with the
    median slope between them, so that a few positions measured wrong don't tilt it."""
    column = main_column(xs, tolerance)
    points = [(y, x) for y, x in zip(ys, xs) if abs(x - column) < tolerance]
    slopes = [(x2 - x1) / (y2 - y1) for (y1, x1), (y2, x2) in combinations(points, 2) if y2 != y1]
    # A scan is skewed by a degree at most; a steeper slope comes from a short list with boxes measured wrong.
    slope = float(np.clip(np.median(slopes), -0.02, 0.02)) if len(points) >= 3 else 0.0
    offset = float(np.median([x - slope * y for y, x in points]))
    return [round(offset + slope * y) for y in ys]


def in_order(candidates: list[tuple[str, Line]], fields: list[str]) -> list[tuple[str, Line]]:
    """The most fields among the candidates that come both in the order of `fields` and top to bottom. A misread
    field, such as E.8 for E.6, or a description in running text breaks the order and is left out."""
    best: list[list[int]] = []
    for i, (field, line) in enumerate(candidates):
        runs_before = [
            run
            for j, run in enumerate(best[:i])
            if fields.index(candidates[run[-1]][0]) < fields.index(field) and candidates[run[-1]][1].top < line.top
        ]
        best.append(max(runs_before, key=len, default=[]) + [i])
    return [candidates[i] for i in max(best, key=len, default=[])]


def stroke_shape(ink: np.ndarray, x: int, max_width: int) -> tuple[float, float]:
    """The spread of the vertical stroke through column x, the larger standard deviation of its two edges, and its
    median width. Rows where the stroke is not inked, or where it runs into a horizontal line and is more than
    `max_width` + 8 wide, are left out."""
    lefts, rights = [], []
    for row in ink:
        if not row[x]:
            continue
        left, right = x, x
        while left > 0 and row[left - 1]:
            left -= 1
        while right < len(row) - 1 and row[right + 1]:
            right += 1
        if right - left < max_width + 8:
            lefts.append(left)
            rights.append(right)
    if not lefts:
        return 0.0, 0.0
    return max(np.std(lefts), np.std(rights)), float(np.median(np.subtract(rights, lefts))) + 1


def on_grid(x: float, centres: list[float], min_pitch: float, inner: tuple[float, float]) -> bool:
    """Whether x lies whole pitches from two centres between `inner`, or three in all, as a digit-box line does.

    The pitch is the median gap of at least `min_pitch`. A side border counts only in a longer row, as two 1s can lie
    as far from it as from each other. Within a third of a pitch of another centre, x is a 1 against a box line."""
    gaps = [gap for gap in np.diff(sorted(centres)) if gap >= min_pitch]
    if not gaps:
        return False
    pitch = float(np.median(gaps))
    if any(0 < abs(c - x) < pitch / 3 for c in centres):
        return False
    tolerance = max(3.0, 0.1 * pitch)
    on_pitch = [c for c in centres if c != x and abs(abs(c - x) - pitch * round(abs(c - x) / pitch)) <= tolerance]
    return len([c for c in on_pitch if inner[0] <= c < inner[1]]) >= 2 or len(on_pitch) >= 3


def vertical_runs(mask: np.ndarray, length: float) -> np.ndarray:
    """The vertical runs of the mask at least `length` long, with the gaps of a dotted line closed first."""
    return cv2.morphologyEx(
        cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel(1, 9)), cv2.MORPH_OPEN, kernel(1, length), **PAPER
    )


def vertical_lines(
    crop: np.ndarray, marks: np.ndarray, ruled: list[tuple[int, int]], margins: tuple[int, int]
) -> list[Box]:
    """The vertical ruled lines in a vote area. They are straight, but so is many a 1, so a line is also told by
    where it is or how it looks."""
    h, w = crop.shape
    strokes = []
    for x, y, bw, bh in components(vertical_runs(marks, 0.6 * h)):
        spread, width = stroke_shape(marks[y : y + bh], x + bw // 2, bw)
        # Leave out strokes wavering as handwriting does.
        if spread <= 1.4:
            strokes.append((x, y, bw, bh, spread, width))
    centres = [x + bw / 2 for x, _, bw, *_ in strokes]

    def on_ruled_line(row: int) -> bool:
        return any(top - 1 <= row <= bottom + 1 for top, bottom in ruled)

    def is_line(x: int, y: int, bw: int, bh: int, spread: float, width: float) -> bool:
        # Crossing the area: a line if thin, or ruler-straight, as a 1 hardly ever is.
        if bh >= 0.97 * h and (width <= 3 or spread <= 0.7):
            return True
        # On the pitch of a row of digit boxes; a 1 is written inside a box.
        if on_grid(x + bw / 2, centres, 0.15 * w, inner=(margins[0], w - margins[1])):
            return True
        # Ending on ruled lines inside the area, as a grid lower than the area does, and faint, unlike a 1 between them.
        return on_ruled_line(y) and on_ruled_line(y + bh) and np.median(crop[y : y + bh, x : x + bw]) >= 150

    return [(x, y, bw, bh) for x, y, bw, bh, *shape in strokes if is_line(x, y, bw, bh, *shape)]


def is_blank(crop: np.ndarray) -> bool:
    """Whether a vote area holds no writing: hardly any ink once the ruled lines, specks and the strokes of the number
    above are taken out. Ruled lines are straight, possibly dotted, and cross the area or the grid of digit boxes in
    it."""
    h, w = crop.shape
    # Leave out the side edges, which cut through lines and the shading of a column next to the area. The last digit is
    # written against the right edge, so less is left out there.
    ml, mr = max(4, round(0.06 * w)), max(4, round(0.03 * w))
    if w <= ml + mr:
        return True
    # On grey or stippled paper the levels follow the paper down, so the paper is neither ink nor a ruled line.
    paper_level = float(np.median(crop))
    ink = (crop < min(INK_LEVEL, paper_level - 60)).astype(np.uint8)
    marks = (crop < min(LINE_LEVEL, paper_level - 45)).astype(np.uint8)
    # On stippled or grey paper, leave specks of 6 px or less out of the line search, as stipple closes into runs that
    # pass for ruled lines; on white paper they are a dotted line. An area's 25th percentile is 236 and up on white
    # paper, about 205 on Bergen's stipple and 176 on Tynaarlo's grey.
    if np.percentile(crop, 25) < 235:
        _, labels, stats, _ = cv2.connectedComponentsWithStats(marks, connectivity=8)
        marks[np.isin(labels, np.flatnonzero(stats[:, cv2.CC_STAT_AREA] <= 6))] = 0
    # Widened by a pixel up and down, a line that drifts across rows still fills one.
    across = cv2.morphologyEx(
        cv2.dilate(cv2.morphologyEx(marks, cv2.MORPH_CLOSE, kernel(9, 1)), kernel(1, 3)),
        cv2.MORPH_OPEN,
        kernel(0.6 * w, 1),
        **PAPER,
    )
    lines = np.zeros_like(ink)
    ruled = []
    for x, y, bw, bh in components(across):
        if bh <= 12:
            lines[y : y + bh, x : x + bw] = 1
            ruled.append((y, y + bh))
    for x, y, bw, bh in vertical_lines(crop, marks, ruled, (ml, mr)):
        lines[y : y + bh, x : x + bw] = 1
    ink[cv2.dilate(lines, kernel(3, 3)) > 0] = 0
    ink = cv2.morphologyEx(ink, cv2.MORPH_OPEN, kernel(2, 2))[:, ml : w - mr]
    # Join the pieces of a faint stroke.
    pieces = cv2.connectedComponentsWithStats(cv2.morphologyEx(ink, cv2.MORPH_CLOSE, kernel(0.05 * h, 0.05 * h)))[2]
    top_band = 0.2 * h
    # Pieces at most 3 px across are the remains of a broken ruled line, and those ending just below the top the
    # number above, which runs into this row when written on its bottom line.
    written = sum(
        area
        for _, y, pw, ph, area in pieces[1:]
        if min(pw, ph) > 3 and (y >= top_band or y + ph - top_band >= 0.25 * h)
    )
    return written < 0.006 * h * h
