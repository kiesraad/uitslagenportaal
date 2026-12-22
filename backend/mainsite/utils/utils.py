import importlib
import multiprocessing
import os
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from functools import partial

import django


def name_to_slug(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9 ]", "", ascii_name.lower()).strip().replace(" ", "-")


def set_up_worker(preload: Iterable[str]):
    """Set Django up in a spawned worker, import `preload`, then limit OpenMP to one thread for Tesseract; torch reads
    the limit on import, so preload it."""
    django.setup()
    for module in preload:
        importlib.import_module(module)
    os.environ["OMP_THREAD_LIMIT"] = "1"


@contextmanager
def parallel_map(jobs: int, preload: Iterable[str] = ()) -> Iterator[Callable]:
    """A map that runs in `jobs` worker processes, or the built-in map for one job. Results come back in input order,
    so a slow item holds back the ones after it. Each worker is set up by `set_up_worker`."""
    if jobs <= 1:
        yield map
        return
    with ProcessPoolExecutor(
        jobs, mp_context=multiprocessing.get_context("spawn"), initializer=partial(set_up_worker, tuple(preload))
    ) as pool:
        yield pool.map
