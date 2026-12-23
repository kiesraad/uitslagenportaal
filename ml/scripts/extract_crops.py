import argparse
import csv
import json
import logging
import multiprocessing
import re
import zlib
from collections import Counter
from functools import cache, lru_cache, partial
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np
import torch
from dvc import api
from PIL import Image
from pyeml_bindings import Eml510
from pypdf import PdfReader

from file_import.utils.file_handler import build_xml_parser
from mainsite.utils.utils import parallel_map
from pv_ocr.management.commands.classify_pvs import collect_pdfs
from pv_ocr.utils.field_areas import (
    CANDIDATES_PER_TABLE,
    COUNT_DETECTOR,
    RIGHT_TABLE_SHARE,
    ListPageTables,
    count_names,
    list_tables,
    list_total,
    multi_row_table_count,
    number_tables,
    table_count,
    table_ranges,
)
from pv_ocr.utils.field_detector import FieldDetectionNetwork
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
TOTAL_SUFFIX = "-total"
"""Ends the name of the field of a list's total, `L<list>-total`, labelled with the 510b's `E.<list>`."""
PDFS_PER_PROGRESS_LINE = 100
"""How many PDFs come back between two progress lines."""
MIN_PAGES_TO_COMPARE = 3
"""Candidate pages a PV needs before one is compared with the others."""
MAX_SIZE_DEVIATION = 0.25
"""How much a candidate page's areas can be narrower, or lower or higher, than the PV's median. Wider can be another
layout of the same PV: a list printed with wider boxes."""
TOP_PADDING = 0.1
"""As a share of the row's height, like the other paddings. Some digits start above their row."""
BOTTOM_PADDING = 0.35
"""Many write on the bottom line of a row, so digits run into the row below, by up to a third of a row."""
RIGHT_PADDING = 0.25
"""A vote can run over the right border of its table, into empty paper or the margin of the next table.

A count ends at its label box, which is printed."""
TOTAL_RIGHT_PADDING = 0.1
"""Less than RIGHT_PADDING: a list's total runs over its thick border, seldom further."""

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
"""`x`…`height` are the area on the page turned by `rotation` in `pages.csv`, without the padding a saved crop adds."""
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
degrees `rotate` turned the upright page by to deskew it: only the rule-based detectors deskew, on list pages; the field
detector's crops come from the upright page, as the CRNN is trained on turned crops. `left_out` is why the page has no
crops, if so."""


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("dir")
    parser.add_argument("tocs", help="The JSON-file the toc stage wrote")
    parser.add_argument("orientations", help="The JSON-file the orientations stage wrote")
    parser.add_argument("output")
    parser.add_argument("--glob", default="**/*.pdf", help="The PDFs in `dir` to crop, for a trial run")
    parser.add_argument("--debug", help="Write each page with the found areas drawn on it to this directory")
    parser.add_argument("--exclusions", help="The JSON-file of PVs and pages to leave out, each with its reason")
    add_area_args(parser)
    return parser.parse_args()


def add_area_args(parser: argparse.ArgumentParser):
    parser.add_argument(
        "--areas",
        choices=["detector", "rules"],
        default="detector",
        help="Place the areas with the field detector, or with the rule-based detectors to compare",
    )
    parser.add_argument("--field-detector", default="data/models/field-detector", help="The field detector's directory")


def field_detector_path(args: argparse.Namespace) -> Path | None:
    """The directory of the field detector to place the areas with; None for the rule-based detectors."""
    return Path(args.field_detector) if args.areas == "detector" else None


@cache
def field_detector(path: Path) -> FieldDetectionNetwork:
    """The field detector, loaded once per worker process; on a GPU if there is one."""
    device = "cuda" if torch.cuda.is_available() else "cpu"
    # The workers already run in parallel, and more threads each only compete, also for the CPU's share of the work on
    # a GPU.
    if multiprocessing.parent_process():
        torch.set_num_threads(1)
    return FieldDetectionNetwork.load(path).to(device)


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


class ListPage(NamedTuple):
    """The candidate tables found on a list page, before they are numbered."""

    page: np.ndarray  # deskewed by the rule-based detectors, else upright
    tables: list[tuple[int, list[Box]]]  # column (0 left, 1 right) and rows, top to bottom
    rotation: float  # degrees the upright page was turned by to deskew it
    estimated: int  # tables whose right border was estimated
    total: Box | None  # the list's total


class CountPage(NamedTuple):
    """The counts found on a count page."""

    page: np.ndarray  # upright
    areas: list[tuple[str, Box]]
    missed: int  # counts not found


class FoundPage(NamedTuple):
    """A vote page as found, before its candidates are numbered."""

    entry: dict  # of the TOC
    model: str
    counts: dict  # of the 510b it is labelled from
    attached: bool  # part of an original PV attached to a corrigendum
    found: ListPage | CountPage


class Placement(NamedTuple):
    """The candidates one detector places on a page."""

    detector: VoteAreaDetector
    detection: Detection
    areas: list[tuple[str, Box]]  # of the candidates on the list
    rows: int  # rows numbered as candidates, also past the last one on the list
    tables: int


def table_columns(detection: Detection) -> list[tuple[int, list[Box]]]:
    """Each table with its column, 0 left and 1 right."""
    # The right-hand table holds the next candidates, also when the left one is not found.
    width = detection.page.shape[1]
    return [(int(table[0][0] > RIGHT_TABLE_SHARE * width), table) for table in detection.tables]


def candidate_areas(
    tables: list[tuple[int, list[Box]]], entry: dict, tables_before: int, counts: dict
) -> tuple[list[tuple[str, Box]], int, int] | None:
    """The field and area of each candidate on the page, the number of rows numbered as candidates, and the number of
    tables; None when two tables were taken for one column, which would give their rows the same candidates."""
    kept = []
    for column, table in tables:
        before = (tables_before + column) * CANDIDATES_PER_TABLE
        # One row where the list has more candidates is the header row ("Stemmen"), found without the rows below.
        if len(table) == 1 and f"L{entry['list_number']}-{before + 2}" in counts:
            logger.info("Page %s: only a header row found for candidate %d on, left out", entry["page"], before + 1)
            continue
        kept.append((column, table))
    if (numbered := number_tables(kept, tables_before)) is None:
        return None
    areas = [(f"L{entry['list_number']}-{number}", area) for number, area in numbered]
    # Rows past the last candidate are empty.
    return [(field, area) for field, area in areas if field in counts], len(areas), table_count(tables)


def list_starts_over(entry: dict, counts: dict, first: int) -> bool:
    """Whether a list page starts its list over rather than carrying on from table `first`: where the list has no
    candidates left to continue with, as a PV can hold a list twice."""
    return (
        PageContent(entry["content"]) == PageContent.CANDIDATE_VOTES
        and f"L{entry['list_number']}-{first * CANDIDATES_PER_TABLE + 1}" not in counts
    )


def short_tables(
    areas: list[tuple[str, Box]], list_number: int, counts: dict, tables: range
) -> dict[int, tuple[int, int]]:
    """The candidate tables of a page, by their index in the list, with fewer rows than the 510b has candidates left,
    and how many rows were found and expected. `tables` are those the page can hold, so a table not found at all is
    short too. A missed row shifts the candidates below it, and a table started too low those of all its rows."""
    candidates = sum(1 for field in counts if field.startswith(f"L{list_number}-"))
    rows = Counter(candidate_table(field) for field, _ in areas)
    short = {}
    for table in tables:
        expected = min(CANDIDATES_PER_TABLE, candidates - table * CANDIDATES_PER_TABLE)
        if rows[table] < expected:
            short[table] = (rows[table], expected)
    return short


def candidate_table(field: str) -> int:
    """The index in its list of the table a candidate's field (`L<list>-<candidate>`) is in."""
    return (int(field.split("-")[1]) - 1) // CANDIDATES_PER_TABLE


