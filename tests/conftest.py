"""pytest configuration shared by the unit run (pytest-unit.ini) and the browser suite (pytest.ini, tests/ui).

This file sits above tests/ui, so pytest loads it for both. `python -m unittest discover` does not read it; that path is guarded
by tests/test_real_data_guard.py and tests/helpers_platform.py importing the same module.
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import realdata_guard  # noqa: E402

# Before any test module is collected: from here on, no test in this process can open a database file under data/.
realdata_guard.install()

SHARD_ENV = "PIPELINE_TEST_SHARD"


def shard_of(names, shard):
    """The names that belong to ``shard`` ("2/7": the second of seven). Every name is in exactly one shard.

    Dealt out in sorted order, so each machine gets the same answer whatever order it collected in, and a slow class
    is spread over all of them. A shard that is not one raises: a typo must not quietly run nothing.
    """
    number, _slash, total = shard.partition("/")
    number, total = int(number), int(total)
    if not 1 <= number <= total:
        raise ValueError(f"{SHARD_ENV} must be N/TOTAL with 1 <= N <= TOTAL, not {shard!r}")
    return set(sorted(names)[number - 1::total])


def pytest_collection_modifyitems(config, items):
    """With PIPELINE_TEST_SHARD set (CI's browser jobs), run only this machine's part of what was collected."""
    shard = os.environ.get(SHARD_ENV, "")
    if not shard:
        return
    names = [item.nodeid for item in items]
    if len(set(names)) != len(names):
        raise ValueError("two tests share an id, so they cannot be dealt out to shards")
    mine = shard_of(names, shard)
    config.hook.pytest_deselected(items=[item for item in items if item.nodeid not in mine])
    items[:] = [item for item in items if item.nodeid in mine]
