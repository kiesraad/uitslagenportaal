import argparse
import json
import logging
import tempfile
from functools import partial
from pathlib import Path

import cv2
from dvc import api

from mainsite.utils.utils import parallel_map
from scripts.extract_crops import TOTAL_SUFFIX, add_area_args, extract, field_detector_path

logger = logging.getLogger(__name__)

MIN_IOU = 0.8
"""How much a found area must overlap its approved one, as intersection over union."""


def get_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("checks", nargs="?", default="data/area-checks.json")
    parser.add_argument("--dir", default="data/testdata")
    parser.add_argument("--tocs", default="data/tocs.json")
    parser.add_argument("--orientations", default="data/orientations.json")
    parser.add_argument("--debug", help="Draw each failing page here: approved areas green, found ones red")
    parser.add_argument("--approve", nargs="+", default=[], metavar="PDF#PAGE", help="Store the areas found now")
    parser.add_argument("--item", help="The #608 item of the pages `--approve` adds")
    parser.add_argument("--note", default="", help="What the pages `--approve` adds show")
    add_area_args(parser)
    return parser.parse_args()


def iou(a: list[int], b: list[int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    overlap = max(0, min(ax + aw, bx + bw) - max(ax, bx)) * max(0, min(ay + ah, by + bh) - max(ay, by))
    return overlap / (aw * ah + bw * bh - overlap)


def page_failures(approved: dict[str, list[int]], found: dict[str, list[int]]) -> list[str]:
    """What differs between the approved and the found areas of a page; nothing when they match."""
    failures = [f"{field} missing" for field in approved.keys() - found.keys()]
    # Pages approved with the rule-based detectors have no list totals.
    failures += [f"{field} extra" for field in found.keys() - approved.keys() if not field.endswith(TOTAL_SUFFIX)]
    failures += [
        f"{field} IoU {overlap:.2f}"
        for field in approved.keys() & found.keys()
        if (overlap := iou(approved[field], found[field])) < MIN_IOU
    ]
    return sorted(failures)


def main():
    """Crop the PDFs of the pages in `checks` again and compare the areas found with those approved by eye, so that a
    change to the detectors shows each page it moves; `--approve` stores the areas found now."""
    params = api.params_show()
    args = get_args()
    checks_path = Path(args.checks)
    checks = json.loads(checks_path.read_text()) if checks_path.exists() else []
    keyed = {f"{check['pdf']}#{check['page']}": check for check in checks}
    for key in args.approve:
        if key not in keyed:
            pdf, page = key.rsplit("#", 1)
            keyed[key] = {"pdf": pdf, "page": int(page), "item": args.item, "note": args.note, "areas": {}}

    root = Path(args.dir)
    tocs = json.loads(Path(args.tocs).read_text())
    orientations = json.loads(Path(args.orientations).read_text())
    pdfs = sorted({check["pdf"] for check in keyed.values()})
    debug = Path(args.debug) if args.debug else None
    with tempfile.TemporaryDirectory() as output, parallel_map(params["jobs"], preload=("torch",)) as run:
        if debug:
            debug.mkdir(parents=True, exist_ok=True)
        found_rows = run(
            partial(
                extract,
                root=root,
                output=Path(output),
                debug=debug,
                blank_share=0.0,
                detector=field_detector_path(args),
            ),
            [root / pdf for pdf in pdfs],
            [tocs.get(pdf) for pdf in pdfs],
            [orientations.get(pdf) for pdf in pdfs],
        )
        found = {}
        for rows, _ in found_rows:
            for row in rows:
                areas = found.setdefault(f"{row['pdf']}#{row['page']}", {})
                areas[row["field"]] = [row["x"], row["y"], row["width"], row["height"]]

    failed = 0
    kept = set()
    for key, check in sorted(keyed.items()):
        drawing = debug / f"{Path(check['pdf']).stem}_p{check['page']}.png" if debug else None
        areas = found.get(key, {})
        if key in args.approve:
            check["areas"] = areas
            logger.info("%s: %d areas approved", key, len(areas))
            kept.add(drawing)
            continue
        if failures := page_failures(check["areas"], areas):
            failed += 1
            logger.warning("FAIL %s (item %s): %s", key, check["item"], ", ".join(failures))
            kept.add(drawing)
            if drawing and drawing.exists():
                image = cv2.imread(str(drawing))
                for x, y, w, h in check["areas"].values():
                    cv2.rectangle(image, (x, y), (x + w, y + h), (0, 160, 0), 2)
                cv2.imwrite(str(drawing), image)
    if debug:
        # `extract` draws every page of a PDF; only the approved and failing ones are to look at.
        for drawing in debug.glob("*.png"):
            if drawing not in kept:
                drawing.unlink()
    if args.approve:
        checks_path.write_text(json.dumps(sorted(keyed.values(), key=lambda c: (c["pdf"], c["page"])), indent=1) + "\n")
    logger.info("%d of %d pages pass", len(keyed) - failed - len(args.approve), len(keyed) - len(args.approve))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
