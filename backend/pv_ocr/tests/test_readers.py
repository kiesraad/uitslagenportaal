import json
import subprocess
import sys
from types import SimpleNamespace

import pytest
from PIL import Image

from pv_ocr import readers
from pv_ocr.readers import NumberReader, Reading, digit_suppress_tokens, get_reader, to_digits


class StubReader(NumberReader):
    def __init__(self, **options):
        self.options = options

    def read(self, images):
        return [Reading("1", 1.0) for _ in images]


class StubTokenizer:
    """A byte-level BPE vocabulary in miniature, `Ġ` marking a leading space."""

    eos_token_id = 2
    vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "12": 3, "Ġ7": 4, "a": 5, "Ġ": 6, "1a": 7, "²": 8}

    def get_vocab(self):
        return self.vocab

    def decode(self, ids):
        tokens = {token_id: token for token, token_id in self.vocab.items()}
        return "".join(tokens[token_id] for token_id in ids).replace("Ġ", " ")


def test_digit_suppress_tokens_keeps_digits_and_eos():
    assert sorted(digit_suppress_tokens(StubTokenizer())) == [0, 1, 5, 6, 7, 8]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("123", "123"),
        ("IlOoz", "11002"),
        ("12.345,6-", "123456"),
        ("abc", ""),
        ("", ""),
    ],
)
def test_to_digits(text, expected):
    assert to_digits(text) == expected


def test_get_reader_unknown_name_lists_known_readers():
    with pytest.raises(ValueError, match="Unknown reader 'nope'; known are crnn, trocr"):
        get_reader("nope")


def test_get_reader_builds_registered_reader_with_options(monkeypatch):
    monkeypatch.setitem(readers.READERS, "stub", f"{__name__}.StubReader")

    reader = get_reader("stub", checkpoint="x", batch_size=2)

    assert isinstance(reader, StubReader)
    assert reader.options == {"checkpoint": "x", "batch_size": 2}


def test_importing_readers_does_not_import_torch():
    if "torch" in sys.modules:
        pytest.skip("torch is already loaded by another test")
    code = "import sys, pv_ocr.readers; sys.exit('torch' in sys.modules)"

    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


class StubProcessor:
    tokenizer = StubTokenizer()

    def __call__(self, images, return_tensors):
        import torch

        return SimpleNamespace(pixel_values=torch.zeros(len(images), 3, 2, 2))

    def batch_decode(self, sequences, skip_special_tokens):
        return ["12"] * len(sequences)


class StubModel:
    """Generates `12` and EOS for every image, each token with logits of 4."""

    generation_config = SimpleNamespace(pad_token_id=1, eos_token_id=2)

    def to(self, device):
        self.device = device
        return self

    def eval(self):
        return self

    def generate(self, pixels, **options):
        import torch

        self.options = options
        return SimpleNamespace(
            sequences=torch.tensor([[2, 3, 2]] * len(pixels)), scores=[torch.full((len(pixels), 9), 4.0)] * 2
        )

    def compute_transition_scores(self, sequences, scores, normalize_logits):
        import torch

        self.scores = scores
        return torch.zeros(len(sequences), len(scores))


@pytest.fixture
def trocr(monkeypatch):
    """The TrOCR module with `from_pretrained` stubbed; skipped without the `ml` dependency group."""
    pytest.importorskip("torch")
    trocr = pytest.importorskip("pv_ocr.readers.trocr")
    monkeypatch.setattr(trocr.TrOCRProcessor, "from_pretrained", lambda *args, **kwargs: StubProcessor())
    monkeypatch.setattr(trocr.VisionEncoderDecoderModel, "from_pretrained", lambda *args, **kwargs: StubModel())
    return trocr


@pytest.mark.parametrize(("cuda", "device"), [(True, "cuda"), (False, "cpu")])
def test_trocr_reader_defaults_to_cuda_when_available(monkeypatch, trocr, cuda, device):
    monkeypatch.setattr(trocr.torch.cuda, "is_available", lambda: cuda)

    reader = trocr.TrOCRReader("checkpoint")

    assert reader.device == reader.model.device == device


