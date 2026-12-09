import argparse
import csv
import json
import logging
import os
import random
import shutil
from pathlib import Path

import mlflow
import torch
from dvc import api
from mlflow.exceptions import MlflowException
from PIL import Image
from pv_ocr.readers import digit_suppress_tokens, to_digits
from transformers import (
    EarlyStoppingCallback,
    Seq2SeqTrainer,
    Seq2SeqTrainingArguments,
    TrOCRProcessor,
    VisionEncoderDecoderModel,
)
from transformers.trainer_utils import get_last_checkpoint

from scripts.tracking import discard_stale_checkpoints, set_experiment, set_tags, split_md5

EXPERIMENT = "number-reader-training"
MAX_NEW_TOKENS = 8  # as `TrOCRReader` generates
CHECKPOINT_ROOT = Path("data/train-checkpoints")
"""Outside the stage's out, which DVC deletes before a run, so an interrupted run resumes; git ignores it."""

logger = logging.getLogger(__name__)


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("split", help="The output of split")
    parser.add_argument("crops", help="The output of extract_crops")
    parser.add_argument("output")
    return parser.parse_args()


def labels(tokenizer, text: str) -> list[int]:
    """The tokens the decoder should generate after its start token for `text`, then EOS: the pre-trained model
    generates no BOS there, so a blank crop is EOS alone."""
    return tokenizer(text, add_special_tokens=False).input_ids + [tokenizer.eos_token_id]


class Crops(torch.utils.data.Dataset):
    """The crops of a split, or a fixed random `sample` of them, as pixel values and the labels of their `text`."""

    def __init__(self, crops_csv: Path, crops: Path, processor: TrOCRProcessor, sample: int | None = None, seed=0):
        rows = list(csv.DictReader(crops_csv.open()))
        self.rows = random.Random(seed).sample(rows, sample) if sample and sample < len(rows) else rows
        self.crops = crops
        self.processor = processor

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index: int) -> dict:
        row = self.rows[index]
        with Image.open(self.crops / row["path"]) as image:
            pixels = self.processor(images=image.convert("RGB"), return_tensors="pt").pixel_values[0]
        return {"pixel_values": pixels, "labels": labels(self.processor.tokenizer, row["text"])}


def collate(batch: list[dict]) -> dict:
    """Stack a batch, padding the labels with -100, which the loss ignores."""
    return {
        "pixel_values": torch.stack([item["pixel_values"] for item in batch]),
        "labels": torch.nn.utils.rnn.pad_sequence(
            [torch.tensor(item["labels"]) for item in batch], batch_first=True, padding_value=-100
        ),
    }


def exact_match(tokenizer, predictions, label_ids) -> float:
    """The share of generated readings whose digits are the label's `text`, as `TrOCRReader` reads them."""
    texts = []
    for ids in (predictions, label_ids):
        # The Trainer pads labels, and predictions of unequal length, with -100.
        ids = ids.copy()
        ids[ids == -100] = tokenizer.pad_token_id
        texts.append(tokenizer.batch_decode(ids, skip_special_tokens=True))
    return sum(to_digits(predicted) == label for predicted, label in zip(*texts)) / len(texts[1])


def main():
    """Fine-tune a TrOCR checkpoint on the train split, keep the epoch that reads a sample of the validate split
    best, and log the run to MLflow."""
    params = api.params_show()
    train = params["train_hf"]
    args = get_args()
    set_experiment(EXPERIMENT)

    split, crops, output = Path(args.split), Path(args.crops), Path(args.output)
    checkpoints = CHECKPOINT_ROOT / train["name"]
    discard_stale_checkpoints(checkpoints, train)
    last_checkpoint = get_last_checkpoint(checkpoints)
    if last_checkpoint:
        logger.info("Resuming from %s", last_checkpoint)

    processor = TrOCRProcessor.from_pretrained(train["checkpoint"], revision=train["revision"])
    # The Trainer reloads checkpoints without `from_pretrained`'s key mapping, leaving out the encoder.
    if last_checkpoint:
        model = VisionEncoderDecoderModel.from_pretrained(last_checkpoint)
    else:
        model = VisionEncoderDecoderModel.from_pretrained(train["checkpoint"], revision=train["revision"])
    tokenizer = processor.tokenizer
    # The loss shifts the labels right as generation starts, which only the generation config says.
    model.config.decoder_start_token_id = model.generation_config.decoder_start_token_id
    model.config.pad_token_id = model.generation_config.pad_token_id
    # Validation reads as the `digits_only` reader does.
    model.generation_config.suppress_tokens = digit_suppress_tokens(tokenizer)
    model.generation_config.use_cache = True

    # MLflow is reached through a port-forward that can drop; once the model is saved, that must not fail the
    # stage, also when closing the run.
    saved = False
    try:
        with mlflow.start_run(run_name=train["name"]) as run:
            set_tags(
                {
                    "split_md5": split_md5(),
                    "gpu": torch.cuda.get_device_name() if torch.cuda.is_available() else "cpu",
                    "instance_type": os.environ.get("INSTANCE_TYPE", "local"),
                }
            )
            mlflow.log_params({f"train.{name}": value for name, value in train.items()})
            trainer = Seq2SeqTrainer(
                model=model,
                args=Seq2SeqTrainingArguments(
                    output_dir=str(checkpoints),
                    num_train_epochs=train["epochs"],
                    learning_rate=train["learning-rate"],
                    per_device_train_batch_size=train["batch-size"],
                    per_device_eval_batch_size=train["batch-size"],
                    warmup_steps=train["warmup-ratio"],  # below 1, a share of the training steps
                    weight_decay=train["weight-decay"],
                    seed=train["random-seed"],
                    bf16=torch.cuda.is_available(),
                    dataloader_num_workers=params["jobs"],
                    eval_strategy="epoch",
                    save_strategy="epoch",
                    # The training loss every 100 steps, for progress in MLflow during an epoch of thousands of steps.
                    logging_strategy="steps",
                    logging_steps=100,
                    save_total_limit=1,
                    load_best_model_at_end=True,
                    metric_for_best_model="exact_match",
                    predict_with_generate=True,
                    generation_max_length=1 + MAX_NEW_TOKENS,
                    report_to=["mlflow"],
                ),
                data_collator=collate,
                train_dataset=Crops(split / "train.csv", crops, processor),
                eval_dataset=Crops(
                    split / "validate.csv", crops, processor, train["validate-crops"], train["random-seed"]
                ),
                compute_metrics=lambda p: {"exact_match": exact_match(tokenizer, p.predictions, p.label_ids)},
                callbacks=[EarlyStoppingCallback(early_stopping_patience=train["patience"])],
            )
            trainer.train(resume_from_checkpoint=last_checkpoint)

            # Not `trainer.model`: the Trainer's own reload of the best checkpoint leaves out the encoder.
            model = VisionEncoderDecoderModel.from_pretrained(trainer.state.best_model_checkpoint)
            # The reader sets the suppression and the length, so the saved model reads as the pre-trained one does.
            model.generation_config.suppress_tokens = None
            model.generation_config.max_length = None
            model.save_pretrained(output)
            processor.save_pretrained(output)
            (output / "training_run.json").write_text(json.dumps({"run_id": run.info.run_id}))
            shutil.rmtree(checkpoints)
            saved = True
            mlflow.log_metric("best_exact_match", trainer.state.best_metric)
    except MlflowException as error:
        if not saved:
            raise
        logger.warning("MLflow unreachable after the model was saved: %s", error)

    logger.info("%s: best validation exact match %.3f", train["name"], trainer.state.best_metric)


if __name__ == "__main__":
    main()
