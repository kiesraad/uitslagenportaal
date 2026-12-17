import argparse
import csv
import json
import logging
import re
import zlib
from collections import Counter
from functools import lru_cache, partial
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np
from dvc import api
from PIL import Image
from pyeml_bindings import Eml510
from pypdf import PdfReader

from file_import.utils.file_handler import build_xml_parser
from mainsite.utils.utils import parallel_map
from pv_ocr.management.commands.classify_pvs import collect_pdfs
from pv_ocr.utils.ocr import letters_only, ocr, open_pdf, pdf_file, render_page
from pv_ocr.utils.orientation import turn, upright
from pv_ocr.utils.pv_classifier import (
    PDF_METADATA_KEYS,
    PvClassifier,
    pv_model_short_form,
)
from pv_ocr.utils.pv_toc import LIST_CONTENTS, PageContent
from pv_ocr.utils.vote_tables import (
    BorderedTableDetector,
    Box,
    CountFieldDetector,
    Detection,
    GrayColumnDetector,
    VoteAreaDetector,
    is_blank,
)
from region.models import parse_station_number
from scripts.ocr_models import OCR_MODELS

logger = logging.getLogger(__name__)

CORRIGENDUM_MODELS = {"Na14-1", "Na14-2-B1"}
"""A corrigendum is labelled from the last 510b: the `_correctie<n>` of the session that made it, or the first 510b
where the gemeentelijk stembureau made it before setting its counts."""
ATTACHED_MODELS = {"N10-1", "N10-2"}
"""Some gemeenten attach the original PV to a corrigendum, after it."""
PRINTED_ORIGINALS_MODELS = {"Na14-2-B1"}
"""The models that print the original count before each field."""
MAX_BLANK_SHARE = 0.1
"""The share of counts that are not 0 but blank above which a PV is left out; most PVs have none."""
CANDIDATE_DETECTORS = [BorderedTableDetector(), GrayColumnDetector(), GrayColumnDetector(level=200)]
"""Each layout a candidate page tries, as gemeenten fill in the templates differently; the one placing the most wins.

Faint row lines can cut a table of digit boxes short. Digit boxes are the more specific, so they win a tie, as with a
layout one row off, whose extra row falls past the last candidate."""
COUNT_DETECTOR = CountFieldDetector()
CANDIDATES_PER_TABLE = 25
MIN_PAGES_TO_COMPARE = 3
"""Candidate pages a PV needs before one is compared with the others."""
MAX_SIZE_DEVIATION = 0.25
"""How much a candidate page's areas can be narrower, or lower or higher, than the PV's median. Wider can be another
layout of the same PV: a list printed with wider boxes."""
BOTTOM_PADDING = 0.35
"""Many write on the bottom line of a row, so digits run into the row below, by up to a third of a row; seldom above."""
RIGHT_PADDING = 0.25
"""A vote can run over the right border of its table, into empty paper or the margin of the next table.

A count ends at its label box, which is printed."""

COUNT_REASONS = {
    "A": "geldige stempassen",
    "B": "geldige volmachtbewijzen",
    "C": "geldige kiezerspassen",
    "D": "toegelaten kiezers",
    "F": "blanco",
    "G": "ongeldig",
    "I": "meer getelde stembiljetten",
    "J": "minder getelde stembiljetten",
}
CSV_FIELDS = [
    "path",
    "pdf",
    "model",
    "page",
    "content",
    "field",
    "label",
    "text",
    "blank",
    "changed",
    "saved",
    "x",
    "y",
    "width",
    "height",
]
"""`x`…`height` are the area on the deskewed page, without the padding a saved crop adds."""
PAGE_CSV_FIELDS = [
    "pdf",
    "page",
    "model",
    "content",
    "areas",
    "past_list",
    "missed",
    "rotation",
    "estimated",
    "left_out",
]
"""Each vote page detection ran on. `past_list` are rows found past the list's last candidate, and `missed` the fields
in tables left out as short or counts not found: fields on the page without an area in `crops.csv`. `rotation` is the
degrees `rotate` turned the upright page by to deskew it. `left_out` is why the page has no crops, if so."""


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("dir")
    parser.add_argument("tocs", help="The JSON-file the toc stage wrote")
    parser.add_argument("orientations", help="The JSON-file the orientations stage wrote")
    parser.add_argument("output")
    parser.add_argument("--glob", default="**/*.pdf", help="The PDFs in `dir` to crop, for a trial run")
    parser.add_argument("--debug", help="Write each page with the found areas drawn on it to this directory")
    parser.add_argument("--exclusions", help="The JSON-file of PVs and pages to leave out, each with its reason")
    return parser.parse_args()


