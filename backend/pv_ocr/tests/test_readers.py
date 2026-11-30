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
    with pytest.raises(ValueError, match="Unknown reader 'nope'; known are trocr"):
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


def test_trocr_reader_temperature_defaults_to_1(trocr, tmp_path):
    assert trocr.TrOCRReader(str(tmp_path), device="cpu").temperature == 1.0


def test_trocr_reader_rejects_temperature_not_above_0(trocr):
    with pytest.raises(ValueError, match="temperature must be positive"):
        trocr.TrOCRReader("checkpoint", device="cpu", temperature=0)
