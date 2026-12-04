"""Microsoft's TrOCR, a transformer that reads a line of handwriting; needs the backend's `ml` dependency group."""

import json
from pathlib import Path

import torch
from PIL import Image
from transformers import TrOCRProcessor, VisionEncoderDecoderModel

from pv_ocr.readers import NumberReader, Reading, digit_suppress_tokens, to_digits


class TrOCRReader(NumberReader):
    def __init__(
        self,
        checkpoint: str,
        revision: str | None = None,
        batch_size: int = 16,
        device: str | None = None,
        digits_only: bool = False,
        temperature: float | None = None,
    ):
        """`digits_only` lets it generate digits alone; `temperature` scales the confidence only, and defaults to the
        one in the checkpoint's `temperature.json`, if any, else 1."""
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.processor = TrOCRProcessor.from_pretrained(checkpoint, revision=revision)
        self.model = VisionEncoderDecoderModel.from_pretrained(checkpoint, revision=revision).to(self.device).eval()
        self.suppress_tokens = digit_suppress_tokens(self.processor.tokenizer) if digits_only else None
        if temperature is None:
            calibration = Path(checkpoint) / "temperature.json"
            temperature = json.loads(calibration.read_text())["temperature"] if calibration.exists() else 1.0
        if temperature <= 0:
            raise ValueError(f"temperature must be positive, not {temperature}")
        self.temperature = temperature
        self.batch_size = batch_size

    def read(self, images: list[Image.Image]) -> list[Reading]:
        readings = []
        for start in range(0, len(images), self.batch_size):
            readings += self._read_batch(images[start : start + self.batch_size])
        return readings

    @torch.inference_mode()
    def _read_batch(self, images: list[Image.Image]) -> list[Reading]:
        pixels = self.processor(images=[image.convert("RGB") for image in images], return_tensors="pt").pixel_values
        output = self.model.generate(
            pixels.to(self.device),
            max_new_tokens=8,
            use_cache=True,
            suppress_tokens=self.suppress_tokens,
            output_scores=True,
            return_dict_in_generate=True,
        )
        # The log-probability of each generated token; the padding after a sequence that ended early does not count.
        logits = [step / self.temperature for step in output.scores]
        scores = self.model.compute_transition_scores(output.sequences, logits, normalize_logits=True)
        scores = scores.masked_fill(output.sequences[:, 1:] == self.model.generation_config.pad_token_id, 0)
        texts = self.processor.batch_decode(output.sequences, skip_special_tokens=True)
        # The sequence probability: the product of its token probabilities; 0 for one cut off before its end.
        finished = (output.sequences[:, 1:] == self.model.generation_config.eos_token_id).any(dim=1)
        confidences = (scores.sum(dim=1).exp() * finished).tolist()
        return [Reading(to_digits(text), confidence) for text, confidence in zip(texts, confidences)]
