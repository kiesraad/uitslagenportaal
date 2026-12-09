"""A CRNN trained from scratch: a CNN turns a crop into column features, a BiLSTM reads them in context, and CTC gives
the digits. Needs the backend's `ml` dependency group."""

import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image
from safetensors.torch import load_file, save_file
from torch import nn

from pv_ocr.readers import NumberReader, Reading, resolve_temperature

CROP_HEIGHT = 64
"""The height a crop is scaled to."""
PIXELS_PER_FRAME = 4
"""The pixels of width per CTC frame."""
MIN_CROP_WIDTH = 32
"""8 frames: at least the 7 that 4 digits need, as two equal digits need a blank between them."""
MAX_CROP_WIDTH = 384
"""Wider crops are squeezed to it."""
MIN_INK_CONTRAST = 32
"""The least paper-to-ink difference that is stretched to full contrast, so a blank crop's noise stays faint."""
CTC_CLASSES = 11
"""The CTC blank as class 0, then the digits 0 to 9."""
MAX_DIGITS = 4
"""A stembureau counts fewer than 10,000 votes."""
BEAM_WIDTH = 8
MIN_BEAM_PROBABILITY = 1e-4
"""Digits less likely than this in a frame are not tried in the beam search."""
HEIGHT_POOLINGS = ("attention", "flatten")


def normalise_crop(image: Image.Image) -> torch.Tensor:
    """A crop as a `(1, CROP_HEIGHT, width)` tensor of ink: 0 for the paper (the median), 1 for the darkest percent. The
    width keeps the aspect ratio, in whole frames between MIN_CROP_WIDTH and MAX_CROP_WIDTH."""
    gray = image.convert("L")
    width = round(gray.width * CROP_HEIGHT / gray.height / PIXELS_PER_FRAME) * PIXELS_PER_FRAME
    gray = gray.resize((min(max(width, MIN_CROP_WIDTH), MAX_CROP_WIDTH), CROP_HEIGHT), Image.Resampling.BILINEAR)
    pixels = np.asarray(gray, dtype=np.float32)
    paper, ink = np.median(pixels), np.percentile(pixels, 1)
    return torch.from_numpy(np.clip((paper - pixels) / max(paper - ink, MIN_INK_CONTRAST), 0, 1))[None]


def pad_to_batch(pixels: list[torch.Tensor]) -> tuple[torch.Tensor, torch.Tensor]:
    """Preprocessed crops as one batch, padded on the right with paper, and their widths."""
    widths = torch.tensor([crop.shape[-1] for crop in pixels])
    batch = torch.zeros(len(pixels), 1, CROP_HEIGHT, int(widths.max()))
    for i, crop in enumerate(pixels):
        batch[i, :, :, : crop.shape[-1]] = crop
    return batch, widths


def frame_counts(widths: torch.Tensor) -> torch.Tensor:
    return widths // PIXELS_PER_FRAME


class ResidualBlock(nn.Module):
    """Two 3×3 convolutions, the first with `stride`, plus a shortcut that passes the input around them. The shortcut
    gives the input and the training signal a direct path through the block, which keeps a stack of them trainable
    from scratch; it is a 1×1 convolution, as the input has another size and number of features than the output."""

    def __init__(self, inputs: int, outputs: int, stride: int | tuple[int, int]):
        super().__init__()
        # BatchNorm rescales each feature to a steady range, so training can use a high learning rate; ReLU lets the
        # convolutions combine into shapes rather than one linear filter.
        self.body = nn.Sequential(
            nn.Conv2d(inputs, outputs, 3, stride, 1, bias=False),
            nn.BatchNorm2d(outputs),
            nn.ReLU(inplace=True),
            nn.Conv2d(outputs, outputs, 3, 1, 1, bias=False),
            nn.BatchNorm2d(outputs),
        )
        self.shortcut = nn.Sequential(nn.Conv2d(inputs, outputs, 1, stride, bias=False), nn.BatchNorm2d(outputs))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return F.relu(self.body(x) + self.shortcut(x))


