# ML data

Data for training and evaluating the OCR models. Every directory here is tracked with DVC and stored in the
`uitslagenportaal-mlops` bucket; git only holds its `.dvc` file. See
[pv-ocr.md](../../docs/pv-ocr.md#access-to-the-dvc-remote) for access to the remote.

DVC runs in the `ml` compose service, from `ml/`:

```bash
docker compose exec ml dvc pull                                 # everything
docker compose exec ml dvc pull data/testdata/GR2026/0228-ede   # part of a directory
```

| Path                | Contents                                                                   | Made by                              |
|---------------------|----------------------------------------------------------------------------|--------------------------------------|
| `testdata/`         | PVs, mostly scanned, with the 510b EMLs                                    | hand, `dvc add`                      |
| `tocs.json`         | The table of contents of each PV in `testdata/`, or `null`                 | `toc` stage                          |
| `orientations.json` | The rotation of each vote page of the OCR models                           | `orientations`                       |
| `crops/`            | A crop of each handwritten number, with its 510b value                     | `extract_crops`                      |
| `split/`            | The crops for training, validation and testing                             | `split`                              |
| `models/`           | The trained number readers                                                 | `train_hf`, `train_crnn_*`           |
| `evaluation/`       | The scores of each number reader on the test split, and the attention maps | `evaluate_readers`, `attention_maps` |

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
the counts A–J and the votes per candidate. `pv_ocr/utils/vote_tables.py` finds where they are written. Gemeenten fill
in the templates differently, so a page is first turned upright and then tries each layout: digit boxes in a ruled
table, then a gray or black column of candidate numbers. The counts are found by their printed description ("Blanco
stemmen", "Totaal lijst 3"), read with Tesseract. Crops are named `<election>/<pv>/p<page>_<field>.png`, the field
being `A`…`J`, `E.<list>` or `L<list>-<candidate>`.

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
its row or field, and a third of its height below it, as many write on the bottom line; part of a neighbouring number
can show at the top or bottom.

`crops.csv` lists every crop found, but only the ones with `saved` true are on disk, as many would go unused: the
changed crops of a corrigendum, the written crops of the other models, and a share of their blank ones, `extract_crops.blank`
in `params.yaml`, chosen by a hash of the path so a rerun saves the same ones. It must leave enough blank crops for
`split.blank`. The unsaved rows stay in the CSV, as `split` needs them. `x`, `y`, `width` and `height` are the area on
the deskewed page, without the padding a crop adds.

`pages.csv` lists each vote page detection ran on, so a field detector can be trained on whole pages:
- `areas`: the crops it has in `crops.csv`.
- `past_list`: rows found past the list's last candidate, which have no crop.
- `missed`: fields without an area: rows in tables left out as short, or counts not found.
- `rotation`: the degrees the upright page was turned by to deskew it (0 on count pages, which are not deskewed).
- `estimated`: tables whose right border was estimated rather than found.
- `left_out`: why the page has no crops, if so.

Pages where the fields cannot be placed reliably are skipped, and a PV where many counts that are not 0 come out blank is
left out: it was matched to the wrong stembureau, or holds pages of another model. A table found only as its header
row is left out too. The detectors don't use the 510b, as they also run where there is none; `extract_crops` then
checks what they found against it and against the PV's other pages: a candidate table with fewer rows than the list
has candidates left is left out, as a missed row shifts the candidates below it, and so is a candidate page whose areas
are over a quarter narrower, or lower or higher, than those on the PV's other candidate pages. All of these are
logged, and so is a table whose right border was estimated rather than found. Crops
stop at the "Bijlage voor een experiment met een nieuw stembiljet" (Noordoostpolder), whose layout differs. For a trial
run on a few PVs, with each page drawn with its areas:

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

The `field_labels` stage writes the pages the field detector is trained on to `field-labels/`, with `labels.json`
listing each page and its areas:
- **Pages:** every vote page with an area for every field the 510b has on it (`missed` 0 and not left out in
  `pages.csv`). Each is written deskewed as `extract_crops` placed its areas, scaled to `field_labels.long-side`.
- **Areas:** the rule-based detectors' areas, until a page is corrected by hand. A count area reaches 12% of the page
  width left of its label box, as `CountFieldDetector` places it; many templates have no digit boxes to go by. Count
  areas that overlap are cut at the middle, and on Na 14-2 Bijlage 1 each starts where most on its page do, past the
  printed original. On a list page the rows past the list's last candidate are labelled as the next candidates where
  the detectors find them like the labelled rows: at their pitch, with printed borders, and a whole table beside a
  full one level with it. The rows of a table below its last area are labelled too, up to its 25th, and so is a whole
  table past the list that has no area, where their candidate number is printed, found by contrast in the cell left of
  the boxes; its position comes from the median offset and width of that column on at least two other pages of the
  same gemeente and model that have it labelled, without failures or drawn by hand, and a pitch from the detectors or
  the page's own rows is needed. Rows past the list whose number is not printed are dropped. `past_list` counts the
  rows the detectors found and numbered past the list; every row labelled this way counts off it, so rows that are
  labelled are not ignored, and a table the detectors placed or the template has, left without labels, is always
  ignored. A table with fewer than five 510b-labelled rows and further rows is moved onto its row lines (the detector's
  rows below a short first row lie a few pixels high), where the lines are visible and the shift is at least 5 pixels.
  The rows of a whole table from the template are snapped one by one to the row lines in their column, except its
  first, where lines are clearly visible; without visible lines they lie level with the table before. A later table
  the detectors made over 5% wider than the first is cut at its right border. Then a table over 10 pixels wider than
  the narrowest table on its page is cut at a clear border near that width, and a table with no 510b-labelled row is
  moved, its width kept, to the border of the grey number column at its left, where a clear edge lies within reach and
  the move is at least 6 pixels. A table whose rows stop before its 25th is filled up to it where its bottom border,
  the thick line under the 25th row, lies a pitch away per row, and most of the numbers beside the added rows are
  printed; the rows are spread evenly from the last area to just above the border. A table with a 25th row and no
  visible row lines is moved onto that border: the rows below the first move together by the distance from the row's
  bottom to just above the border, between 10% and 12.5% of a row height, which corrects the detector's rows lying a
  constant few pixels high there. On a votes-cast page the `E.<list>` rows between the last one in the 510b and `E`
  are labelled where their `E.<list>` is printed.
  A detector-placed count area is then corrected per row, in four steps.

  *Grid.* Its right side moves to the left border of the grey or black label cell beside it (where that is found), its
  left side to the outer line of the printed digit grid, where the grid is found and its box count (4; for votes-cast 4
  or 5; for differences 3 or 4) is clear from the line one box further left. The grid's lines are first sought in every
  row; where that fails, on a page of at least 3 rows, the lines (faint or dashed ones too) count where they show in 70%
  of the rows, and the line left of the grid in at most 20%. A grid that is a solid frame (contrast 20) with faint lines
  between its boxes (0.8 on average) and none further left, of exactly one box count, is found as well, also on pages of
  two rows. On an admitted-voters page a line one box further left makes the grid 5 boxes only if it shows in 70% of the
  rows within 3 pixels of the pitch, is at least 1.5 times as dark as the grid's own lines (a solid frame, where they
  are dotted or thin) and no line follows one box further. Otherwise it is of the original grid of a template that
  prints the original and corrected counts side by side, and the grid stays 4 boxes.

  *Original values (Na14-1).* Some Na14-1 print the original counts as typeset digits in a column left of the grid. A
  grid of 5 boxes or more whose leftmost box holds ink in 70% of the rows and has a line under half as dark as the
  others is that column, and loses it; where no grid is found otherwise, 4 lines in every row with such a box give it.

  *Differences rows.* On a differences page each row's top and bottom go to the darkest ruled line within 0.4 of a row
  height, if every one finds one; a ruled line is dark in 80% of the columns across the box, which a line of text is
  not.

  *Straight sides.* The left and the right sides of each block are put on one straight line, as tilted as the printed
  grid lines left of the rows are (level without 5 lines found), except a side of a labelled row more than 12 pixels
  off it; the added `E.<list>` rows always go on it.

  The total `E` is put on its black label box. Pages where nothing is found keep their areas. A count page is
  not deskewed, and its cell borders can lie on a tilted line that the detectors' boxes do not follow, or on pale
  cells that the rows hardly show. On a count of five rows or more the line that the strip of cells votes for is
  fitted to the printed lines at the borders; where the rows find under half of the cells, or their own borders lie
  on a tilted line, the rows follow it, and so do the added `E.<list>` rows. `E` and `H` are put on their black label
  boxes. The detectors' row pitch and first row may lie a few pixels off the printed rows, and the error builds up down
  a block: the `E.<list>` rows and `E`, `F` and `G` are then spread evenly between the block's printed top border and
  its bottom border, where both lie within 0.3 pitch of the rows' ends, are clear, move an end by over 4 pixels and put
  more of the rows on a row line. Where the list goes on below its last row, only its top is kept and the pitch is
  fitted to the row lines.
  Added rows are placed at the pitch fitted to the row lines; on a count page, which is not deskewed, they follow the
  skew of their column, and on a list page they take its median x. Rows without an area are `ignored`, and training
  paints them over, so they are not learnt as background: the remaining rows past the list's last candidate, down to
  the printed height (the rows of the longest table, 25 when the page has only one) where a detector stops short of
  it. The subtotal boxes stay background. A count page has no ignored rows: the gaps between its areas hold a "+ tel op"
  line, the question text between I and J, or blank paper, and are background.
- **List totals:** a list page's total box ("Totaal lijst") is labelled `L<list>-total`, class `count` (a `list` box
  would be taken for the next candidate). It lies right of the only band across the page, at least half its width, below
  the tables and in the lower 40% of the page (it lies at 0.85 to 0.92): black, grey below 190, or else 35 grey levels
  darker than the paper; the box is on the band's height. Its right border is the nearer of the end of the last vertical
  line in a chain of at least two, at most 2.3 digit boxes apart and from two digit boxes right of the band, and the end
  of the top and bottom edge lines, where they agree. It does not lie beyond the right edge of the page's right table by
  more than 0.15 of a row's width (0.4 of the edge of the PDF's other two-table pages, for a page with one table, as
  scans shift); where no border is found within that on a page with two tables, the box ends at the edge. A border only
  found beyond it, as at a page's margin, makes the box unclear. The box measures 3.5 to 7.2 of the rows' digit boxes (4
  or 5 boxes, or a plain box). Where the model prints the original count before it (Na14-2-B1), the box takes the rows'
  width at the right, 7 to 8.5 digit boxes in all, with no fallback to the edge. A page where the band or border is not
  found clearly, such as an Na14-2-B1 scan without printed cells, or a template whose band is a short bar (Haarlem,
  Zandvoort), has none by that rule. A box that is unclear or over 10% off the median width of its gemeente and model is
  ignored instead.

  Where no total is usable, the box after a *filled bar* is taken, which the total has and the subtotal does not: the
  total bar is black or grey all through, a subtotal a white box with a border. It is the only bar of the darkest level
  that has one below the tables, in the lower 40% of the page, of the rows' height, at least 2 digit boxes long (the
  label cells of unlabelled rows are narrower) and 70% dark over its outline (a subtotal box has under 20%, text inside
  the bar included); black, grey (under 190) or light grey (12 levels under the paper). The box after it is searched as
  above, where it may be narrower (2.5 to 7.2 digit boxes), or 7 to 8.5 where an original count is printed before it
  (the box then takes the rows' width at the right, as for Na14-2-B1). A model that prints the originals gets no other
  box, so that its original count's box is never taken for the total (Den Helder's Na14-2-B1, whose correction boxes
  are too faint to find, stays without). The search goes no further right than the right table's edge plus 0.15 of a
  row's width, so that the printed text in the margin is not taken for the box's border; the edge is the page's own,
  else the median of its gemeente and model's two-table pages. A filled box stands if at least 3 pages of its gemeente
  and model have one of its width within 10%. The rule's own total, and a copied one, win over it. A candidate page
  with none at all has the strip below its rows, across its right table, to the page's bottom ignored too, so that a
  total there is not learnt as background; templates that print no total are ignored there for nothing. Pages drawn by
  hand get it too.

  `total-labels.json` lists, by page, the total box in page pixels as the field detector predicts it, for the pages
  where the box is not found: `copy_predictions.py --totals-only` writes it for the pages tagged `copy-total`, and a plain
  run adds the total of each page it copies there, leaving it out of the entry. `field_labels` takes it as
  `L<list>-total` where it finds no clear total itself; a total found wins, and a page where the two differ is logged.
