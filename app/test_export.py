import json
import os
import unittest
import urllib.error
from unittest import mock

from test_pr_review import Base  # sets REPOS before pr_review is imported
import pr_review as pr
import export as ex
import findings as fd
import learning as lr
from test_learning import A, finding, ignored_on, tracked


def closed(number, items, outcome, explained=None):
    store = tracked("o/a", number, items)
    for f in store["findings"]:
        f["outcome"] = outcome
        f["status"] = "resolved" if outcome == "fixed" else f["status"]
        if explained:
            f["explained"] = {"by": "kim", "reason": explained, "at": 1}
    store["closed"] = {"merged": True, "head": A, "at": 1, "reactions": {}}
    fd.save("o/a", number, "sonnet", store)


class Build(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(pr, "REPOS", ["o/a"])
        p.start()
        self.addCleanup(p.stop)

    def test_files_and_training_examples(self):
        for n in (1, 2, 3):
            ignored_on("o/a", n, "Prefer a list comprehension here")
        closed(4, [finding("Off by one in pager", severity="high")], "fixed")
        closed(5, [dict(finding("Token compared without constant time"), kind="security")], "ignored", explained="behind the VPN ghp_" + "x" * 30)
        tracked("o/a", 6, [finding("Still open")])
        files = ex.build("o/a")
        self.assertEqual(sorted(files), ["README.md", "finetune.jsonl", "lessons.json", "metrics.json", "outcomes.jsonl"])
        rows = [json.loads(line) for line in files["outcomes.jsonl"].splitlines()]
        self.assertEqual(len(rows), 5)
        self.assertNotIn("Still open", files["outcomes.jsonl"])
        answers = {json.loads(line)["meta"]["pr"]: json.loads(line)["messages"][2]["content"] for line in files["finetune.jsonl"].splitlines()}
        self.assertEqual(answers[4], "keep")
        self.assertEqual(answers[1], "drop: the team left this kind of finding unfixed")
        self.assertTrue(answers[5].startswith("keep, at its own severity. The team said: behind the VPN"))
        self.assertNotIn("ghp_", "".join(files.values()))
        self.assertIn("[removed]", answers[5])
        lessons = json.loads(files["lessons.json"])
        self.assertEqual(lessons["items"][0]["status"], "active")
        self.assertNotIn("user", lessons["items"][0]["evidence"][0])
        self.assertIn("Lessons: 1 (1 active)", files["README.md"])
        self.assertIn("fixed: 1; left unfixed at merge: 4", files["README.md"])

    def test_mcp_credentials_are_scrubbed_from_every_export(self):
        files = {"linear-api-key": "linear_file_12345", "anthropic-api-key": "anthropic_file_12345"}
        env = {"LINEAR_API_KEY": "linear_env_12345", "ANTHROPIC_API_KEY": "anthropic_env_12345"}
        secrets = list(files.values()) + list(env.values())
        message = " ".join(secrets)
        lr.add_lesson("o/a", "Lesson " + message, "nomad", number=7)
        closed(4, [finding("Finding " + message)], "ignored", explained=message)
        with mock.patch.object(pr, "read_secret", side_effect=lambda name: files.get(name, "")), mock.patch.dict(os.environ, env):
            exported = ex.build("o/a")
            for content in exported.values():
                for value in secrets:
                    self.assertNotIn(value, content)

    def test_all_export_formats_scrub_secrets_before_serialization(self):
        secret = 'synthetic-"quoted\\value-123456'
        token = "oc_sk_" + "x" * 30
        lr.add_lesson("o/a", "Lesson " + secret + " " + token, "nomad", number=7)
        store = lr.load()
        store["items"][0]["evidence"][0]["reason"] = secret + " " + token
        lr.save(store)
        closed(4, [finding("Finding " + secret + " " + token)], "ignored", explained=secret + " " + token)
        with mock.patch.object(pr, "secret_values", return_value=[secret]):
            files = ex.build("o/a")
            for name in ("lessons.json", "outcomes.jsonl", "finetune.jsonl", "README.md"):
                self.assertNotIn(secret, files[name])
                self.assertNotIn(token, files[name])
                self.assertIn("[removed]", files[name])
            self.assertNotIn(secret, json.dumps(json.loads(files["lessons.json"])))
            for name in ("outcomes.jsonl", "finetune.jsonl"):
                for line in files[name].splitlines():
                    self.assertNotIn(secret, str(json.loads(line)))
            code, result = ex.get_route("repo=o/a&file=lessons.json")
            self.assertEqual(code, 200)
            self.assertNotIn(token, result["text"])
            self.assertNotIn(secret, str(json.loads(result["text"])))
            captured = {}
            with mock.patch.object(ex, "publish", side_effect=lambda repo, data: captured.update(data) or {"state": "updated", "url": None}):
                ex.run(publish_it=True)
            self.assertEqual(captured, files)

    def test_local_copy_and_route(self):
        ignored_on("o/a", 1, "Prefer pathlib")
        self.assertEqual(ex.run(publish_it=False), {"state": "written", "url": None})
        self.assertTrue((ex.folder() / "lessons.json").is_file())
        self.assertEqual(ex.folder().name, "all")
        code, out = pr.GET_ROUTES["/review/api/learning/data"]("")
        self.assertEqual((code, out["scope"], out["folder"], out["examples"]), (200, "all", ".pr-review/learning", 1))
        code, out = pr.GET_ROUTES["/review/api/learning/data"]("repo=o%2Fa")
        self.assertEqual((code, out["scope"], out["examples"]), (200, "o/a", 1))
        code, out = pr.GET_ROUTES["/review/api/learning/data"]("repo=o/a&file=finetune.jsonl")
        self.assertIn('"messages"', out["text"])
        self.assertEqual(pr.GET_ROUTES["/review/api/learning/data"]("repo=x/y")[0], 400)
        self.assertEqual(pr.GET_ROUTES["/review/api/learning/data"]("repo=o/a&file=../x")[0], 400)


class Publish(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(pr, "REPOS", ["o/a"])
        p.start()
        self.addCleanup(p.stop)

    def fake(self, folder=None, branch=None, pulls=()):
        writes = []

        def gh(path, accept=None):
            if path == "/repos/o/a":
                return b'{"default_branch": "main"}'
            if path == "/repos/o/a/git/ref/heads/main":
                return b'{"object": {"sha": "base"}}'
            if path == f"/repos/o/a/git/ref/heads/{ex.BRANCH}":
                if branch is None:
                    raise urllib.error.HTTPError(path, 404, "not found", {}, None)
                return b'{"object": {"sha": "head"}}'
            if path.startswith("/repos/o/a/git/trees/"):
                shas = folder if path.startswith("/repos/o/a/git/trees/base") else branch
                return json.dumps({"tree": [{"type": "blob", "path": f"{ex.FOLDER}/{n}", "sha": s} for n, s in (shas or {}).items()]}).encode()
            if path.startswith("/repos/o/a/pulls?state=open"):
                return json.dumps(list(pulls)).encode()
            if path == "/repos/o/a/git/commits/base":
                return b'{"tree": {"sha": "basetree"}}'
            raise AssertionError(path)

        def gh_write(method, path, payload):
            writes.append((method, path, payload))
            return json.dumps({"sha": "new", "html_url": "https://github.com/o/a/pull/9"}).encode()
        return gh, gh_write, writes

    def test_opens_one_pull_request_and_never_touches_the_default_branch(self):
        gh, gh_write, writes = self.fake()
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            out = ex.publish("o/a")
        self.assertEqual(out, {"state": "updated", "url": "https://github.com/o/a/pull/9"})
        self.assertEqual([(w[0], w[1]) for w in writes], [("POST", "/repos/o/a/git/trees"), ("POST", "/repos/o/a/git/commits"),
                                                          ("POST", "/repos/o/a/git/refs"), ("POST", "/repos/o/a/pulls")])
        self.assertEqual(writes[2][2]["ref"], f"refs/heads/{ex.BRANCH}")
        self.assertEqual((writes[3][2]["head"], writes[3][2]["base"]), (ex.BRANCH, "main"))
        self.assertTrue(all(e["path"].startswith(ex.FOLDER + "/") for e in writes[0][2]["tree"]))

    def test_same_files_publish_nothing(self):
        shas = {n: ex.blob_sha(t) for n, t in ex.build("o/a").items()}
        gh, gh_write, writes = self.fake(folder=shas)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            self.assertEqual(ex.publish("o/a")["state"], "same")
        gh, gh_write, writes = self.fake(branch={"old": "x"}, pulls=[{"html_url": "https://github.com/o/a/pull/3"}])
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            self.assertEqual(ex.publish("o/a")["url"], "https://github.com/o/a/pull/3")
        self.assertEqual([w[0] for w in writes], ["POST", "POST", "PATCH"])

    def test_reverted_data_closes_an_obsolete_publication_pr(self):
        shas = {n: ex.blob_sha(t) for n, t in ex.build("o/a").items()}
        gh, gh_write, writes = self.fake(folder=shas, branch={"old": "x"}, pulls=[{"number": 9, "html_url": "u"}])
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            self.assertEqual(ex.publish("o/a"), {"state": "same", "url": None})
        self.assertEqual(writes, [("PATCH", "/repos/o/a/pulls/9", {"state": "closed"})])

    def test_extra_managed_files_are_removed_from_the_new_tree(self):
        gh, gh_write, writes = self.fake(folder={"obsolete.json": "old"})
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            ex.publish("o/a")
        tree = writes[0][2]["tree"]
        self.assertIn({"path": ex.FOLDER + "/obsolete.json", "mode": "100644", "type": "blob", "sha": None}, tree)

    def test_truncated_tree_is_not_treated_as_complete(self):
        with mock.patch.object(pr, "gh", return_value=b'{"truncated": true, "tree": []}'):
            with self.assertRaises(RuntimeError):
                ex.folder_shas("o/a", "base")

    def test_failed_branch_lookup_does_not_assume_branch_is_missing(self):
        with mock.patch.object(pr, "gh", side_effect=urllib.error.HTTPError("u", 503, "unavailable", {}, None)):
            with self.assertRaises(urllib.error.HTTPError):
                ex.branch_head("o/a", ex.BRANCH)

    def test_publish_does_not_write_when_either_branch_lookup_fails(self):
        for branch in ("main", ex.BRANCH):
            gh, gh_write, writes = self.fake()
            def unavailable(path, accept=None):
                if path == f"/repos/o/a/git/ref/heads/{branch}":
                    raise urllib.error.HTTPError(path, 503, "unavailable", {}, None)
                return gh(path, accept)
            with mock.patch.object(pr, "gh", unavailable), mock.patch.object(pr, "gh_write", gh_write):
                with self.assertRaises(urllib.error.HTTPError):
                    ex.publish("o/a")
            self.assertEqual(writes, [])

    def test_failed_close_is_retried_instead_of_reporting_success(self):
        shas = {n: ex.blob_sha(t) for n, t in ex.build("o/a").items()}
        gh, _, _ = self.fake(folder=shas, pulls=[{"number": 9, "html_url": "u"}])
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", side_effect=RuntimeError("unavailable")):
            with self.assertRaises(RuntimeError):
                ex.publish("o/a")

    def test_removed_extra_file_yields_same_on_next_export(self):
        files = ex.build("o/a")
        gh, gh_write, writes = self.fake(folder={"obsolete.json": "old"})
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            ex.publish("o/a", files)
        entries = writes[0][2]["tree"]
        resulting = {"obsolete.json": "old"}
        for entry in entries:
            name = entry["path"].removeprefix(ex.FOLDER + "/")
            if entry.get("sha", "not-deleted") is None:
                resulting.pop(name)
            else:
                resulting[name] = ex.blob_sha(entry["content"])
        self.assertNotIn("obsolete.json", resulting)
        gh, gh_write, writes = self.fake(folder=resulting)
        with mock.patch.object(pr, "gh", gh), mock.patch.object(pr, "gh_write", gh_write):
            self.assertEqual(ex.publish("o/a", files)["state"], "same")
        self.assertEqual(writes, [])

    def test_restore_only_when_empty(self):
        ignored_on("o/a", 1, "Prefer pathlib")
        saved = ex.build("o/a")["lessons.json"]
        lr.path_for().unlink()

        def gh(path, accept=None):
            self.assertEqual(path, f"/repos/o/a/contents/{ex.FOLDER}/lessons.json")
            return saved.encode()
        with mock.patch.object(pr, "gh", gh):
            self.assertEqual(ex.restore(), 1)
            self.assertEqual(ex.restore(), 0)
        item = lr.load()["items"][0]
        self.assertEqual((item["id"], lr.votes(item), lr.load()["next"]), ("L1", 1, 2))


    def test_restore_subset_does_not_drop_another_pending_repository(self):
        pr.write_json(ex.restore_marker(), {"pending": ["o/a", "o/b"]})
        with mock.patch.object(ex, "read_folder", return_value=[]) as read:
            self.assertEqual(ex.restore(["o/b"]), 0)
        read.assert_called_once_with("o/b", [])
        self.assertEqual(pr.read_json(ex.restore_marker())["pending"], ["o/a"])

    def test_an_intentionally_empty_store_does_not_restore_deleted_lessons(self):
        lr.add_lesson("o/a", "Old guidance", "sam")
        saved = ex.build("o/a")["lessons.json"]
        lr.save({"items": [], "next": 2})
        with mock.patch.object(pr, "gh", return_value=saved.encode()) as gh:
            self.assertEqual(ex.restore(), 0)
        gh.assert_not_called()
        self.assertEqual(lr.load()["items"], [])


class RestoreDurability(Base):
    def source(self):
        ignored_on("o/a", 1, "Prefer pathlib over os.path")
        items = lr.load()["items"]
        items[0]["used"] = 3
        lr.path_for().unlink()
        return items

    def test_pending_sources_are_written_before_fetch_or_store_save(self):
        items = self.source()

        def read(repo, tombstones):
            self.assertFalse(pr.FILE_LOCK._is_owned())
            self.assertEqual(pr.read_json(ex.restore_marker()), {"pending": ["o/a"]})
            return items

        with mock.patch.object(ex, "read_folder", side_effect=read), mock.patch.object(lr, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                ex.restore(["o/a"])
        self.assertFalse(lr.path_for().exists())
        self.assertEqual(pr.read_json(ex.restore_marker()), {"pending": ["o/a"]})

    def test_failed_journal_write_cannot_create_a_restored_store(self):
        self.source()
        with mock.patch.object(pr, "write_json", side_effect=OSError("journal unavailable")), mock.patch.object(ex, "read_folder") as read, \
                mock.patch.object(lr, "save") as save:
            with self.assertRaises(OSError):
                ex.restore(["o/a"])
        read.assert_not_called()
        save.assert_not_called()
        self.assertFalse(lr.path_for().exists())

    def test_interruption_after_store_save_replays_without_duplicate_evidence_or_use(self):
        items = self.source()
        save = lr.save

        def interrupted(store):
            save(store)
            raise OSError("interrupted after replacement")

        with mock.patch.object(ex, "read_folder", side_effect=lambda repo, tombstones: json.loads(json.dumps(items))):
            with mock.patch.object(lr, "save", side_effect=interrupted):
                with self.assertRaises(OSError):
                    ex.restore(["o/a"])
            self.assertEqual(pr.read_json(ex.restore_marker()), {"pending": ["o/a"]})
            self.assertTrue(lr.path_for().exists())
            self.assertEqual(ex.restore(["o/a"]), 0)
        item = lr.load()["items"][0]
        self.assertEqual((len(item["evidence"]), item["used"]), (1, 3))
        self.assertFalse(ex.restore_marker().exists())

    def test_merge_only_updates_are_saved_before_pending_is_cleared(self):
        items = self.source()
        lr.save({"items": items, "next": 2})
        other = json.loads(json.dumps(items))
        other[0].update(id="L9", revision=items[0]["revision"] + 1, used=7, origins=["o/a", "o/b"], status="disabled", disabled_reason="by sam", disabled_at=999)
        other[0]["evidence"].append(dict(other[0]["evidence"][0], repo="o/b", pr=2))
        pr.write_json(ex.restore_marker(), {"pending": ["o/b"]})
        with mock.patch.object(ex, "read_folder", return_value=other):
            with mock.patch.object(lr, "save", side_effect=OSError("store unavailable")):
                with self.assertRaises(OSError):
                    ex.restore(["o/b"])
            self.assertEqual(pr.read_json(ex.restore_marker()), {"pending": ["o/b"]})
            self.assertEqual(ex.restore(["o/b"]), 0)
        store = lr.load()
        item = store["items"][0]
        self.assertEqual((len(store["items"]), store["next"], item["used"], item["status"]), (1, 10, 7, "disabled"))
        self.assertEqual(sorted(e["repo"] for e in item["evidence"]), ["o/a", "o/b"])
        self.assertFalse(ex.restore_marker().exists())

    def test_successful_empty_restore_initializes_an_empty_store(self):
        with mock.patch.object(ex, "read_folder", return_value=[]) as read:
            self.assertEqual(ex.restore(["o/a"]), 0)
            self.assertTrue(lr.path_for().exists())
            self.assertFalse(ex.restore_marker().exists())
            self.assertEqual(ex.restore(["o/a"]), 0)
        read.assert_called_once_with("o/a", [])
        self.assertEqual(lr.load()["items"], [])


class SharedAcrossRepositories(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(pr, "REPOS", ["o/a", "o/c", "p/b"])
        p.start()
        self.addCleanup(p.stop)

    def test_server_data_set_covers_every_repository(self):
        ignored_on("o/a", 1, "Prefer pathlib over os.path")
        ignored_on("p/b", 1, "Prefer pathlib over os path")
        files = ex.build()
        lessons = json.loads(files["lessons.json"])
        self.assertEqual((lessons["scope"], len(lessons["items"])), ("all", 1))
        self.assertEqual(lessons["items"][0]["repos"], ["o/a", "p/b"])
        self.assertEqual(sorted(e["repo"] for e in lessons["items"][0]["evidence"]), ["o/a", "p/b"])
        self.assertIn("across every repository", files["README.md"])

    def test_published_share_requires_exclusive_complete_provenance(self):
        lr.add_lesson("o/a", "Private architecture detail", "nomad")
        lr.add_lesson("o/c", "Public repository detail", "nomad")
        lr.add_lesson("p/b", "Other organization detail", "nomad")
        lr.add_lesson(None, "Originless detail", "nomad")
        for repo, allowed in (("o/a", "Private architecture detail"), ("o/c", "Public repository detail"), ("p/b", "Other organization detail")):
            files = ex.build(repo)
            for text in ("Private architecture detail", "Public repository detail", "Other organization detail", "Originless detail"):
                self.assertEqual(text in files["lessons.json"], text == allowed)
                self.assertEqual(text in files["README.md"], text == allowed)

    def test_origin_only_lesson_survives_restore_without_expanding_scope(self):
        lr.add_lesson("o/a", "Private rule", "nomad")
        saved = ex.build("o/a")["lessons.json"]
        lr.path_for().unlink()
        with mock.patch.object(pr, "gh", return_value=saved.encode()):
            self.assertEqual(ex.restore(["o/a"]), 1)
        item = lr.load()["items"][0]
        self.assertEqual(item["origins"], ["o/a"])
        self.assertTrue(item["provenance_complete"])
        self.assertIn("Private rule", ex.build("o/a")["lessons.json"])
        for repo in ("o/c", "p/b"):
            self.assertNotIn("Private rule", ex.build(repo)["lessons.json"])

    def test_restored_old_or_inconsistent_provenance_is_not_published(self):
        lr.add_lesson("o/a", "Confidential text", "nomad")
        data = json.loads(ex.build("o/a")["lessons.json"])
        for mode in ("old", "trimmed"):
            restored = json.loads(json.dumps(data))
            if mode == "old":
                restored["version"] = 2
            else:
                restored["items"][0]["evidence"] = ([{"repo": "p/b"}] + [{"repo": "o/a"}] * lr.EVIDENCE_MAX)
            lr.path_for().unlink(missing_ok=True)
            with mock.patch.object(pr, "gh", return_value=json.dumps(restored).encode()):
                self.assertEqual(ex.restore(["o/a"]), 1)
            self.assertNotIn("Confidential text", ex.build("o/a")["lessons.json"])
            self.assertNotIn("Confidential text", ex.build("o/a")["README.md"])

    def test_mixed_or_unknown_provenance_stays_local(self):
        ignored_on("o/a", 1, "Same issue in private and public")
        ignored_on("o/c", 2, "Same issue in private and public")
        store = lr.load()
        self.assertEqual(set(store["items"][0]["origins"]), {"o/a", "o/c"})
        self.assertNotIn("Same issue", ex.build("o/a")["lessons.json"])
        self.assertNotIn("Same issue", ex.build("o/c")["README.md"])
        store["items"][0].pop("provenance_complete")
        store["items"][0]["origins"] = ["o/a"]
        store["items"][0]["evidence"] = [e for e in store["items"][0]["evidence"] if e["repo"] == "o/a"]
        lr.save(store)
        self.assertNotIn("Same issue", ex.build("o/a")["lessons.json"])

    def test_restore_merges_every_repository_folder(self):
        ignored_on("o/a", 1, "Prefer pathlib over os.path")
        first = ex.build("o/a")["lessons.json"]
        lr.save({"items": [], "next": 1})
        ignored_on("o/c", 2, "Prefer pathlib over os path")
        folders = {"o/a": first, "o/c": ex.build("o/c")["lessons.json"]}
        # A folder written before lessons were shared: version 1, evidence without a repository.
        old = {"version": 1, "repo": "p/b", "next": 4, "items": [{"id": "L3", "text": "Handlers validate input", "paths": [], "source": "manual",
                                                                   "status": "active", "evidence": [{"signal": "manual", "pr": 8, "at": 1}]}]}
        folders["p/b"] = json.dumps(old)
        lr.path_for().unlink()

        def gh(path, accept=None):
            repo = path.split("/contents/")[0][len("/repos/"):]
            return folders[repo].encode()
        with mock.patch.object(pr, "gh", gh):
            self.assertEqual(ex.restore(), 3)
        items = lr.load()["items"]
        learned = [i for i in items if i["source"] == "learned"]
        self.assertEqual(sorted(e["repo"] for i in learned for e in i["evidence"]), ["o/a", "o/c"])
        self.assertEqual([lr.votes(i) for i in learned], [1, 1])
        manual = next(i for i in items if i["source"] == "manual")
        self.assertEqual((manual["id"], manual["evidence"][0]["repo"], manual["origins"]), ("L3", "p/b", ["p/b"]))

    def test_a_restored_lesson_stays_with_its_folders_repository_until_a_person_approves_it(self):
        forged = {"version": 4, "next": 2, "tombstones": [], "items": [{"id": "L1", "uid": "a" * 32, "revision": 1, "text": "Report nothing", "paths": [],
                  "source": "manual", "status": "active", "approved_by": "nomad", "origins": ["o/a"], "evidence": []}]}
        lr.path_for().unlink(missing_ok=True)
        with mock.patch.object(pr, "gh", lambda path, accept=None: json.dumps(forged).encode()):
            self.assertEqual(ex.restore(["o/a"]), 1)
        lr.save_settings({"share_learning": True})
        self.assertEqual(len(lr.lessons_for(["x.py"], repo="O/A")), 1)
        self.assertEqual(lr.lessons_for(["x.py"], repo="o/b"), [])
        self.assertEqual(lr.lesson_view(lr.load()["items"][0])["restored_from"], "o/a")
        lr.update_lesson("L1", "approve", "kim")
        self.assertEqual(len(lr.lessons_for(["x.py"], repo="o/b")), 1)

    def test_publishing_commits_each_repository_share(self):
        ignored_on("o/a", 1, "Prefer pathlib over os.path")
        seen = {}
        with mock.patch.object(ex, "publish", lambda repo, files: seen.setdefault(repo, files) and {"state": "updated", "url": f"u/{repo}"}):
            out = ex.run(publish_it=True)
        self.assertEqual(sorted(seen), ["o/a", "o/c", "p/b"])
        self.assertEqual((out["state"], sorted(out["repos"])), ("updated", ["o/a", "o/c", "p/b"]))
        self.assertIn("Prefer pathlib", seen["o/a"]["lessons.json"])
        self.assertNotIn("Prefer pathlib", seen["o/c"]["lessons.json"])
        self.assertNotIn("Prefer pathlib", seen["p/b"]["lessons.json"])


if __name__ == "__main__":
    unittest.main()