def off_size_pages(rows: list[dict]) -> dict[int, str]:
    """The candidate pages whose areas are much narrower, or lower or higher, than those on the PV's other candidate
    pages, with why: their areas take in part of a box or row, or miss one."""
    sizes = {}
    for page in {row["page"] for row in rows if PageContent(row["content"]) in LIST_CONTENTS}:
        areas = [row for row in rows if row["page"] == page and not row["field"].endswith(TOTAL_SUFFIX)]
        if areas:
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


class NumberedListPage(NamedTuple):
    """The candidates of a list page, numbered."""

    areas: list[tuple[str, Box]]  # of the candidates on the list, but for those in short tables
    past_list: int  # rows numbered past the list's last candidate
    short: dict[int, tuple[int, int]]  # the tables left out as short, with the rows found and expected
    total: tuple[str, Box] | None  # the list's total


def number_list_page(found: ListPage, entry: dict, tables: range, counts: dict) -> NumberedListPage:
    """The candidates of a list page, numbered from the first of the `tables` it can hold; a table with fewer rows than
    the list has candidates left is left out. The list's total is kept on its last page only."""
    list_number = entry["list_number"]
    numbered = candidate_areas(found.tables, entry, tables.start, counts)
    if numbered is None:
        logger.info("Page %s: two tables in one column", entry["page"])
    areas, rows, _ = numbered or ([], 0, 0)
    short = short_tables(areas, list_number, counts, tables) if areas else {}
    for table, (found_rows, expected) in short.items():
        logger.info(
            "Page %s: %d of %d rows in table %d of the list, left out", entry["page"], found_rows, expected, table + 1
        )
    kept = [(field, area) for field, area in areas if candidate_table(field) not in short]
    # The last page is the one after which the list has no candidates left.
    total = None
    if (
        found.total
        and f"E.{list_number}" in counts
        and f"L{list_number}-{tables.stop * CANDIDATES_PER_TABLE + 1}" not in counts
    ):
        total = (f"L{list_number}{TOTAL_SUFFIX}", found.total)
    return NumberedListPage(kept, rows - len(areas), short, total)


