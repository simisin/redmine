import tempfile
import textwrap
import unittest
from pathlib import Path

from tools import run_python_tests as runner


class ShardLoaderTest(unittest.TestCase):
    def test_shards_partition_the_discovered_tests(self):
        source = textwrap.dedent(
            """
            import unittest
            class First(unittest.TestCase):
                def test_a(self): pass
                def test_b(self): pass
                def test_c(self): pass
            class Second(unittest.TestCase):
                def test_d(self): pass
                def test_e(self): pass
            """
        )
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "shard_sample.py").write_text(source, encoding="utf-8")
            shards = []
            for index in range(3):
                loader = runner.ShardLoader(index, 3)
                suite = loader.discover(directory, "shard_sample.py")
                self.assertEqual(5, loader.discovered)
                shards.append([test.id().rpartition(".")[2] for test in runner.flatten(suite)])
        self.assertEqual([["test_a", "test_d"], ["test_b", "test_e"], ["test_c"]], shards)


class CheckReportsTest(unittest.TestCase):
    def test_accepts_only_complete_runs(self):
        self.assertIsNone(runner.check_reports(["5 2\n", "5 3\n"], 2))
        for reports in (["5 2\n", "5 2\n"], ["5 3\n", "5 3\n"], ["5 2\n", "6 3\n"], ["5 2\n", ""],
                        ["5 5\n"], ["0 0\n", "0 0\n"], ["5 2\n", "5 -3\n"]):
            with self.subTest(reports=reports):
                self.assertIsNotNone(runner.check_reports(reports, 2))


if __name__ == "__main__":
    unittest.main()
