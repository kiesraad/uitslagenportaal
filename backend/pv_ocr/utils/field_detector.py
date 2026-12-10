"""A Faster R-CNN that finds the vote areas on a PV page, trained from scratch. Needs the backend's `ml` dependency
group."""

import json
from functools import partial
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np
import torch
from safetensors.torch import load_file, save_file
from torch import nn
from torchvision.models.detection import FasterRCNN
from torchvision.models.detection.anchor_utils import AnchorGenerator
from torchvision.models.detection.backbone_utils import resnet_fpn_backbone

from pv_ocr.utils.vote_tables import Box

FIELD_CLASSES = ("list", "count")
"""The kinds of area, as labels 1 and 2; 0 is the background."""
ANCHOR_SIZES = ((32,), (64,), (128,), (256,), (512,))
"""An anchor size per FPN level, P2 to P6, as the square root of its area in pixels."""
ANCHOR_ASPECT_RATIOS = (0.25, 0.4, 0.6)
"""Height over width: an area is 2.5 to 3.5 times as wide as it is high."""
NORM_GROUPS = 32
"""GroupNorm, as batches of a few pages are too small for BatchNorm, and FrozenBatchNorm2d, torchvision's default,
only suits pretrained weights."""
MAX_FIELDS_PER_PAGE = 200
MIN_FIELD_SCORE = 0.5
"""The least score of a detection taken as a field."""


class Field(NamedTuple):
    kind: str  # one of FIELD_CLASSES
    box: Box
    score: float


def page_tensor(gray: np.ndarray) -> torch.Tensor:
    """A grayscale page as the `(3, height, width)` floats the backbone takes, as it expects three channels."""
    return torch.from_numpy(gray).float().div(255).expand(3, -1, -1)


class FieldDetectionNetwork(nn.Module):
    """A ResNet-18 FPN Faster R-CNN, given pages scaled to `long_side`, which it then leaves as they are."""

    def __init__(self, long_side: int):
        super().__init__()
        self.config = {"long_side": long_side}
        backbone = resnet_fpn_backbone(
            backbone_name="resnet18",
            weights=None,
            norm_layer=partial(nn.GroupNorm, NORM_GROUPS),
            trainable_layers=5,
        )
        self.model = FasterRCNN(
            backbone,
            num_classes=len(FIELD_CLASSES) + 1,
            # The shorter side is never scaled up past it, so a page of `long_side` stays as it is.
            min_size=long_side,
            max_size=long_side,
            image_mean=[0.5] * 3,
            image_std=[0.25] * 3,
            rpn_anchor_generator=AnchorGenerator(ANCHOR_SIZES, (ANCHOR_ASPECT_RATIOS,) * len(ANCHOR_SIZES)),
            box_detections_per_img=MAX_FIELDS_PER_PAGE,
        )

    def forward(self, images: list[torch.Tensor], targets: list[dict] | None = None):
        """The losses of a training batch, given `targets`; else the `boxes`, `labels` and `scores` per page."""
        return self.model(images, targets)

    @torch.inference_mode()
    def detect(self, gray: np.ndarray) -> list[Field]:
        """The fields on a grayscale page, in its own pixels."""
        scale = self.config["long_side"] / max(gray.shape)
        small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        device = next(self.parameters()).device
        (found,) = self.eval()([page_tensor(small).to(device)])
        fields = []
        for (x0, y0, x1, y1), label, score in zip(
            (found["boxes"] / scale).tolist(), found["labels"].tolist(), found["scores"].tolist()
        ):
            if score >= MIN_FIELD_SCORE:
                box = (round(x0), round(y0), round(x1 - x0), round(y1 - y0))
                fields.append(Field(FIELD_CLASSES[label - 1], box, score))
        return fields

    def save(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "config.json").write_text(json.dumps(self.config))
        save_file(self.state_dict(), directory / "model.safetensors")

    @classmethod
    def load(cls, directory: Path) -> "FieldDetectionNetwork":
        model = cls(**json.loads((directory / "config.json").read_text()))
        model.load_state_dict(load_file(directory / "model.safetensors"))
        return model