def rules_list_page(gray: np.ndarray, entry: dict, tables_before: int, counts: dict) -> ListPage:
    """The candidate tables the rule-based detectors find, of the detector numbering most candidates from
    `tables_before` on; none when each took two tables for one column."""
    found = []
    for detector in CANDIDATE_DETECTORS:
        detection = detector.detect(gray)
        if (result := candidate_areas(table_columns(detection), entry, tables_before, counts)) is not None:
            found.append(Placement(detector, detection, *result))
    if not found:
        logger.info("Page %s: two tables in one column", entry["page"])
        return ListPage(gray, [], 0.0, 0, None)
    detection = pick_detection(found).detection
    if detection.estimated:
        logger.info("Page %s: right border estimated for %d table(s)", entry["page"], detection.estimated)
    return ListPage(detection.page, table_columns(detection), detection.rotation, detection.estimated, None)


def detector_list_page(gray: np.ndarray, model: FieldDetectionNetwork) -> ListPage:
    """The candidate tables and the list's total the field detector finds on the upright page, which is not deskewed:
    nearly all scans lean by under a degree, and the CRNN is trained on crops turned by up to 3 degrees."""
    fields = model.detect(gray)
    return ListPage(gray, list_tables(fields, gray.shape[1]), 0.0, 0, list_total(fields))