class CRNN(nn.Module):
    """Reads a crop as a row of narrow frames, left to right, and gives per frame the logits of CTC_CLASSES.

    The backbone leaves 4 rows of features per frame, which `height_pooling` collapses: `attention` weighs them per
    frame, so each frame can pick the row of its digits over strokes of the row below; `flatten` projects them all."""

    def __init__(self, height_pooling: str = "attention"):
        super().__init__()
        if height_pooling not in HEIGHT_POOLINGS:
            raise ValueError(f"height_pooling must be one of {', '.join(HEIGHT_POOLINGS)}, not {height_pooling!r}")
        self.config = {"height_pooling": height_pooling}
        # The CNN finds strokes, then digit parts, in ever more features over an ever coarser grid: height ÷16 to 4
        # rows, width ÷4 to frames of PIXELS_PER_FRAME pixels. The last two blocks keep the width, so a digit still
        # spans a few frames for CTC to place it in.
        self.backbone = nn.Sequential(
            nn.Conv2d(1, 32, 3, 1, 1, bias=False),
            nn.BatchNorm2d(32),
            nn.ReLU(inplace=True),
            ResidualBlock(32, 64, 2),
            ResidualBlock(64, 128, 2),
            ResidualBlock(128, 256, (2, 1)),
            ResidualBlock(256, 256, (2, 1)),
        )
        # The LSTM reads one feature vector per frame, so the 4 rows of each frame are collapsed into one.
        if height_pooling == "attention":
            # A score per row and frame; a softmax over the rows turns the scores into weights for their sum. Zero
            # scores weigh the rows equally, so it starts out as average pooling.
            self.scorer = nn.Conv2d(256, 1, 1)
            nn.init.zeros_(self.scorer.weight)
            nn.init.zeros_(self.scorer.bias)
        else:
            self.projection = nn.Linear(256 * CROP_HEIGHT // 16, 256)
        # A frame alone sees only a slice of a digit; the bidirectional LSTM gives each frame the frames left and right
        # of it, so it can tell a 1 from the stem of a 4 and where one digit ends and the next begins.
        self.lstm = nn.LSTM(256, 192, num_layers=2, bidirectional=True, dropout=0.25)
        # Per frame, a score for the CTC blank and each digit; CTC turns them into digits by merging repeats and then
        # dropping the blanks, so the model never has to say which pixels a digit spans.
        self.classifier = nn.Linear(2 * 192, CTC_CLASSES)

    def forward(self, pixels: torch.Tensor, widths: torch.Tensor, return_attention: bool = False):
        """`(frames, crops, CTC_CLASSES)` logits of a padded batch, and with `return_attention` also the `(crops, 4,
        frames)` attention weights, or None."""
        features = self.backbone(pixels)  # (crops, 256, 4, frames)
        weights = None
        if self.config["height_pooling"] == "attention":
            weights = self.scorer(features).softmax(dim=2)
            columns = (features * weights).sum(dim=2).permute(2, 0, 1)
            weights = weights[:, 0]
        else:
            columns = self.projection(features.permute(3, 0, 1, 2).flatten(2))
        # Packed, so the right-to-left pass of a narrow crop starts at its own last frame, not in its padding.
        packed = nn.utils.rnn.pack_padded_sequence(columns, frame_counts(widths).cpu(), enforce_sorted=False)
        sequence, _ = nn.utils.rnn.pad_packed_sequence(self.lstm(packed)[0], total_length=columns.shape[0])
        logits = self.classifier(sequence)
        return (logits, weights) if return_attention else logits

    def save(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "config.json").write_text(json.dumps(self.config))
        save_file(self.state_dict(), directory / "model.safetensors")

    @classmethod
    def load(cls, directory: Path) -> "CRNN":
        model = cls(**json.loads((directory / "config.json").read_text()))
        model.load_state_dict(load_file(directory / "model.safetensors"))
        return model


def beam_search_digits(log_probs: torch.Tensor, length: int, width: int = BEAM_WIDTH) -> str:
    """The likeliest digits for a crop's `(frames, CTC_CLASSES)` log-probabilities, by a CTC prefix beam search over the
    first `length` frames, kept to what a count can be: at most MAX_DIGITS digits, no leading zero.

    Longer writing reads as some of its digits, which its near-zero confidence flags."""
    # Per prefix, the probability of the frames so far ending in a blank and ending in its last digit; rescaled each
    # frame, as only their ratios count.
    beams = {"": (1.0, 0.0)}
    for frame in log_probs[: int(length)].double().exp().tolist():
        digits = [digit for digit in range(10) if frame[digit + 1] >= MIN_BEAM_PROBABILITY]
        extended = defaultdict(lambda: [0.0, 0.0])
        for prefix, (blank, last) in beams.items():
            extended[prefix][0] += (blank + last) * frame[0]
            if prefix:
                # Its last digit again, without a blank between, collapses into it.
                extended[prefix][1] += last * frame[int(prefix[-1]) + 1]
            if len(prefix) == MAX_DIGITS or prefix == "0":
                continue
            for digit in digits:
                repeat = prefix.endswith(str(digit))
                extended[prefix + str(digit)][1] += (blank if repeat else blank + last) * frame[digit + 1]
        kept = sorted(extended.items(), key=lambda item: sum(item[1]), reverse=True)[:width]
        total = sum(sum(probabilities) for _, probabilities in kept) or 1.0
        beams = {prefix: (blank / total, last / total) for prefix, (blank, last) in kept}
    return max(beams, key=lambda prefix: sum(beams[prefix]))


def text_log_probability(
    log_probs: torch.Tensor, lengths: torch.Tensor, texts: list[str], zero_infinity: bool = False
) -> torch.Tensor:
    """Per crop, the log-probability of its text over every CTC alignment, from `(frames, crops, CTC_CLASSES)`
    log-probabilities; -inf where its frames cannot hold the text, or 0 with `zero_infinity`, so such a crop adds
    nothing to a training loss instead of making it infinite."""
    targets = torch.tensor([int(digit) + 1 for text in texts for digit in text], dtype=torch.long)
    target_lengths = torch.tensor([len(text) for text in texts])
    return -F.ctc_loss(
        log_probs,
        targets.to(log_probs.device),
        lengths,
        target_lengths,
        reduction="none",
        zero_infinity=zero_infinity,
    )


class CRNNReader(NumberReader):
    def __init__(
        self, checkpoint: str, batch_size: int = 64, device: str | None = None, temperature: float | None = None
    ):
        """`checkpoint` is a folder `CRNN.save` wrote; `temperature` scales the confidence only, and defaults to the
        one in its `temperature.json`, if any, else 1."""
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        self.model = CRNN.load(Path(checkpoint)).to(self.device).eval()
        self.temperature = resolve_temperature(checkpoint, temperature)
        self.batch_size = batch_size

    def read(self, images: list[Image.Image]) -> list[Reading]:
        pixels = [normalise_crop(image) for image in images]
        # By width, so a batch holds little padding.
        order = sorted(range(len(pixels)), key=lambda i: pixels[i].shape[-1])
        readings = [None] * len(images)
        for start in range(0, len(order), self.batch_size):
            batch = order[start : start + self.batch_size]
            for i, reading in zip(batch, self._read_batch([pixels[i] for i in batch])):
                readings[i] = reading
        return readings

    @torch.inference_mode()
    def _read_batch(self, pixels: list[torch.Tensor]) -> list[Reading]:
        batch, widths = pad_to_batch(pixels)
        logits = self.model(batch.to(self.device), widths).float().cpu()
        lengths = frame_counts(widths)
        log_probs = logits.log_softmax(dim=-1)
        texts = [beam_search_digits(log_probs[:, i], lengths[i]) for i in range(len(pixels))]
        confidences = text_log_probability((logits / self.temperature).log_softmax(dim=-1), lengths, texts).exp()
        return [Reading(text, confidence) for text, confidence in zip(texts, confidences.tolist())]