@pytest.mark.parametrize(("digits_only", "suppressed"), [(True, [0, 1, 5, 6, 7, 8]), (False, None)])
def test_trocr_reader_digits_only_suppresses_other_tokens(trocr, digits_only, suppressed):
    reader = trocr.TrOCRReader("checkpoint", device="cpu", digits_only=digits_only)

    assert reader.read([Image.new("RGB", (4, 4))]) == [Reading("12", 1.0)]
    suppress_tokens = reader.model.options["suppress_tokens"]
    assert (sorted(suppress_tokens) if suppress_tokens is not None else None) == suppressed


def test_trocr_reader_reads_temperature_of_checkpoint(trocr, tmp_path):
    (tmp_path / "temperature.json").write_text(json.dumps({"temperature": 2.0}))

    reader = trocr.TrOCRReader(str(tmp_path), device="cpu")
    reader.read([Image.new("RGB", (4, 4))])

    assert reader.temperature == 2.0
    assert all((scores == 2.0).all() for scores in reader.model.scores)


def test_resolve_temperature_defaults_to_1(tmp_path):
    assert readers.resolve_temperature(str(tmp_path)) == 1.0


def test_resolve_temperature_reads_file(tmp_path):
    (tmp_path / "temperature.json").write_text(json.dumps({"temperature": 2.5}))

    assert readers.resolve_temperature(str(tmp_path)) == 2.5


def test_resolve_temperature_param_overrides_file(tmp_path):
    (tmp_path / "temperature.json").write_text(json.dumps({"temperature": 2.5}))

    assert readers.resolve_temperature(str(tmp_path), 0.5) == 0.5


def test_resolve_temperature_rejects_non_positive(tmp_path):
    with pytest.raises(ValueError, match="temperature must be positive"):
        readers.resolve_temperature(str(tmp_path), 0)


@pytest.fixture
def crnn():
    """The CRNN module; skipped without the `ml` dependency group."""
    pytest.importorskip("torch")
    return pytest.importorskip("pv_ocr.readers.crnn")


def frame_log_probs(crnn, classes, probability=0.9):
    """`(frames, CTC_CLASSES)` log-probabilities that give each frame's class `probability`, the rest spread evenly."""
    import torch

    probs = torch.full((len(classes), crnn.CTC_CLASSES), (1 - probability) / (crnn.CTC_CLASSES - 1))
    for frame, cls in enumerate(classes):
        probs[frame, cls] = probability
    return probs.log()


@pytest.mark.parametrize("height_pooling", ["attention", "flatten"])
def test_crnn_gives_log_probs_per_frame_for_padded_batch(crnn, height_pooling):
    import torch

    model = crnn.CRNN(height_pooling).eval()
    batch, widths = crnn.pad_to_batch([torch.rand(1, crnn.CROP_HEIGHT, 32), torch.rand(1, crnn.CROP_HEIGHT, 80)])

    with torch.inference_mode():
        log_probs = model(batch, widths).log_softmax(dim=-1)

    assert widths.tolist() == [32, 80]
    assert crnn.frame_counts(widths).tolist() == [8, 20]
    assert log_probs.shape == (20, 2, crnn.CTC_CLASSES)


def test_crnn_attention_starts_as_mean_pooling(crnn):
    import torch

    model = crnn.CRNN("attention").eval()
    batch, widths = crnn.pad_to_batch([torch.rand(1, crnn.CROP_HEIGHT, 40)])

    with torch.inference_mode():
        _, weights = model(batch, widths, return_attention=True)

    assert weights.shape == (1, 4, 10)
    assert torch.allclose(weights, torch.full_like(weights, 0.25))


def test_crnn_flatten_has_no_attention_weights(crnn):
    import torch

    model = crnn.CRNN("flatten").eval()
    batch, widths = crnn.pad_to_batch([torch.rand(1, crnn.CROP_HEIGHT, 40)])

    with torch.inference_mode():
        _, weights = model(batch, widths, return_attention=True)

    assert weights is None


