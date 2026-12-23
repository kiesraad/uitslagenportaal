"""Augmentations of cell borders and tall writing in the CRNN's training crops, off unless their chance is above 0.

Drawing borders helps when the model reads a border as a 1, or misses a straight 1 in an open box: real borders are
mostly on the same forms, so few crops teach that evenly pitched lines, dotted and partly printed ones too, are not
digits."""

import cv2
import numpy as np

from scripts.augment import paper_level

INK_MIN_CONTRAST = 30
"""The grey levels below the paper from which a pixel counts as ink; low, so faint writing counts."""

BORDER_PITCH_RANGE = (0.35, 0.95)
"""The distance between vertical borders, as a share of the crop's height."""
BORDER_PHASE_COUNT = 8
"""The random positions of a grid tried, of which the first clear of the writing is drawn."""
BORDER_THICKNESS_RANGE = (1, 3)
"""In pixels."""
MIN_WRITING_COLUMN_SHARE = 0.03
"""The ink a column needs to hold writing, as a share of the height; low, as a border through a 0 meets little ink."""
BORDER_GREY_RANGE = (20, 215)
"""From near-black to faint."""
DOTTED_GRID_CHANCE = 0.5
DOT_PERIOD_RANGE = (3, 10)
"""In pixels."""
DOT_DUTY_SHARE_RANGE = (0.25, 0.6)
"""The share of a dot period that is inked."""
PARTIAL_LINE_CHANCE = 0.3
"""The chance a dotted vertical border is printed over only part of the height."""
PARTIAL_LINE_HEIGHT_RANGE = (0.3, 0.9)
"""The height of such a part, as a share of the crop's."""
HORIZONTAL_LINE_CHANCE = 0.3
HORIZONTAL_LINE_BAND = (0.75, 1.0)
"""Where the line along the bottom of a grid is drawn."""

HORIZONTAL_RULE_MIN_WIDTH_SHARE = 0.5
"""A horizontal run of ink this wide, as a share of the crop's width, is a ruled line rather than writing."""
VERTICAL_RULE_MIN_HEIGHT_SHARE = 0.9
"""As HORIZONTAL_RULE_MIN_WIDTH_SHARE, for a vertical run and the crop's height."""
SPECK_MAX_SIZE_SHARE = 0.08
"""Ink no wider or taller than this share of the crop's height is a speck."""
EDGE_WRITING_MAX_HEIGHT_SHARE = 0.2
"""Ink touching the top or bottom edge and no taller than this share is the neighbouring row's."""
WRITING_MARGIN_SHARE = 0.05
"""Paper kept above and below the writing when stretching, as a share of the height."""


def writing_mask(image: np.ndarray) -> np.ndarray:
    """1 where there is ink, leaving out ruled lines."""
    height, width = image.shape
    ink = (image < paper_level(image) - INK_MIN_CONTRAST).astype(np.uint8)
    rules = np.zeros_like(ink)
    for size in (
        (max(1, round(HORIZONTAL_RULE_MIN_WIDTH_SHARE * width)), 1),
        (1, max(1, round(VERTICAL_RULE_MIN_HEIGHT_SHARE * height))),
    ):
        # Paper beyond the edges, as otherwise a shorter run touching an edge counts as a line.
        rules |= cv2.morphologyEx(
            ink, cv2.MORPH_OPEN, np.ones(size[::-1], np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0
        )
    return ink & (1 - rules)


def writing_rows(image: np.ndarray) -> tuple[int, int] | None:
    """The `(top, bottom)` rows of the writing, leaving out specks and the neighbouring rows' writing."""
    height = image.shape[0]
    _, _, stats, _ = cv2.connectedComponentsWithStats(writing_mask(image))
    # The first component is the background.
    _, tops, widths, heights, _ = stats[1:].T
    bottoms = tops + heights
    specks = np.maximum(widths, heights) <= SPECK_MAX_SIZE_SHARE * height
    at_edge = ((tops == 0) | (bottoms == height)) & (heights <= EDGE_WRITING_MAX_HEIGHT_SHARE * height)
    writing = ~specks & ~at_edge
    if not writing.any():
        return None
    return int(tops[writing].min()), int(bottoms[writing].max())


def stretch_writing(image: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`image` with a random part of the paper above and below its writing cut off, stretched back to its size."""
    rows = writing_rows(image)
    if rows is None:
        return image
    height, width = image.shape
    margin = round(WRITING_MARGIN_SHARE * height)
    top = rng.integers(max(rows[0] - margin, 0) + 1)
    bottom = rng.integers(min(rows[1] + margin, height), height + 1)
    return cv2.resize(image[top:bottom], (width, height))


def dotted_rows(length: int, period: int, duty: float, rng: np.random.Generator) -> np.ndarray:
    """The inked positions along a dotted line of `length` pixels."""
    positions = np.arange(length)
    return positions[(positions + rng.integers(period)) % period < max(1, round(duty * period))]


def draw_cell_borders(image: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`image` with an evenly pitched grid of at least two vertical borders, or as it is where they would run through
    the writing. A lone line is not drawn, as it looks like a handwritten 1."""
    height, width = image.shape
    pitch = rng.uniform(*BORDER_PITCH_RANGE) * height
    thickness = rng.integers(*BORDER_THICKNESS_RANGE, endpoint=True)
    grids = [
        np.arange(phase, width - thickness, pitch).astype(int) for phase in rng.uniform(0, pitch, BORDER_PHASE_COUNT)
    ]
    written = writing_mask(image).mean(axis=0) >= MIN_WRITING_COLUMN_SHARE
    clear = (grid for grid in grids if len(grid) >= 2 and not written[grid[:, None] + np.arange(thickness)].any())
    columns = next(clear, None)
    if columns is None:
        return image

    dotted = rng.random() < DOTTED_GRID_CHANCE
    period = rng.integers(*DOT_PERIOD_RANGE, endpoint=True)
    duty = rng.uniform(*DOT_DUTY_SHARE_RANGE)
    grey = rng.integers(*BORDER_GREY_RANGE, endpoint=True)
    image = image.copy()
    for x in columns:
        rows = np.arange(height)
        if dotted:
            grey = rng.integers(*BORDER_GREY_RANGE, endpoint=True)
            rows = dotted_rows(height, period, duty, rng)
            if rng.random() < PARTIAL_LINE_CHANCE:
                part = rng.uniform(*PARTIAL_LINE_HEIGHT_RANGE) * height
                top = rng.uniform(0, height - part)
                rows = rows[(rows >= top) & (rows < top + part)]
        image[rows, x : x + thickness] = np.minimum(image[rows, x : x + thickness], grey)
    if rng.random() < HORIZONTAL_LINE_CHANCE:
        low, high = (round(share * height) for share in HORIZONTAL_LINE_BAND)
        y = rng.integers(low, high - thickness, endpoint=True)
        line = image[y : y + thickness]
        inked = dotted_rows(width, period, duty, rng) if dotted else np.arange(width)
        line[:, inked] = np.minimum(line[:, inked], grey)
    return image


def augment_borders(
    image: np.ndarray, rng: np.random.Generator, border_chance: float, stretch_chance: float
) -> np.ndarray:
    """`image` stretched and then given borders, each at its chance; at 0, nothing is drawn from `rng`."""
    if stretch_chance and rng.random() < stretch_chance:
        image = stretch_writing(image, rng)
    if border_chance and rng.random() < border_chance:
        image = draw_cell_borders(image, rng)
    return image