def count_page(gray: np.ndarray, entry: dict, counts: dict, model: str, detector: Path | None) -> CountPage:
    """The counts of a count page that the 510b has, placed by the field detector, or by the rule-based one when
    `detector` is None."""
    content = PageContent(entry["content"])
    fields = count_fields(content, counts)
    if detector is None:
        areas = COUNT_DETECTOR.detect(gray, fields, originals=model in PRINTED_ORIGINALS_MODELS)
    else:
        areas = [
            (field, box) for field, box in count_names(gray, field_detector(detector).detect(gray)) if field in fields
        ]
    # I and J differ in one word, méér or minder; one found alone may well be the other.
    if content == PageContent.DIFFERENCES and len(areas) < len(fields):
        areas = []
    if len(areas) < len(fields):
        logger.info("Page %s: counts %s not found", entry["page"], sorted(set(fields) - {field for field, _ in areas}))
    return CountPage(gray, areas, len(fields) - len(areas))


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
    detector: Path | None,
) -> Extraction:
    """Return the rows for the CSV of each number on the vote pages of the PDF, and of each vote page; write the
    saved crops. `detector` is the field detector's directory, or None to place the areas with the rule-based
    detectors.

    Every page is found before the candidates are numbered, so a page where a table was missed still advances its list
    by as many tables as the others. `excluded_pages` are left out by reason, after detection, so a list continued on
    them keeps its table count."""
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

        # The model of an original PV attached to the corrigendum, from its first page on.
        attached = None
        # The rule-based detectors' pick of a layout needs `found_tables`: the tables found on each list's pages so far,
        # by model, as an attached original starts its lists over.
        found_tables, found_pages = {}, []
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
                page_model, page_counts = (attached, original or counts) if attached else (model, counts)
                if content not in LIST_CONTENTS:
                    found = count_page(gray, entry, page_counts, page_model, detector)
                elif detector is None:
                    key = (page_model, list_number)
                    # The rule-based detectors pick the layout that numbers the most candidates, counting on from the
                    # tables found on the pages before. The crops are numbered after this loop, by the most tables on
                    # any page.
                    tables_before = found_tables.get(key, 0)
                    if list_starts_over(entry, page_counts, tables_before):
                        tables_before = 0
                    found = rules_list_page(gray, entry, tables_before, page_counts)
                    found_tables[key] = tables_before + table_count(found.tables)
                else:
                    found = detector_list_page(gray, field_detector(detector))
                found_pages.append(FoundPage(entry, page_model, page_counts, bool(attached), found))

        # Tables are counted per model, as an attached original can have another layout.
        list_pages = [found for found in found_pages if isinstance(found.found, ListPage)]
        ranges = table_ranges(
            [
                ListPageTables(page.model, page.entry["list_number"], multi_row_table_count(page.found.tables))
                for page in list_pages
            ],
            lambda index, first: list_starts_over(list_pages[index].entry, list_pages[index].counts, first),
        )
        page_tables = {page.entry["page"]: tables for page, tables in zip(list_pages, ranges)}
        rows, pages, crops, skipped = [], {}, [], []
        crop_dir = output / pdf.relative_to(root).with_suffix("")
        for entry, page_model, page_counts, is_attached, found in found_pages:
            content = PageContent(entry["content"])
            list_number = entry.get("list_number")
            gray, rotation = found.page, found.rotation if isinstance(found, ListPage) else 0.0
            total, short = None, {}
            if isinstance(found, CountPage):
                areas, estimated, past_list, missed = found.areas, 0, 0, found.missed
            else:
                areas, past_list, short, total = number_list_page(found, entry, page_tables[entry["page"]], page_counts)
                estimated, missed = found.estimated, sum(expected for _, expected in short.values())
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
                "left_out": "" if areas else "short tables" if short else "no areas found",
            }
            if not areas:
                skipped.append(entry["page"])
                continue
            if total:
                areas.append(total)
                page["areas"] += 1
            if debug:
                cv2.imwrite(str(debug / f"{pdf.stem}_p{entry['page']}.png"), draw(gray, areas))
            for field, (x, y, w, h) in areas:
                path = crop_dir / f"p{entry['page']}_{field}.png"
                is_total = field.endswith(TOTAL_SUFFIX)
                right_padding = TOTAL_RIGHT_PADDING if is_total else RIGHT_PADDING if content in LIST_CONTENTS else 0
                # A list's total is labelled with its count in the 510b.
                count = f"E.{list_number}" if is_total else field
                row = {
                    "path": path.relative_to(output).as_posix(),
                    "pdf": relative,
                    "model": page_model,
                    "page": entry["page"],
                    "content": entry["content"],
                    "field": field,
                    "label": page_counts[count],
                    "blank": is_blank(gray[y : y + h, x : x + w]),
                    "changed": "" if original is None or is_attached else counts[count] != original.get(count),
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
                    top, bottom = max(0, y - round(TOP_PADDING * h)), y + h + round(BOTTOM_PADDING * h)
                    crops.append((path, gray[top:bottom, x : x + w + round(right_padding * h)]))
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

    with parallel_map(params["jobs"], preload=("torch",)) as run:
        found = run(
            partial(
                extract,
                root=root,
                output=output,
                debug=debug,
                blank_share=params["extract_crops"]["blank"],
                detector=field_detector_path(args),
            ),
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
            for done, (rows, pages) in enumerate(found, 1):
                if done % PDFS_PER_PROGRESS_LINE == 0 or done == len(pdfs):
                    logger.info("%d of %d PDFs", done, len(pdfs))
                crops_writer.writerows(rows)
                pages_writer.writerows(pages)


if __name__ == "__main__":
    main()