def test_crnn_rejects_unknown_height_pooling(crnn):
    with pytest.raises(ValueError, match="height_pooling must be one of attention, flatten"):
        crnn.CRNN("max")


def test_normalise_crop_scales_to_height_and_whole_frames(crnn):
    # 45 px wide at 64 high: 11.25 frames, rounded to 11.
    assert crnn.normalise_crop(Image.new("L", (45, 64))).shape == (1, 64, 44)
    # Half the height: the aspect ratio is kept.
    assert crnn.normalise_crop(Image.new("RGB", (100, 32))).shape == (1, 64, 200)


@pytest.mark.parametrize(("width", "expected"), [(8, 32), (1000, 384)])
def test_normalise_crop_clamps_width(crnn, width, expected):
    assert crnn.normalise_crop(Image.new("L", (width, 64))).shape[-1] == expected


def test_normalise_crop_makes_ink_high_and_paper_low(crnn):
    image = Image.new("L", (100, 64), 220)
    image.paste(30, (40, 10, 60, 50))

    pixels = crnn.normalise_crop(image)

    assert pixels[0, 32, 50] == pytest.approx(1.0)
    assert pixels[0, 2, 5] == pytest.approx(0.0)


def test_normalise_crop_does_not_amplify_noise_of_blank_crop(crnn):
    import numpy as np

    rng = np.random.default_rng(0)
    noise = rng.integers(-2, 3, (64, 100)).astype(np.uint8) + 200
    pixels = crnn.normalise_crop(Image.fromarray(noise, "L"))

    assert pixels.max() < 0.25


def test_normalise_crop_of_uniform_crop_is_all_paper(crnn):
    assert crnn.normalise_crop(Image.new("L", (100, 64), 180)).abs().max() == 0


def test_beam_search_digits_of_all_blank_frames_is_empty(crnn):
    assert crnn.beam_search_digits(frame_log_probs(crnn, [0] * 6), 6) == ""


def test_beam_search_digits_reads_digits(crnn):
    # Classes are the digit plus one.
    assert crnn.beam_search_digits(frame_log_probs(crnn, [0, 4, 4, 0, 6]), 5) == "35"


def test_beam_search_digits_keeps_repeated_digit_apart_with_blank(crnn):
    assert crnn.beam_search_digits(frame_log_probs(crnn, [2, 0, 2, 1]), 4) == "110"


def test_beam_search_digits_merges_repeated_digit_without_blank(crnn):
    assert crnn.beam_search_digits(frame_log_probs(crnn, [2, 2, 0, 3]), 4) == "12"


def test_beam_search_digits_ignores_frames_past_length(crnn):
    assert crnn.beam_search_digits(frame_log_probs(crnn, [2, 0, 3, 4]), 2) == "1"


def test_beam_search_digits_reads_at_most_4_digits(crnn):
    import torch

    # Six digits are written, so a reading within the limit must be an unlikely one.
    log_probs = frame_log_probs(crnn, [2, 0, 3, 0, 4, 0, 5, 0, 6, 0, 7])

    reading = crnn.beam_search_digits(log_probs, 11)

    assert len(reading) <= 4
    assert crnn.text_log_probability(log_probs[:, None], torch.tensor([11]), [reading]).exp().item() < 1e-3


def test_beam_search_digits_has_no_leading_zero(crnn):
    reading = crnn.beam_search_digits(frame_log_probs(crnn, [1, 0, 2, 0, 3]), 5)

    assert not reading.startswith("0")


def test_beam_search_digits_reads_lone_zero(crnn):
    assert crnn.beam_search_digits(frame_log_probs(crnn, [1, 0, 0]), 3) == "0"


def test_text_log_probability_sums_valid_alignments(crnn):
    import math

    import torch

    p1, pb = 0.3, 0.5
    probs = torch.full((2, 1, crnn.CTC_CLASSES), (1 - p1 - pb) / (crnn.CTC_CLASSES - 2))
    probs[:, 0, 0] = pb
    probs[:, 0, 2] = p1

    result = crnn.text_log_probability(probs.log(), torch.tensor([2]), ["1"])

    # The alignments are 1-blank, blank-1 and 1-1.
    assert result.item() == pytest.approx(math.log(p1 * pb + pb * p1 + p1 * p1))


