# ML data

Data for training and evaluating the OCR models. Every directory here is tracked with DVC and stored in the
`uitslagenportaal-mlops` bucket; git only holds its `.dvc` file. See
[pv-ocr.md](../../docs/pv-ocr.md#access-to-the-dvc-remote) for access to the remote.

DVC runs in the `ml` compose service, from `ml/`:

```bash
docker compose exec ml dvc pull                                 # everything
docker compose exec ml dvc pull data/testdata/GR2026/0228-ede   # part of a directory
```

| Path                | Contents                                                                   | Made by                                            |
|---------------------|----------------------------------------------------------------------------|----------------------------------------------------|
| `testdata/`         | PVs, mostly scanned, with the 510b EMLs                                    | hand, `dvc add`                                    |
| `tocs.json`         | The table of contents of each PV in `testdata/`, or `null`                 | `toc` stage                                        |
| `orientations.json` | The rotation of each vote page of the OCR models                           | `orientations`                                     |
| `field-labels/`     | The vote pages with their areas, for training the field detector           | `field_labels.py`, `dvc add`                       |
| `crops/`            | A crop of each handwritten number, with its 510b value                     | `extract_crops`                                    |
| `split/`            | The crops for training, validation and testing                             | `split`                                            |
| `models/`           | The trained number readers and field detector                              | `train_hf`, `train_crnn_*`, `train_field_detector` |
| `evaluation/`       | The scores of each number reader on the test split, and the attention maps | `evaluate_readers`, `attention_maps`               |

## testdata

Processen-verbaal (PVs), mostly scanned, for testing the OCR in two ways: reading the handwritten vote counts, checked
against the 510b EML of the gemeente, and determining the table of contents, i.e. what each page of a PV holds. Which
of the two a PV serves follows from its model (see [Purposes](#purposes)). Only the Kiesraad models of November 2025
are included. How the generated PVs are made is in [pv-ocr.md](../../docs/pv-ocr.md).

### Contents

| Model             | OCR | TOC | GR2026 | TK2025 |   PVs | Gemeenten |
|-------------------|:---:|:---:|-------:|-------:|------:|----------:|
| N 10-1            | Yes | Yes |    690 |        |   690 |        43 |
| N 10-2            | Yes |     |  1,467 |        | 1,467 |        67 |
| Na 14-1           | Yes | Yes |    130 |        |   130 |        23 |
| Na 14-2 Bijlage 1 | Yes | Yes |     24 |      4 |    28 |        13 |
| Na 31-2 Bijlage 1 | Yes | Yes |  1,263 |        | 1,263 |        58 |
| Na 14-2           |     | Yes |     14 |        |    14 |        14 |
| Na 31-1           |     | Yes |     44 |        |    44 |        44 |
| Na 31-2           |     | Yes |     55 |        |    55 |        55 |
| P 22-2            |     | Yes |    109 |        |   109 |       109 |
| **Total**         |     |     |  3,796 |      4 | 3,800 |       144 |

The TK2025 Na 14-2 Bijlage 1 PVs are generated from the template and the EMLs, and filled in by ourselves.

### Purposes

The model in a file name tells what a PV is for:

- **OCR** of handwritten vote counts (#520): the models whose counts are handwritten. The EML of the gemeente holds the
  numbers they should read.
- **TOC**, the table of contents of a PV (#513): the models with a page or more per list, printed or handwritten. They
  need no EML.

O 7, P 1f-1 and P 22-1 also have pages per list, but no PVs of their November 2025 layout exist yet. Select a purpose
by model in the file name, e.g. `classify_pvs ml/data/testdata --glob "**/GR2026_Na31-2_*.pdf"`. Printed models are PVs of a gemeentelijk
or centraal stembureau, so their names have no `_SB<n>`, and their folder may hold no EML.

### Layout

Files are grouped as `<election>/<code>-<slug>/` and each PV is named after the PV classifier's convention, e.g.
`GR2026_N10-2_0228-ede_SB1.pdf`. The 510b EMLs sit next to the PVs; corrected ones are named `_origineel`,
`_correctie1`, `_correctie2`, … in order. A generated PV has a txt listing, per page, each number written in.

### Adding PVs

Put the files in place following the layout, update the tables above, then:

```bash
docker compose exec ml dvc add data/testdata
docker compose exec ml dvc push
git add ml/data/testdata.dvc ml/data/README.md
```

The files are hardlinked to the DVC cache and read-only; run `dvc unprotect` on a file before changing it.

## crops

The `extract_crops` stage crops each handwritten number on the vote pages of the OCR models, as `tocs.json` finds them:
the counts A–J, the votes per candidate and each list's total. A page is first turned upright; the field detector
(`models/field-detector`, see [field-labels](#field-labels)) then finds the areas on it, and
`pv_ocr/utils/field_areas.py` names them from the page alone. The crops come from the upright page, not deskewed: nearly
all scans lean by under a degree (median 0.15°), and the CRNN is trained on crops turned by up to 3°. A candidate is
numbered by position: tables by column, rows top to bottom, 25 to a table. A count is named by its printed description
("Blanco stemmen", "Totaal lijst 3"), read with Tesseract. The single count box on a list page is the list's total,
cropped where the list ends. Crops are named `<election>/<pv>/p<page>_<field>.png`, the field being `A`…`J`, `E.<list>`,
`L<list>-<candidate>` or `L<list>-total`, labelled with the 510b's `E.<list>`. The model runs on the GPU when there is
one, else on the CPU.

`--areas rules` places the areas with the rule-based detectors in `pv_ocr/utils/vote_tables.py` instead, to compare:
each candidate page tries each layout (digit boxes in a ruled table, then a gray or black column of candidate numbers),
deskews each list page on what it finds, and finds no list totals.

Turning a page upright takes Tesseract's orientation check, over a third of the time of `extract_crops`, so the
`orientations` stage stores the rotation of each page in `orientations.json`, and a change to the detectors reruns only
`extract_crops`. A page missing from it, as in a trial run with another `--glob`, is checked on the spot.

`crops.csv` lists each crop with its PV, model, page, field and `label`, the value in the 510b. That is the first 510b,
which holds the counts the gemeentelijk stembureau set; for a corrigendum (Na 14-1, Na 14-2 Bijlage 1) it is the last
`_correctie<n>`, if any. Some gemeenten attach the original N 10 PV to a Na 14-1; its pages, recognised by the model in
their footer, are labelled from the first 510b as that N 10 model, or left out where the N 10 PV is in `testdata/` too.
`blank` says whether the area holds no writing. On N 10 and Na 31-2 Bijlage 1 a blank area means 0; a corrigendum
leaves a count blank when it did not change, so a blank crop of a corrigendum says nothing about its label. For a
corrigendum, `changed` says whether the count differs from the `_origineel`. `text` is what a reader should read:
`""` for a blank crop, else the label, also where 0 is written as a dash, so a reader learns to tell nothing written
from a written 0. With centrale stemopneming (N 10-2) the stembureau enters nothing in the tally software, so the 510b 
holds the count of the gemeentelijk stembureau rather than what is written; split leaves N 10-2 out. A crop covers
its row or field, a tenth of its height above it and a third below it, as many write on the bottom line; part of a
neighbouring number can show at the top or bottom. A candidate's crop also takes in a quarter of its height at the
right, and a list total's a tenth.

`crops.csv` lists every crop found, but only the ones with `saved` true are on disk, as many would go unused: the
changed crops of a corrigendum, the written crops of the other models, and a share of their blank ones, `extract_crops.blank`
in `params.yaml`, chosen by a hash of the path so a rerun saves the same ones. It must leave enough blank crops for
`split.blank`. The unsaved rows stay in the CSV, as `split` needs them. `x`, `y`, `width` and `height` are the area on
the page turned by its `rotation` in `pages.csv`, without the padding a crop adds.

`pages.csv` lists each vote page detection ran on, so a field detector can be trained on whole pages:
- `areas`: the crops it has in `crops.csv`.
- `past_list`: rows found past the list's last candidate, which have no crop.
- `missed`: fields without an area: rows in tables left out as short, or counts not found.
- `rotation`: the degrees the upright page was turned by to deskew it; only `--areas rules` deskews, on list pages, so
  it is 0 elsewhere.
- `estimated`: tables whose right border was estimated rather than found.
- `left_out`: why the page has no crops, if so.

Pages where the fields cannot be placed reliably are skipped, and a PV where many counts that are not 0 come out blank is
left out: it was matched to the wrong stembureau, or holds pages of another model. A table found only as its header
row is left out too, and with the field detector a table that misses a row or is not level with the table beside it.
The detectors don't use the 510b, as they also run where there is none; `extract_crops` then checks what they found
against it and against the PV's other pages: a candidate table with fewer rows than the list has candidates left is
left out, as a missed row shifts the candidates below it, and so is a candidate page whose areas are over a quarter
narrower, or lower or higher, than those on the PV's other candidate pages. Every list page of a PV takes up as many
tables as the most found on any list page of its model (an attached original counts on its own), so a table missed as
a whole is left out as short, and the pages after it keep their numbers. All of these are logged, and so is a table
whose right border was estimated rather than found. Crops stop at the "Bijlage voor een experiment met een nieuw
stembiljet" (Noordoostpolder), whose layout differs. For a trial run on a few PVs, with each page drawn with its areas:

```bash
docker compose exec ml python -m scripts.extract_crops data/testdata data/tocs.json data/orientations.json /tmp/crops \
    --glob "GR2026/0059-achtkarspelen/*SB1.pdf" --debug /tmp/debug
```

A change to the detectors easily moves areas on pages of another layout. `area-checks.json` holds pages whose areas were
checked by eye, a few of each layout and the ones a fix was made for; `check_areas` runs `extract` on them and fails a
page whose areas no longer overlap the approved ones by at least 0.8 (intersection over union), drawing it with
`--debug`. Run it after every change; `--approve` stores the areas found now for pages checked by eye.

```bash
docker compose exec ml python -m scripts.check_areas --debug /tmp/check-debug
```

`exclusions.json` lists PVs, or `pages` of them, whose crops don't match their 510b, each with its `reason`;
`extract_crops` leaves them out. Most are N 10-1 PVs of a stembureau whose result the gemeentelijk stembureau corrected
or recounted, as its Na 31-1 says in 1.2.1 ("Uitslag gecorrigeerd?") or 1.2.2: the 510b holds the corrected count, the
N 10-1 the stembureau's own. The `pages` listed are pages whose counts are written beside or across the boxes, whose
paper adds up but differs from the 510b, or whose areas the detectors place wrongly. A misfiled PV or page is fixed in
the test data instead.

To check crops by hand, browse them with their labels in [FiftyOne](https://docs.voxel51.com/), filter on model, field,
label or `blank`, and tag the wrong ones. FiftyOne needs OpenCV 4, so it runs on the host in an environment of its own,
from the repository root:

```bash
uv run ml/scripts/browse_crops.py --sample 5000     # http://localhost:5151; --browser opens it
uv run ml/scripts/browse_crops.py                   # the same crops again, with their tags
uv run ml/scripts/browse_crops.py --all             # with the crops left out of every split
uv run ml/scripts/browse_crops.py --export-tags tagged.csv
```

The dataset is kept between starts; after `extract_crops` has run again, `--reload` loads the crops it saved. To browse
another set of crops, such as a trial run, give it a dataset of its own with `--name`, so the tags of `crops` stay.

Once `split` has run, each crop has a `split` field, `train`, `validate` or `test`, or empty when `split` left it out,
and each split has a saved view of that name, kept in step on every start, so these names can't hold a selection.
The browser then opens the `train` view. The crops `split` leaves out keep the label of their 510b, also where the
crop does not show it, as with the counts of an original PV that its corrigendum corrected (see [split](#split)). `--all` shows them too, and `--split` limits the crops of a `--view` to one split.

To measure how many labels are wrong, check a fixed random set: `--view` saves it under a name in the dataset, and
prints how many of its crops carry each tag. The same name opens it again, with the tags given; `--reload` drops both,
and the same options then select the same crops again.

```bash
uv run ml/scripts/browse_crops.py --view n10-2-check --model N10-2 --content votes-cast --written --take 200
uv run ml/scripts/browse_crops.py --view n10-2-check
uv run ml/scripts/browse_crops.py --view test-check --split test --written --take 500
```

## field-labels

`scripts/field_labels.py` prepares the training data for the field detector: it writes the pages to `field-labels/`,
with `labels.json` listing each page and its areas. It is a fixed set, tracked with `dvc add` rather than made by a
stage: `extract_crops` places its areas with the detector trained on it, so a stage would train the detector on its own
output, and DVC does not allow the cycle. The rules below are in `scripts/field_labels.py`, with their thresholds as
constants.

Its pages, and the hand entries of `area-labels.json`, are on the page as the rule-based detectors deskewed it. So
curating needs the rules' crops in `crops-rules/`, which no stage writes: `field_labels.py`, `browse_field_labels.py`
and `copy_predictions.py` read them, as `crops/` holds the field detector's, on the upright page. They need only its
`crops.csv` and `pages.csv`, copied from the last rules-mode `crops/` or written with `--areas rules` as below. Run the
script on them, then `dvc add data/field-labels` again and commit the `.dvc` file:

```bash
docker compose exec ml python -m scripts.extract_crops data/testdata data/tocs.json data/orientations.json \
    data/crops-rules --exclusions data/exclusions.json --areas rules
docker compose exec ml python -m scripts.field_labels data/testdata data/orientations.json data/crops-rules data/split \
    data/field-labels --hand-labels data/area-labels.json --checks data/area-checks.json \
    --total-labels data/total-labels.json
docker compose exec ml dvc add data/field-labels
```
- **Pages:** every vote page with an area for every field the 510b has on it (`missed` 0 and not left out in
  `pages.csv`), turned by its `rotation` as `extract_crops` placed its areas, and scaled to `field_labels.long-side`. A
  page in `area-labels.json`, drawn or corrected by hand, replaces what the detectors placed on it.
- **Areas:** the rule-based detectors' areas, made to fit the printed form:
  - A count area reaches 12% of the page width left of its label box, as `CountFieldDetector` places it, since many
    templates have no digit boxes to go by. Where the digit grid is found, it is snapped to the grid and the label
    cell; the rows of a block are put on one straight line, and on a few templates on the ruled lines.
  - On a list page, the rows past the list's last candidate are labelled where their candidate number is printed, at
    the table's pitch and snapped to its row lines, up to the 25th row. A whole table the detectors missed is placed
    from the same gemeente and model's other pages. Tables are cut to a common width at a clear border.
  - Rows that cannot be labelled are `ignored`: training paints them over, so they are not learnt as background. A
    count page has none; the gaps between its areas are background.
- **List totals:** a list page's "Totaal lijst" box is labelled `L<list>-total`, class `count` (a `list` box would be
  taken for the next candidate). It is the box after the page-wide band, or else after a filled black or grey bar,
  below the tables. Its width must agree with the other pages of its gemeente and model; an unclear box is ignored, and
  a page without a total has the strip where it would be ignored. `total-labels.json` adds the field detector's
  predicted box where the rules find none: `copy_predictions.py --totals-only` writes it for the pages tagged
  `copy-total`.
- **Splits:** each gemeente's split in `split`, so the field detector is held out on the same gemeenten as the CRNN.
  The pages `check_areas` checks are marked `checked`, and training leaves them out.

An area can be placed wrongly where the count is right, such as a table started a row high. `field_labels` therefore
checks each page the detectors placed (`label_checks.py`) and marks it `doubtful`, with the reason: on a list page an
area off its column, height or the table's pitch, a candidate below a later one, or an overlap; on a count page an
area off the label boxes of its rows, of another size, or overlapping the next. Training leaves the doubtful pages
out; some are right, which costs a page rather than adding a wrong label.

Browse the pages in FiftyOne to find wrong areas and tag them, as with the crops; `--view doubtful --doubtful` shows the
doubtful pages:

```bash
uv run ml/scripts/browse_field_labels.py                         # http://localhost:5151
uv run ml/scripts/browse_field_labels.py --view borders --estimated --take 200
uv run ml/scripts/browse_field_labels.py --view doubtful --doubtful
uv run ml/scripts/browse_field_labels.py --view hand --hand            # the pages of area-labels.json
uv run ml/scripts/browse_field_labels.py --export-tags tagged-pages.json
```

`--export-tags` writes the tagged pages as `area-labels.json` takes them: the areas in the pixels of the page
`extract_crops` rendered, turned by its `rotation`, with each field named. Correct the areas there and add the pages to
`area-labels.json`. A page drawn from scratch gives its model and content, and leaves out `rotation` when drawn
upright. Its `past_list` rows are labelled where the detectors find them and ignored otherwise;
`"label_past_list": false` ignores them all, for rows printed without a number.

## split

The `split` stage writes `train.csv`, `validate.csv` and `test.csv`, listing crops as `crops.csv` does, in the shares
of `params.yaml`, with the `md5` of each crop's PNG, so the split changes whenever a crop it lists does; the stages
after it depend on the split alone. It splits by gemeente, so no handwriting is in two splits, and puts each model in every split. Half
the crops are blank, nearly all 0, so only `split.blank` of them is kept, as a share of the written crops. A blank crop
whose label isn't 0 is left out: the PV and the 510b disagree, or the area was placed wrong.

A corrigendum is filled in only where a count changed, and its other fields may well be empty or show stray marks
`blank` misses, so only its `changed` crops are kept; with a single 510b none are. Where a count changed, the
`_origineel` holds the count from before the correction, which the original PV of that stembureau says, so its crop is
kept. Where the counts are equal, or there is a single 510b, the first 510b may hold the correction already, as when the
gemeentelijk stembureau made the corrigendum before setting its counts, so an original PV of the same stembureau,
attached or on its own, leaves out the fields its corrigendum filled in.

The crops labelled 0 of four Haarlem PVs are left out of `train`: a slash through a column of empty rows means 0 there,
but looks like a 1 in the crop of one row.

## models

The `train_hf` stage writes a fine-tuned model to `models/<name>/`, `name` being `train_hf.name` in `params.yaml`: the
weights, the processor that prepares a crop for them, and `training_run.json` with the ID of its MLflow run. This
folder is the model; MLflow logs only how it was trained. `TrOCRReader` loads it by its path as the `checkpoint`.
The `train_crnn_<variant>` stages write a CRNN to `models/crnn-<variant>/` for each variant in `train_crnn.variants`:
`config.json`, `model.safetensors`, `temperature.json` and `training_run.json`, loaded by `CRNNReader`.
[pv-ocr.md](../../docs/pv-ocr.md#training-a-number-reader) describes the training.

## evaluation

The `evaluate_readers` stage runs each reader in `evaluate.readers` of `params.yaml` over the test split, and writes its
scores to `evaluation/<reader>/`; the `evaluate_trained` stage does the same for the readers in `evaluate.trained`, of a
model in `models/`. It reads a sample of `evaluate.pages` whole pages, spread evenly over the models. A model with fewer
pages than its share, such as the corrigenda, is read whole; `null` reads the whole split. A reader that reads nothing
scores as 0, which is what a blank area means outside the corrigenda. A reader can set its own `pages`: the readers
ending in `-full` set `pages: null`, which reads the whole split, where the sampling error of `macro/exact_match` is
under a point, to compare a trained reader with `trocr-base-full`. `trocr-base-digits` is the pre-trained model allowed
to read digits alone, which shows how much of a trained reader's gain that constraint brings.

| File              | Contents                                                                                  |
|-------------------|-------------------------------------------------------------------------------------------|
| `metrics.json`    | The scores per model, pooled (`all`), and as the mean over the models (`macro`)           |
| `per_group.csv`   | The same scores as a table, a row per model, `all` and `macro`                            |
| `misreads.csv`    | Each crop read wrongly, with its label, the reading and its confidence, surest first      |
| `calibration.csv` | Per model and confidence bin, the crops, their mean confidence and their accuracy         |
| `confusion.csv`   | Per model, how often each digit is read as each other one; `∅` is a missed or extra digit |

The scores are `exact_match`, the share of numbers read right, also for the blank and written crops apart;
`page_exact_match`, the share of pages with every number of the split right, which holds only a few of their blank
crops; `digit_error_rate`, `confusion_1_7` and `confusion_7_1` from the confusion matrix of the written crops; `ece`,
the expected calibration error; `blank_recall`, the share of blank crops read as nothing; and `blank_precision`, the
share of readings of nothing that were blank. Compare readers on `macro`, the unweighted mean over the models: the
pooled scores lean towards the models with most numbers per page, such as Na 31-2 Bijlage 1. A model with fewer crops
in the sample than `evaluate.macro-min-crops` is scored, but left out of `macro`; `models` says how many count. The
same scores, files and a heatmap of each confusion matrix are logged to MLflow, in the experiment `number-readers`.
