"""What the field detector finds on a page, without torch, so code that only handles its output does not need the ml
dependency group."""

from typing import NamedTuple

from pv_ocr.utils.vote_tables import Box


class Field(NamedTuple):
    """An area the field detector found."""

    kind: str  # one of field_detector.FIELD_CLASSES
    box: Box
    score: float