def test_text_log_probability_is_infinite_when_frames_cannot_hold_text(crnn):
    import torch

    log_probs = torch.full((2, 1, crnn.CTC_CLASSES), 1 / crnn.CTC_CLASSES).log()

    result = crnn.text_log_probability(log_probs, torch.tensor([2]), ["11"])

    assert result.item() == -float("inf")


def test_text_log_probability_with_zero_infinity_gives_finite_gradient(crnn):
    import torch

    logits = torch.zeros((2, 1, crnn.CTC_CLASSES), requires_grad=True)

    result = crnn.text_log_probability(logits.log_softmax(dim=-1), torch.tensor([2]), ["11"], zero_infinity=True)
    result.sum().backward()

    assert result.item() == 0
    assert torch.isfinite(logits.grad).all()


@pytest.fixture
def checkpoint(crnn, tmp_path):
    """A randomly initialised, untrained checkpoint."""
    import torch

    torch.manual_seed(0)
    crnn.CRNN("flatten").save(tmp_path)
    return tmp_path


def frame_count_model(crnn):
    """A stand-in for the CRNN that reads the number of frames as a digit, with logits of 20."""
    import torch

    def model(batch, widths):
        logits = torch.zeros(batch.shape[-1] // crnn.PIXELS_PER_FRAME, len(widths), crnn.CTC_CLASSES)
        logits[:, :, 0] = 20.0
        for i, frames in enumerate(crnn.frame_counts(widths).tolist()):
            logits[0, i, 0] = 0.0
            logits[0, i, frames % 10 + 1] = 20.0
        return logits

    return model


def test_crnn_reader_reads_each_image_in_input_order(crnn, checkpoint):
    reader = crnn.CRNNReader(str(checkpoint), batch_size=2, device="cpu")
    reader.model = frame_count_model(crnn)

    readings = reader.read([Image.new("L", (width, 64)) for width in (64, 32, 48, 96, 40)])

    # 16, 8, 12, 24 and 10 frames; widths differ and batches of 2 are sorted by width.
    assert [reading.digits for reading in readings] == ["6", "8", "2", "4", "0"]
    assert all(reading.confidence > 0.99 for reading in readings)


def test_crnn_reader_reads_digits_or_nothing_with_confidence_in_range(crnn, checkpoint):
    reader = crnn.CRNNReader(str(checkpoint), device="cpu")

    for reading in reader.read([Image.new("L", (80, 64), 200)]):
        assert reading.digits == "" or reading.digits.isdigit()
        assert 0 <= reading.confidence <= 1


@pytest.mark.parametrize(("cuda", "device"), [(True, "cuda"), (False, "cpu")])
def test_crnn_reader_device_defaults_to_cuda_when_available(monkeypatch, crnn, checkpoint, cuda, device):
    monkeypatch.setattr(crnn.torch.cuda, "is_available", lambda: cuda)
    # No GPU to move the model to here.
    monkeypatch.setattr(crnn.nn.Module, "to", lambda self, to_device: self)

    assert crnn.CRNNReader(str(checkpoint)).device == device


def test_crnn_reader_reads_temperature_of_checkpoint(crnn, checkpoint):
    (checkpoint / "temperature.json").write_text(json.dumps({"temperature": 2.0}))

    assert crnn.CRNNReader(str(checkpoint), device="cpu").temperature == 2.0


def test_crnn_reader_higher_temperature_lowers_confidence(crnn, checkpoint):
    image = [Image.new("L", (80, 64))]
    readings = []
    for temperature in (1.0, 10.0):
        reader = crnn.CRNNReader(str(checkpoint), device="cpu", temperature=temperature)
        reader.model = frame_count_model(crnn)
        readings.append(reader.read(image)[0])

    sharp, flat = readings
    assert sharp.digits == flat.digits == "0"
    assert flat.confidence < sharp.confidence
