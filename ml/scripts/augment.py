"""Augmentations of the CRNN's training crops, on the grayscale crop at its own resolution, before `normalise_crop`,
and of the field detector's training pages.

Ruled lines and borders are not drawn: nearly every crop has real ones, and the crop-box jitter and the rotation vary
their position and tilt."""

import cv2
import numpy as np

AUGMENT_CHANCE = 0.8
"""The chance a training crop is augmented at all; the rest train as they are, like the crops the model will read."""
NEIGHBOUR_PASTE_CHANCE = 0.3
"""The chance of each paste of another crop's strokes: below, above and at the right."""
ROW_BELOW_HEIGHT_RANGE = (0.2, 0.35)
"""The height of the strip pasted into the bottom, as a share of the crop's, from the top of another crop: the row
below, which digits written on the bottom line run into."""
ROW_ABOVE_HEIGHT_RANGE = (0.05, 0.15)
"""The height of the strip pasted into the top, as a share of the crop's, from the bottom of another crop: strokes
running down from the row above."""
RIGHT_NEIGHBOUR_WIDTH_RANGE = (0.1, 0.3)
"""The width pasted into the right margin, as a share of the height, from the left of another crop: a neighbouring
table's vote."""
MAX_BOX_JITTER_SHARE = 0.06
"""The most each side of the crop box moves in or out, as a share of the height."""
GEOMETRY_CHANCE = 0.5
"""The chance an augmented crop is rotated, sheared and scaled."""
MAX_ROTATION_DEGREES = 3
MAX_SHEAR = 0.2
"""About 11° of slant either way."""
SCALE_RANGE = (0.85, 1.15)
FADE_CHANCE = 0.3
FADE_GAMMA_RANGE = (0.4, 1.0)
"""Below 1, the ink turns fainter."""
PAGE_ROTATION_CHANCE = 0.5
MAX_PAGE_ROTATION_DEGREES = 3
"""About the skew of a scan; the field detector is given pages before they are deskewed."""


def paper_level(image: np.ndarray) -> int:
    return int(np.median(image))


def paste_neighbours(image: np.ndarray, other: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`image` with strokes of `other`, scaled to its height, darkening its top, bottom or right edge; what is written
    there stays the label."""
    height, width = image.shape
    other = cv2.resize(other, (max(1, round(other.shape[1] * height / other.shape[0])), height))
    image = image.copy()
    if rng.random() < NEIGHBOUR_PASTE_CHANCE:
        band = max(1, round(rng.uniform(*ROW_BELOW_HEIGHT_RANGE) * height))
        image[-band:] = np.minimum(image[-band:], cv2.resize(other[:band], (width, band)))
    if rng.random() < NEIGHBOUR_PASTE_CHANCE:
        band = max(1, round(rng.uniform(*ROW_ABOVE_HEIGHT_RANGE) * height))
        image[:band] = np.minimum(image[:band], cv2.resize(other[-band:], (width, band)))
    if rng.random() < NEIGHBOUR_PASTE_CHANCE:
        band = min(width, other.shape[1], max(1, round(rng.uniform(*RIGHT_NEIGHBOUR_WIDTH_RANGE) * height)))
        image[:, -band:] = np.minimum(image[:, -band:], other[:, :band])
    return image


def jitter_crop_box(image: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`image` with each side moved in or out by up to MAX_BOX_JITTER_SHARE of its height; paper fills what is added."""
    height, width = image.shape
    jitter = round(MAX_BOX_JITTER_SHARE * height)
    top, bottom, left, right = rng.integers(-jitter, jitter + 1, size=4)
    grown = cv2.copyMakeBorder(
        image, max(top, 0), max(bottom, 0), max(left, 0), max(right, 0), cv2.BORDER_CONSTANT, value=paper_level(image)
    )
    return grown[max(-top, 0) : grown.shape[0] - max(-bottom, 0), max(-left, 0) : grown.shape[1] - max(-right, 0)]


def rotate_shear_scale(image: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`image` rotated, sheared and scaled about its centre, at GEOMETRY_CHANCE: at the same height, widened with paper
    so neither side is cut off."""
    if rng.random() >= GEOMETRY_CHANCE:
        return image
    height, width = image.shape
    angle = np.radians(rng.uniform(-MAX_ROTATION_DEGREES, MAX_ROTATION_DEGREES))
    rotation = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    shear = np.array([[1, rng.uniform(-MAX_SHEAR, MAX_SHEAR)], [0, 1]])
    matrix = rotation @ shear * rng.uniform(*SCALE_RANGE)
    centre = np.array([width / 2, height / 2])
    corners = matrix @ (np.array([[0, width, 0, width], [0, 0, height, height]]) - centre[:, None]) + centre[:, None]
    left, right = min(corners[0].min(), 0), max(corners[0].max(), width)
    affine = np.hstack([matrix, (centre - matrix @ centre - [left, 0])[:, None]])
    return cv2.warpAffine(
        image,
        affine,
        (int(np.ceil(right - left)), height),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=paper_level(image),
    )


def vary_stroke_width(image: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`image` with its ink thicker or thinner, or as it is."""
    kernel = np.ones((2, 2), np.uint8)
    # Ink is dark, so eroding the image thickens it.
    return [image, cv2.erode(image, kernel), cv2.dilate(image, kernel)][rng.integers(3)]


def fade_ink(image: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`image` with fainter ink, by a gamma below 1, at FADE_CHANCE."""
    if rng.random() >= FADE_CHANCE:
        return image
    lookup = (255 * (np.arange(256) / 255) ** rng.uniform(*FADE_GAMMA_RANGE)).astype(np.uint8)
    return cv2.LUT(image, lookup)


def blur_and_add_noise(image: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`image` blurred by up to a pixel's sigma, with Gaussian noise."""
    image = cv2.GaussianBlur(image, (0, 0), rng.uniform(0.1, 1.0))
    noise = rng.normal(0, rng.uniform(0, 8), image.shape)
    return np.clip(image + noise, 0, 255).astype(np.uint8)


def rotate_page(gray: np.ndarray, boxes: np.ndarray, rng: np.random.Generator) -> tuple[np.ndarray, np.ndarray]:
    """`gray` rotated about its centre at PAGE_ROTATION_CHANCE, with each `(x0, y0, x1, y1)` box moved with its centre
    but kept at its size: an area is the field, not the hull of its turned corners."""
    if rng.random() >= PAGE_ROTATION_CHANCE:
        return gray, boxes
    height, width = gray.shape
    degrees = rng.uniform(-MAX_PAGE_ROTATION_DEGREES, MAX_PAGE_ROTATION_DEGREES)
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), degrees, 1.0)
    gray = cv2.warpAffine(gray, matrix, (width, height), flags=cv2.INTER_LINEAR, borderValue=paper_level(gray))
    centres = (boxes[:, :2] + boxes[:, 2:]) / 2 @ matrix[:, :2].T + matrix[:, 2]
    half = (boxes[:, 2:] - boxes[:, :2]) / 2
    return gray, np.hstack([centres - half, centres + half])


def augment(image: np.ndarray, other: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """A training variant of a grayscale crop, with `other`, another crop, as its neighbour; the size may change."""
    image = paste_neighbours(image, other, rng)
    image = rotate_shear_scale(jitter_crop_box(image, rng), rng)
    return blur_and_add_noise(fade_ink(vary_stroke_width(image, rng), rng), rng)
