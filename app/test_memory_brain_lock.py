"""Checks the Second Brain's writers share one JSON file safely: the review server and the MCP server write it from separate processes."""
import json
import multiprocessing
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import chat
import memory_brain


def writer(folder, tag, count):
    memory_brain.path = lambda: Path(folder) / "chat-memory.json"
    memory_brain._docs_map = lambda: {}
    chat.is_banned_caller = lambda who, ip="": (False, "")
    chat.is_lockdown = lambda: False
    for i in range(count):
        memory_brain.write_entry("agent:" + tag, title=f"{tag}-{i}", content="x")


class SharedFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.file = self.folder / "chat-memory.json"
        self.addCleanup(self.tmp.cleanup)
        self.path = mock.patch.object(memory_brain, "path", lambda: self.file)
        self.path.start()
        self.addCleanup(self.path.stop)
        self.docs = mock.patch.object(memory_brain, "_docs_map", lambda: {})
        self.docs.start()
        self.addCleanup(self.docs.stop)
        self.banned = mock.patch.object(chat, "is_banned_caller", lambda who, ip="": (False, ""))
        self.banned.start()
        self.addCleanup(self.banned.stop)
        self.lockdown = mock.patch.object(chat, "is_lockdown", lambda: False)
        self.lockdown.start()
        self.addCleanup(self.lockdown.stop)

    def test_a_full_brain_drops_the_oldest_study_entry_before_a_persons(self):
        with mock.patch.object(memory_brain, "MAX_ENTRIES", 3):
            memory_brain.write_entry("alice", title="person-old", content="x")
            memory_brain.write_entry(memory_brain.STUDY_AUTHOR, title="study-1", content="x")
            memory_brain.write_entry(memory_brain.STUDY_AUTHOR, title="study-2", content="x")
            memory_brain.write_entry("bob", title="person-new", content="x")
            titles = lambda: sorted(e["title"] for e in json.loads(self.file.read_text(encoding="utf-8"))["entries"])
            self.assertEqual(titles(), ["person-new", "person-old", "study-2"])
            memory_brain.write_entry("carol", title="person-3", content="x")
            memory_brain.write_entry("dave", title="person-4", content="x")
            self.assertEqual(titles(), ["person-3", "person-4", "person-new"])

    def test_three_processes_keep_every_entry_and_no_shared_id(self):
        procs = [multiprocessing.Process(target=writer, args=(str(self.folder), tag, 20)) for tag in "abc"]
        for p in procs:
            p.start()
        for p in procs:
            p.join()
        self.assertEqual([p.exitcode for p in procs], [0, 0, 0])
        data = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual(len(data["entries"]), 60)
        self.assertEqual(len({e["id"] for e in data["entries"]}), 60, "two writers used the same id")
        self.assertEqual(sorted(e["title"] for e in data["entries"]), sorted(f"{t}-{i}" for t in "abc" for i in range(20)))
        self.assertEqual(data["next_id"], 61)

    def test_the_review_server_still_takes_the_lock_file_the_mcp_process_uses(self):
        real = memory_brain.core.file_lock
        self.file.with_suffix(".lock").write_text("x")
        with mock.patch.object(memory_brain.core, "EMBEDDED", True), mock.patch.object(memory_brain.core, "file_lock", lambda path, **kw: real(path, wait=0.2, **kw)):
            with self.assertRaisesRegex(ValueError, "another call is writing"):
                memory_brain.write_entry("example-user", title="Notes", content="Body")

    def test_the_writers_and_readers_take_the_same_lock(self):
        taken = []

        class Held:
            def __init__(self, path):
                self.path = path

            def __enter__(self):
                taken.append(str(self.path))
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(memory_brain.core, "file_lock", lambda path, **kw: Held(path)):
            entry = memory_brain.write_entry("example-user", title="Notes", content="Body")["entry"]
            memory_brain.list_entries()
            memory_brain.read_entry(entry["id"])
            memory_brain.delete_entry("example-user", entry["id"])
        self.assertEqual(taken, [str(self.file)] * 4)
