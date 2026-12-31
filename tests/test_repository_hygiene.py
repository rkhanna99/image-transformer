import subprocess
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


class RepositoryHygieneTests(unittest.TestCase):
    def setUp(self):
        if not (REPOSITORY_ROOT / ".git").exists():
            self.skipTest("Git metadata is unavailable in this source distribution")

    def test_runtime_job_records_are_not_tracked(self):
        result = subprocess.run(
            ["git", "-C", str(REPOSITORY_ROOT), "ls-files", "--", "data/jobs"],
            check=True,
            capture_output=True,
            text=True,
        )
        tracked_count = len(result.stdout.splitlines())
        self.assertEqual(
            0,
            tracked_count,
            f"{tracked_count} runtime job record(s) are tracked; "
            "keep synthetic fixtures under tests/fixtures",
        )

    def test_runtime_job_store_is_ignored(self):
        result = subprocess.run(
            [
                "git",
                "-C",
                str(REPOSITORY_ROOT),
                "check-ignore",
                "--quiet",
                "--",
                "data/jobs/repository-hygiene-probe.json",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            0,
            result.returncode,
            "the local runtime job store must be ignored",
        )


if __name__ == "__main__":
    unittest.main()