- **Splits:** the split of each gemeente in `split`, so the field detector is held out on the same gemeenten as the
  CRNN. The pages `check_areas` checks are marked `checked`, and training leaves them out.

The count alone doesn't catch an area placed wrongly where the count is right, such as a table started a row high.
`field_labels` checks each page the detectors placed (`label_checks.py`) and marks it `doubtful`, with why:
- **List pages:** within each table, an area starting or ending off its column, of another height than the others,
  or a step to the next row off the table's pitch, such as a last row that takes in the subtotal; a candidate below a
  later one; an overlap.
- **Count pages:** an area ending off the label boxes of its run of rows, of another height or width than the others,
  or overlapping the next.

Training leaves the doubtful pages out. Some are right, such as a row printed higher for a name on two lines; that
costs a page, not a wrong label. `check_field_labels` draws contact sheets of them, many to an image, to look through
quickly, and lists them in `doubtful.csv` by sheet and place:

```bash
docker compose exec ml python -m scripts.check_field_labels      # to data/field-label-checks
```

Browse the pages in FiftyOne to find wrong areas, and tag them, as with the crops:

```bash
uv run ml/scripts/browse_field_labels.py                         # http://localhost:5151
uv run ml/scripts/browse_field_labels.py --view borders --estimated --take 200
uv run ml/scripts/browse_field_labels.py --view doubtful --doubtful
uv run ml/scripts/browse_field_labels.py --view hand --hand            # the pages of area-labels.json
uv run ml/scripts/browse_field_labels.py --export-tags tagged-pages.json
```

`--export-tags` writes the tagged pages as `area-labels.json` takes them: the areas in the pixels of the page
`extract_crops` rendered, turned by its `rotation`, with each field named. Correct the areas there and add the pages
to `area-labels.json`; a page in it replaces what the detectors placed on it. A page drawn from scratch gives its model
and content, and leaves out `rotation` when it is drawn upright. Its `past_list` rows are labelled where the detectors
find them and ignored otherwise; `"label_past_list": false` ignores them all, for rows printed without a number.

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

The votes-cast and differences crops of N 10-2 are in `train` only: the 510b holds the recount of the gemeentelijk
stembureau, which differs from what the stembureau wrote in about 5% of them, nearly always by 1 or 2.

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