def load_exclusions(path: Path) -> dict[str, dict]:
    """The exclusions by PDF path relative to `dir`: `pages` (all when missing) and `reason`."""
    return {exclusion["pdf"]: exclusion for exclusion in json.loads(path.read_text())}


def eml_version(path: Path) -> int:
    """0 for the original 510b, n for `_correctie<n>`."""
    match = re.search(r"_correctie(\d+)\.eml\.xml$", path.name)
    return int(match.group(1)) if match else 0


# The PVs of a gemeente share its 510bs, which take about a second each to parse.
@lru_cache(maxsize=4)
def station_counts(path: Path) -> dict[int, dict[str, int]]:
    """The counts of each stembureau in a 510b, by its number."""
    eml = build_xml_parser().parse(path, Eml510)
    stations = {}
    for contest in eml.count.election.contests.contest:
        for unit in contest.reporting_unit_votes:
            stations.setdefault(parse_station_number(unit.reporting_unit_identifier.id), unit_counts(unit))
    return stations


def read_counts(path: Path, stembureau: str) -> dict[str, int] | None:
    """The counts of the stembureau in a 510b, keyed by field: `A`…`J`, `E.<list>` and `L<list>-<candidate>`."""
    return station_counts(path).get(int(stembureau)) if stembureau.isdigit() else None


def unit_counts(unit) -> dict[str, int]:
    counts = {}
    list_number = None
    for selection in unit.selection:
        if selection.affiliation_identifier:
            list_number = int(selection.affiliation_identifier.id)
            counts[f"E.{list_number}"] = selection.valid_votes
        elif selection.candidate:
            counts[f"L{list_number}-{int(selection.candidate.candidate_identifier.id)}"] = selection.valid_votes
    reasons = {votes.reason_code.value: votes.value for votes in [*unit.rejected_votes, *unit.uncounted_votes]}
    counts |= {field: reasons[code] for field, code in COUNT_REASONS.items() if code in reasons}
    counts["E"] = unit.total_counted
    counts["H"] = unit.total_counted + reasons.get("blanco", 0) + reasons.get("ongeldig", 0)
    return counts


def count_fields(content: PageContent, counts: dict[str, int]) -> list[str]:
    """The fields of a count page, top to bottom."""
    match content:
        case PageContent.ADMITTED_VOTERS:
            return [field for field in "ABCD" if field in counts]
        case PageContent.VOTES_CAST:
            lists = sorted(int(field[2:]) for field in counts if field.startswith("E."))
            return [f"E.{number}" for number in lists] + ["E", "F", "G", "H"]
        case PageContent.DIFFERENCES:
            return ["I", "J"]
    return []


class Extraction(NamedTuple):
    rows: list[dict]  # a CSV row per number
    pages: list[dict]  # a page CSV row per vote page


class PageAreas(NamedTuple):
    """The areas found on a page."""

    page: np.ndarray  # deskewed
    areas: list[tuple[str, Box]]
    tables: int  # candidate tables
    rotation: float  # degrees the upright page was turned by to deskew it
    estimated: int  # tables whose right border was estimated
    past_list: int  # rows found past the list's last candidate
    missed: int  # counts not found


class Placement(NamedTuple):
    """The candidates one detector places on a page."""

    detector: VoteAreaDetector
    detection: Detection
    areas: list[tuple[str, Box]]  # of the candidates on the list
    rows: int  # rows numbered as candidates, also past the last one on the list
    tables: int


