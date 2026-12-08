"""Readers of the handwritten numbers on a PV: one crop of a field in, the digits written there out."""

import importlib
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from pv_ocr.utils.ocr import TO_DIGIT

# Imported only when chosen, so the app does not need the ML dependencies of every reader.
READERS = {
    "crnn": "pv_ocr.readers.crnn.CRNNReader",
    "trocr": "pv_ocr.readers.trocr.TrOCRReader",
}


@dataclass(frozen=True)
class Reading:
    digits: str  # empty when nothing is written
    confidence: float  # 0 to 1


class NumberReader(ABC):
    @abstractmethod
    def read(self, images: list[Image.Image]) -> list[Reading]:
        """A reading per image, in order."""


def get_reader(name: str, **options) -> NumberReader:
    if name not in READERS:
        raise ValueError(f"Unknown reader {name!r}; known are {', '.join(sorted(READERS))}")
    module, _, cls = READERS[name].rpartition(".")
    return getattr(importlib.import_module(module), cls)(**options)


def resolve_temperature(checkpoint: str, temperature: float | None = None) -> float:
    """`temperature`, else the one in the checkpoint's `temperature.json`, if any, else 1."""
    if temperature is None:
        calibration = Path(checkpoint) / "temperature.json"
        temperature = json.loads(calibration.read_text())["temperature"] if calibration.exists() else 1.0
    if temperature <= 0:
        raise ValueError(f"temperature must be positive, not {temperature}")
    return temperature


def digit_suppress_tokens(tokenizer) -> list[int]:
    """The ids of the tokens of a Hugging Face tokenizer that hold anything but digits, EOS aside, for `generate` to
    suppress so a model reads digits alone."""
    return [
        token_id
        for token_id in tokenizer.get_vocab().values()
        if token_id != tokenizer.eos_token_id and not re.fullmatch(r"[0-9]+", tokenizer.decode([token_id]).strip())
    ]


def to_digits(text: str) -> str:
    """The digits in `text`, with letters that look like digits read as those."""
    return re.sub(r"\D", "", text.translate(TO_DIGIT))
