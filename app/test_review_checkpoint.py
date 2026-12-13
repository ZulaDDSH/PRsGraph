import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixtures  # sets REPOS before pr_review is imported
del fixtures
import pr_review as pr
import reviewer


class ReviewCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data = pr.DATA
        pr.DATA = Path(self.tmp.name)

    def tearDown(self):
        pr.DATA = self.orig_data
        self.tmp.cleanup()

    def test_save_load_resume_and_clear_checkpoint(self):
        repo, num, sha, model, effort = "org/repo", 42, "a" * 40, "sonnet", "medium"
        res0 = ("Part 0 text", None, False, None, True)
        reviewer._save_checkpoint_part(repo, num, sha, model, effort, 2, 0, "hash0", res0)
        ckpt = reviewer._load_checkpoint(repo, num, sha, model, effort, 2)
        self.assertIsNotNone(ckpt)
        self.assertEqual(ckpt["parts"]["0"]["hash"], "hash0")
        self.assertEqual(tuple(ckpt["parts"]["0"]["result"]), res0)

        # Mismatched sha/effort/count does not load stale checkpoint
        self.assertIsNone(reviewer._load_checkpoint(repo, num, "b" * 40, model, effort, 2))
        self.assertIsNone(reviewer._load_checkpoint(repo, num, sha, model, "high", 2))
        self.assertIsNone(reviewer._load_checkpoint(repo, num, sha, model, effort, 3))

        # Clear removes file cleanly
        reviewer._clear_checkpoint(repo, num, sha, model)
        self.assertIsNone(reviewer._load_checkpoint(repo, num, sha, model, effort, 2))

    def test_prune_old_checkpoints(self):
        repo, num, sha, model, effort = "org/repo", 99, "c" * 40, "opus", "high"
        reviewer._save_checkpoint_part(repo, num, sha, model, effort, 1, 0, "h1", ("t", None, False, None, True))
        p = reviewer.checkpoint_path(repo, num, sha, model)
        old = time.time() - reviewer.CHECKPOINT_TTL - 60
        import os
        os.utime(p, (old, old))
        reviewer._prune_checkpoints()
        self.assertFalse(p.exists())


if __name__ == "__main__":
    unittest.main()