def candidate_areas(
    gray: np.ndarray, tables: list[list[Box]], entry: dict, tables_before: int, counts: dict
) -> tuple[list[tuple[str, Box]], int, int] | None:
    """The field and area of each candidate on the page, the number of rows numbered as candidates, and the number of
    tables; None when two tables were taken for one column, which would give their rows the same candidates."""
    # The right-hand table holds the next candidates, also when the left one is not found.
    columns = [int(table[0][0] > 0.6 * gray.shape[1]) for table in tables]
    areas = []
    for column, table in zip(columns, tables):
        before = (tables_before + column) * CANDIDATES_PER_TABLE
        # One row where the list has more candidates is the header row ("Stemmen"), found without the rows below.
        if len(table) == 1 and f"L{entry['list_number']}-{before + 2}" in counts:
            logger.info("Page %s: only a header row found for candidate %d on, left out", entry["page"], before + 1)
            continue
        # A subtotal row can be taken for a 26th.
        areas += [
            (f"L{entry['list_number']}-{before + row}", area)
            for row, area in enumerate(table[:CANDIDATES_PER_TABLE], 1)
        ]
    if len({field for field, _ in areas}) < len(areas):
        return None
    # Rows past the last candidate are empty.
    return [(field, area) for field, area in areas if field in counts], len(areas), max(columns, default=-1) + 1


def short_tables(areas: list[tuple[str, Box]], list_number: int, counts: dict) -> dict[int, str]:
    """The candidate tables on a page, by their index in the list, with fewer rows than the 510b has candidates left,
    and how many. A missed row shifts the candidates below it, and a table started too low those of all its rows."""
    candidates = sum(1 for field in counts if field.startswith(f"L{list_number}-"))
    rows = Counter(candidate_table(field) for field, _ in areas)
    short = {}
    for table, found in sorted(rows.items()):
        expected = min(CANDIDATES_PER_TABLE, candidates - table * CANDIDATES_PER_TABLE)
        if found < expected:
            short[table] = f"{found} of {expected} rows"
    return short


def candidate_table(field: str) -> int:
    """The index in its list of the table a candidate's field (`L<list>-<candidate>`) is in."""
    return (int(field.split("-")[1]) - 1) // CANDIDATES_PER_TABLE


def off_size_pages(rows: list[dict]) -> dict[int, str]:
    """The candidate pages whose areas are much narrower, or lower or higher, than those on the PV's other candidate
    pages, with why: their areas take in part of a box or row, or miss one."""
    sizes = {}
    for page in {row["page"] for row in rows if PageContent(row["content"]) in LIST_CONTENTS}:
        areas = [row for row in rows if row["page"] == page]
        sizes[page] = (np.median([row["width"] for row in areas]), np.median([row["height"] for row in areas]))
    if len(sizes) < MIN_PAGES_TO_COMPARE:
        return {}
    width, height = (np.median([size[i] for size in sizes.values()]) for i in (0, 1))
    off = {}
    for page, (w, h) in sizes.items():
        if w < (1 - MAX_SIZE_DEVIATION) * width or abs(h - height) > MAX_SIZE_DEVIATION * height:
            off[page] = f"areas {w:.0f}×{h:.0f} against {width:.0f}×{height:.0f} on the other pages"
    return off


def pick_detection(found: list[Placement]) -> Placement:
    """The placement with most areas, on a tie a bordered table first, then one with fewer estimated right borders.

    Shaded rows can widen an estimated border. A gray level that numbers more rows wins only if its areas are as large:
    the other level may have missed a row, or this one stopped at a box line."""

    def size(placement: Placement) -> tuple[float, ...]:
        return tuple(float(np.median([box[i] for _, box in placement.areas])) for i in (2, 3))

    most = max(len(placement.areas) for placement in found)
    tied = [placement for placement in found if len(placement.areas) == most]
    best = max(tied, key=lambda p: (isinstance(p.detector, BorderedTableDetector), -p.detection.estimated))
    if isinstance(best.detector, BorderedTableDetector) or not most:
        return best
    fuller = [
        placement
        for placement in tied
        if placement.rows > best.rows and all(abs(a - b) <= 0.1 * b for a, b in zip(size(placement), size(best)))
    ]
    return max(fuller, key=lambda placement: placement.rows, default=best)


