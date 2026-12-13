import threading
import time
import unittest
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr

ROW = {"repo": "o/a", "number": 5, "sha": "a" * 40, "updated": "2026-11-29T00:00:00Z", "draft": False}


class Shared(Base):
    def setUp(self):
        super().setUp()
        self.builds = []
        pr.ENRICHED.update(key=None, at=0.0, rows=None)
        self.addCleanup(lambda: pr.ENRICHED.update(key=None, at=0.0, rows=None))
        on = mock.patch.object(pr, "ENRICH_SECONDS", 15)
        on.start()
        self.addCleanup(on.stop)
        p = mock.patch.object(pr, "enrich_now", lambda prs: self.builds.append(len(prs)) or [dict(r, built=True) for r in prs])
        p.start()
        self.addCleanup(p.stop)

    def test_callers_within_the_window_share_one_build_and_get_their_own_copies(self):
        first = pr.enrich([dict(ROW, listed_at=100.0)])
        first[0]["changed"] = True
        second = pr.enrich([dict(ROW, listed_at=200.0)])
        self.assertEqual(self.builds, [1])
        self.assertNotIn("changed", second[0], "a caller's change never leaks to the next")

    def test_page_enrich_serves_cached_rows_without_blocking(self):
        pr.enrich([ROW])
        gate = threading.Event()

        def slow(prs):
            self.builds.append(len(prs))
            gate.wait(2)
            return [dict(r, built=2) for r in prs]
        with mock.patch.object(pr, "enrich_now", slow), mock.patch.object(pr, "overlay_local", lambda rows: [dict(r) for r in rows]):
            t0 = time.time()
            rows = pr.page_enrich([dict(ROW, sha="b" * 40)])
            took = time.time() - t0
            self.assertLess(took, 1.0)
            self.assertEqual(rows[0]["sha"], ROW["sha"])
            gate.set()
            deadline = time.time() + 5
            while pr.ENRICHED["rows"][0]["sha"] != "b" * 40 and time.time() < deadline:
                time.sleep(0.02)
        self.assertEqual(pr.ENRICHED["rows"][0]["sha"], "b" * 40)

    def test_a_new_commit_a_forced_refresh_or_an_old_answer_builds_again(self):
        pr.enrich([ROW])
        pr.enrich([dict(ROW, sha="b" * 40)])
        pr.enrich([dict(ROW, sha="b" * 40)], fresh=True)
        later = time.time() + 3600
        with mock.patch.object(pr.time, "time", lambda: later):
            pr.enrich([dict(ROW, sha="b" * 40)])
        self.assertEqual(self.builds, [1, 1, 1, 1])

    def test_requests_at_the_same_time_wait_for_one_build(self):
        gate = threading.Event()

        def slow(prs):
            self.builds.append(1)
            gate.wait(2)
            return [dict(r) for r in prs]
        with mock.patch.object(pr, "enrich_now", slow):
            threads = [threading.Thread(target=pr.enrich, args=([ROW],)) for _ in range(4)]
            for t in threads:
                t.start()
            time.sleep(0.2)
            gate.set()
            for t in threads:
                t.join(5)
        self.assertEqual(self.builds, [1])


if __name__ == "__main__":
    unittest.main()
