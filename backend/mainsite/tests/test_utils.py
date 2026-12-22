import os
from unittest import mock

import pytest

from mainsite.utils import utils
from mainsite.utils.utils import name_to_slug, parallel_map, set_up_worker


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Café Île", "cafe-ile"),
        ("Gemeenteraadsverkiezingen 2026", "gemeenteraadsverkiezingen-2026"),
        ("TK2023", "tk2023"),
        ("Provincie  Zuid-Holland", "provincie--zuidholland"),
        ("  Leading And Trailing  ", "leading-and-trailing"),
        ("MiXeD CaSe", "mixed-case"),
        ("", ""),
    ],
)
def test_name_to_slug(name, expected):
    assert name_to_slug(name) == expected


def test_parallel_map_is_the_builtin_map_for_one_job():
    with parallel_map(1) as run:
        assert run is map


def omp_thread_limit(_) -> str | None:
    return os.environ.get("OMP_THREAD_LIMIT")


def test_parallel_map_limits_openmp_in_the_workers_only(monkeypatch):
    monkeypatch.delenv("OMP_THREAD_LIMIT", raising=False)

    with parallel_map(2, preload=("json",)) as run:
        limits = list(run(omp_thread_limit, range(2)))

    assert limits == ["1", "1"]
    assert "OMP_THREAD_LIMIT" not in os.environ


def test_set_up_worker_imports_the_preload_modules_before_it_limits_openmp(monkeypatch):
    # Setting the variable first makes monkeypatch restore it, also when it was unset.
    monkeypatch.setenv("OMP_THREAD_LIMIT", "")
    monkeypatch.delenv("OMP_THREAD_LIMIT")
    monkeypatch.setattr(utils.django, "setup", mock.Mock())
    limits_at_import = []
    monkeypatch.setattr(
        utils.importlib, "import_module", lambda _: limits_at_import.append(os.environ.get("OMP_THREAD_LIMIT"))
    )

    set_up_worker(("torch",))

    assert limits_at_import == [None]
    assert os.environ["OMP_THREAD_LIMIT"] == "1"