def page_areas(gray: np.ndarray, entry: dict, tables_before: int, counts: dict, model: str) -> PageAreas:
    """The field and area of each number on the page; no areas when the page doesn't match."""
    content = PageContent(entry["content"])
    if content in LIST_CONTENTS:
        found = []
        for detector in CANDIDATE_DETECTORS:
            detection = detector.detect(gray)
            if (result := candidate_areas(detection.page, detection.tables, entry, tables_before, counts)) is not None:
                found.append(Placement(detector, detection, *result))
        if not found:
            logger.info("Page %s: two tables in one column", entry["page"])
            return PageAreas(gray, [], 0, 0.0, 0, 0, 0)
        best = pick_detection(found)
        detection = best.detection
        if detection.estimated:
            logger.info("Page %s: right border estimated for %d table(s)", entry["page"], detection.estimated)
        return PageAreas(
            detection.page,
            best.areas,
            best.tables,
            detection.rotation,
            detection.estimated,
            best.rows - len(best.areas),
            0,
        )

    fields = count_fields(content, counts)
    areas = COUNT_DETECTOR.detect(gray, fields, originals=model in PRINTED_ORIGINALS_MODELS)
    # I and J differ in one word, méér or minder; one found alone may well be the other.
    if content == PageContent.DIFFERENCES and len(areas) < len(fields):
        areas = []
    if len(areas) < len(fields):
        logger.info("Page %s: counts %s not found", entry["page"], sorted(set(fields) - {field for field, _ in areas}))
    return PageAreas(gray, areas, 0, 0.0, 0, 0, len(fields) - len(areas))


def attached_model(gray: np.ndarray) -> str | None:
    """The model in the footer of a page, if it is one of an original PV attached to a corrigendum."""
    footer = Image.fromarray(gray[int(0.85 * gray.shape[0]) :])
    models = {pv_model_short_form(code) for code in PvClassifier.find_model_codes(ocr(footer))}
    return next(iter(models & ATTACHED_MODELS), None)


def experiment_bijlage(gray: np.ndarray) -> bool:
    """Whether the page starts the "Bijlage voor een experiment met een nieuw stembiljet", which has its own layout."""
    header = letters_only(ocr(Image.fromarray(gray[: int(0.2 * gray.shape[0])])))
    return "experiment" in header and "stembiljet" in header


def draw(gray: np.ndarray, areas: list[tuple[str, Box]]) -> np.ndarray:
    image = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    for field, (x, y, w, h) in areas:
        cv2.rectangle(image, (x, y), (x + w, y + h), (0, 0, 255), 2)
        cv2.putText(image, field, (x + 4, y + 24), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 0, 0), 2)
    return image


def is_saved(row: dict, blank_share: float) -> bool:
    """Whether to save the crop: a corrigendum's changed ones, else the written ones and a stable share of the blank
    ones, which `split` samples from."""
    if row["model"] in CORRIGENDUM_MODELS:
        return row["changed"] is True
    return not row["blank"] or zlib.crc32(row["path"].encode()) / 2**32 < blank_share


