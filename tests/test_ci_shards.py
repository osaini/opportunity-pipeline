"""CI deals the browser tests out over several machines (tests/conftest.py); none may be lost on the way."""

import importlib.util
import re
import sys
import unittest
from pathlib import Path

try:
    import realdata_guard
except ImportError:  # imported as tests.<module>, with tests/ not on sys.path
    from tests import realdata_guard

realdata_guard.install()

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


def load_conftest():
    path = list(sys.path)
    spec = importlib.util.spec_from_file_location("unit_conftest", ROOT / "tests" / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = path
    return module


class ShardTests(unittest.TestCase):
    def setUp(self):
        self.shard_of = load_conftest().shard_of

    def test_every_test_is_in_exactly_one_shard_whatever_order_it_was_collected_in(self):
        names = [f"tests/test_a.py::T::test_{index}" for index in range(50)]
        for total in (1, 3, 7, 60):
            shards = [self.shard_of(names if number % 2 else reversed(names), f"{number}/{total}") for number in range(1, total + 1)]
            with self.subTest(total):
                self.assertEqual(sorted(name for shard in shards for name in shard), sorted(names))
                self.assertLessEqual(max(map(len, shards)) - min(map(len, shards)), 1)

    def test_a_shard_that_is_not_one_is_refused(self):
        for bad in ("0/3", "4/3", "2", "x/3", "/"):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.shard_of(["a"], bad)


class WorkflowTests(unittest.TestCase):
    def job(self, name):
        found = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [\w-]+:\n|\Z)", WORKFLOW)
        self.assertIsNotNone(found, f"ci.yml has no job {name}")
        return found.group(1)

    def test_each_sharded_job_runs_every_shard_and_reports_under_the_required_name(self):
        for name in ("ui", "browser-python"):
            with self.subTest(name):
                shards = self.job(f"{name}-shard")
                numbers = [int(number) for number in re.search(r"shard: \[([\d, ]+)\]", shards).group(1).split(",")]
                self.assertEqual(numbers, list(range(1, len(numbers) + 1)))
                self.assertIn("PIPELINE_TEST_SHARD: ${{ matrix.shard }}/${{ strategy.job-total }}", shards)
                gate = self.job(name)
                self.assertIn(f"needs: {name}-shard", gate)
                self.assertIn("if: always()", gate)
                self.assertIn(f'test "${{{{ needs.{name}-shard.result }}}}" = success', gate)


if __name__ == "__main__":
    unittest.main()
