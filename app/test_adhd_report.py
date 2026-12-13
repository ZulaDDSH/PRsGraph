"""Unit tests for app/adhd_report.py (Full-width Code & Goal Audit HTML Reports)."""
import unittest

import adhd_report
import dashboard


class CodeAuditReportTests(unittest.TestCase):
    def test_render_code_audit_html_is_full_width_and_escapes_xss(self):
        goal_audits = [{
            "id": "g1",
            "title": "Goal <script>alert(1)</script>",
            "graph_name": "example-org/example-repo",
            "matched_count": 4,
            "cycle_count": 1,
            "isolated_count": 1,
            "external_callers_count": 3,
            "verdict": "has_cycles",
            "verdict_label": "1 file in cycle",
            "code_proof_pct": 50,
            "blueprint_gaps": 1,
            "gap_contracts": [{"target": "PlayHost.cs -> Sky.cs", "detail": "Missing edge"}],
            "problem_files": [{"path": "src/Sky.cs", "status": "cycle", "callers": 2, "callees": 2}],
        }]
        html_out = adhd_report.render_code_audit_html(goal_audits=goal_audits, now=1700000000)
        self.assertIn("max-width:none", html_out)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertIn("PlayHost.cs -&gt; Sky.cs", html_out)
        self.assertIn("'sha256-", dashboard.security_policy(html_out))

    def test_render_repo_html_is_full_width(self):
        summary = {"files": ["src/A.cs", "src/B.cs"], "file_edges": [("src/A.cs", "src/B.cs", "imports", 2)]}
        audit = {
            "spaghetti_clusters": [{"files": ["src/A.cs", "src/B.cs"], "edges": 2}],
            "folder_cycles": [],
            "file_cycles": [{"a": "src/A.cs", "b": "src/B.cs", "a_to_b": 1, "b_to_a": 1}],
            "spaghetti_hotspots": [{"file": "src/A.cs", "score": 88, "in_files": 5, "out_files": 7, "symbols": 20, "in_cycle": True}],
            "god_files": [],
            "flat_folders": [],
            "orphan_files": [],
        }
        out = adhd_report.render_repo_html("example-org/example-repo", "abc123456789", summary, audit, now=1700000000)
        self.assertIn("max-width:none", out)
        self.assertIn("WHOLE-REPO CODE AUDIT REPORT", out)
        self.assertIn("Cycle Cluster #1", out)
        self.assertIn("'sha256-", dashboard.security_policy(out))


if __name__ == "__main__":
    unittest.main()