def extract(
    pdf: Path,
    toc: list[dict] | None,
    rotations: dict[str, int] | None,
    excluded_pages: dict[int, str] | None = None,
    *,
    root: Path,
    output: Path,
    debug: Path | None,
    blank_share: float,
) -> Extraction:
    """Return the rows for the CSV of each number on the vote pages of the PDF, and of each vote page; write the
    saved crops.

    `excluded_pages` are left out by reason, after detection, so a list continued on them keeps its table count."""
    relative = pdf.relative_to(root).as_posix()

    def page_upright(image: Image.Image, page: int) -> np.ndarray:
        gray = np.asarray(image)
        # A page outside the orientations stage, as in a trial run, gets Tesseract's orientation check here.
        stored = (rotations or {}).get(str(page))
        return upright(gray) if stored is None else turn(gray, stored)

    try:
        metadata = PdfReader(pdf).metadata or {}
        model = metadata.get(PDF_METADATA_KEYS["model"])
        if model not in OCR_MODELS or not toc:
            return Extraction([], [])
        stembureau = metadata[PDF_METADATA_KEYS["stembureau"]]
        emls = sorted(pdf.parent.glob("*.eml.xml"), key=eml_version)
        if not emls:
            logger.warning("%s: no 510b", relative)
            return Extraction([], [])
        corrigendum = model in CORRIGENDUM_MODELS
        eml = emls[-1] if corrigendum else emls[0]
        counts = read_counts(eml, stembureau)
        # A corrigendum is only filled in where it differs from the original.
        original = read_counts(emls[0], stembureau) if corrigendum and len(emls) > 1 else None
        if counts is None:
            logger.warning("%s: stembureau %s not in %s", relative, stembureau, eml.name)
            return Extraction([], [])

        rows, pages, crops, skipped, list_tables = [], {}, [], [], {}
        # The model of an original PV attached to the corrigendum, from its first page on.
        attached = None
        crop_dir = output / pdf.relative_to(root).with_suffix("")
        with open_pdf(pdf_file(pdf)) as document:
            for entry in toc:
                content = PageContent(entry["content"])
                list_number = entry.get("list_number")
                # The experiment bijlage is the last two pages, or the last page alone; the TOC misreads its second.
                if content == PageContent.UNKNOWN:
                    if entry["page"] < len(toc) - 1:
                        continue
                    image = render_page(document[entry["page"] - 1])
                    if image is not None and experiment_bijlage(page_upright(image, entry["page"])):
                        logger.info("Page %s: experiment bijlage, rest skipped", entry["page"])
                        break
                    continue
                if content in LIST_CONTENTS:
                    if not list_number:
                        continue
                elif not count_fields(content, counts):
                    continue

                image = render_page(document[entry["page"] - 1])
                if image is None:
                    continue
                gray = page_upright(image, entry["page"])
                if corrigendum and not attached and (attached := attached_model(gray)):
                    logger.info("Page %s: %s attached", entry["page"], attached)
                    # Skip it where it was also scanned on its own.
                    if any(pdf.parent.glob(f"*_{attached}_*_SB{stembureau}.pdf")):
                        break
                    list_tables = {}
                page_model, page_counts = (attached, original or counts) if attached else (model, counts)
                # A list continues on the next page with its next table of candidates. A PV can also hold a list
                # twice; a new list page starts over when the list has no more candidates to continue with.
                tables_before = list_tables.get(list_number, 0)
                if (
                    content == PageContent.CANDIDATE_VOTES
                    and f"L{list_number}-{tables_before * CANDIDATES_PER_TABLE + 1}" not in page_counts
                ):
                    tables_before = 0
                gray, areas, tables, rotation, estimated, past_list, missed = page_areas(
                    gray, entry, tables_before, page_counts, page_model
                )
                if list_number:
                    list_tables[list_number] = tables_before + tables
                page = pages[entry["page"]] = {
                    "pdf": relative,
                    "page": entry["page"],
                    "model": page_model,
                    "content": entry["content"],
                    "areas": len(areas),
                    "past_list": past_list,
                    "missed": missed,
                    "rotation": round(rotation, 3),
                    "estimated": estimated,
                    "left_out": "" if areas else "no areas found",
                }
                if not areas:
                    skipped.append(entry["page"])
                    continue
                if content in LIST_CONTENTS and (short := short_tables(areas, list_number, page_counts)):
                    for table, reason in short.items():
                        logger.info("Page %s: %s in table %d of the list, left out", entry["page"], reason, table + 1)
                    kept = [(field, area) for field, area in areas if candidate_table(field) not in short]
                    page["areas"], page["missed"] = len(kept), len(areas) - len(kept)
                    areas = kept
                    if not areas:
                        page["left_out"] = "short tables"
                        skipped.append(entry["page"])
                        continue
                if debug:
                    cv2.imwrite(str(debug / f"{pdf.stem}_p{entry['page']}.png"), draw(gray, areas))
                for field, (x, y, w, h) in areas:
                    path = crop_dir / f"p{entry['page']}_{field}.png"
                    right = x + w + (round(RIGHT_PADDING * h) if content in LIST_CONTENTS else 0)
                    row = {
                        "path": path.relative_to(output).as_posix(),
                        "pdf": relative,
                        "model": page_model,
                        "page": entry["page"],
                        "content": entry["content"],
                        "field": field,
                        "label": page_counts[field],
                        "blank": is_blank(gray[y : y + h, x : x + w]),
                        "changed": "" if original is None or attached else counts[field] != original.get(field),
                        "x": x,
                        "y": y,
                        "width": w,
                        "height": h,
                    }
                    # What a reader should read: nothing where the field is blank.
                    row["text"] = "" if row["blank"] else str(row["label"])
                    row["saved"] = is_saved(row, blank_share)
                    rows.append(row)
                    if row["saved"]:
                        crops.append((path, gray[y : y + h + round(BOTTOM_PADDING * h), x:right]))
        if off := off_size_pages(rows) | (excluded_pages or {}):
            for page, reason in sorted(off.items()):
                logger.info("Page %s: %s, left out", page, reason)
                if page in pages:
                    pages[page]["left_out"] = reason
            skipped += sorted(off)
            rows = [row for row in rows if row["page"] not in off]
            kept = {row["path"] for row in rows}
            crops = [(path, crop) for path, crop in crops if path.relative_to(output).as_posix() in kept]
        # Where many counts are blank that the 510b says are not, the PV was matched to the wrong stembureau, or its
        # pages to the wrong model. A corrigendum leaves unchanged counts blank, so cannot tell.
        nonzero = [row for row in rows if row["label"] and row["model"] not in CORRIGENDUM_MODELS]
        if len(nonzero) >= 10 and sum(row["blank"] for row in nonzero) > MAX_BLANK_SHARE * len(nonzero):
            logger.warning("%s: too many blank counts that are not 0, left out", relative)
            return Extraction([], [page | {"left_out": "too many blank counts"} for page in pages.values()])
        crop_dir.mkdir(parents=True, exist_ok=True)
        for path, crop in crops:
            cv2.imwrite(str(path), crop)
        logger.info("%s: %d crops, %d saved, pages skipped: %s", relative, len(rows), len(crops), skipped or "none")
        return Extraction(rows, list(pages.values()))
    except Exception as exc:  # noqa: BLE001
        logger.error("%s: %s", relative, exc)
        return Extraction([], [])


def main():
    """Crop each handwritten number on the vote pages of the OCR models in `dir` into `output`, with `crops.csv`
    listing each crop and its value in the 510b, and `pages.csv` each vote page; only the crops `saved` marks are
    written."""
    params = api.params_show()
    args = get_args()
    root, output = Path(args.dir), Path(args.output)
    debug = Path(args.debug) if args.debug else None
    if debug:
        debug.mkdir(parents=True, exist_ok=True)
    tocs = json.loads(Path(args.tocs).read_text())
    orientations = json.loads(Path(args.orientations).read_text())
    exclusions = load_exclusions(Path(args.exclusions)) if args.exclusions else {}
    pdfs = []
    for pdf in collect_pdfs([root], args.glob):
        exclusion = exclusions.get(pdf.relative_to(root).as_posix())
        if exclusion and "pages" not in exclusion:
            logger.info("%s: %s, left out", pdf.relative_to(root).as_posix(), exclusion["reason"])
        else:
            pdfs.append(pdf)
    output.mkdir(parents=True, exist_ok=True)

    with parallel_map(params["jobs"]) as run:
        found = run(
            partial(extract, root=root, output=output, debug=debug, blank_share=params["extract_crops"]["blank"]),
            pdfs,
            [tocs.get(pdf.relative_to(root).as_posix()) for pdf in pdfs],
            [orientations.get(pdf.relative_to(root).as_posix()) for pdf in pdfs],
            [
                dict.fromkeys(exclusion["pages"], exclusion["reason"])
                if (exclusion := exclusions.get(pdf.relative_to(root).as_posix()))
                else None
                for pdf in pdfs
            ],
        )
        with (
            (output / "crops.csv").open("w", newline="") as crops_file,
            (output / "pages.csv").open("w", newline="") as pages_file,
        ):
            crops_writer = csv.DictWriter(crops_file, CSV_FIELDS)
            pages_writer = csv.DictWriter(pages_file, PAGE_CSV_FIELDS)
            crops_writer.writeheader()
            pages_writer.writeheader()
            for rows, pages in found:
                crops_writer.writerows(rows)
                pages_writer.writerows(pages)


if __name__ == "__main__":
    main()
