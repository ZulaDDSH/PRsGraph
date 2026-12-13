import os
from pathlib import Path
from unittest import mock

from test_pr_review import Base
import checkout_storage as storage
import pr_review as pr


MOUNT = "31 20 8:7 / /checkouts rw,relatime - ext4 /dev/test rw\n"
OTHER = "20 1 0:1 / / rw - overlay overlay rw\n"


class MountValidation(Base):
    def verify(self, mounts=MOUNT + OTHER, blocks=100, size=4096, device=None, ceiling=409600):
        root = Path("/checkouts")
        with mock.patch.object(Path, "resolve", return_value=root), mock.patch.object(Path, "read_text", return_value=mounts), \
                mock.patch.object(Path, "stat", return_value=mock.Mock(st_dev=device if device is not None else os.makedev(8, 7))), \
                mock.patch.object(os, "statvfs", return_value=mock.Mock(f_blocks=blocks, f_frsize=size)):
            storage.verify(root, ceiling)

    def test_bounded_disk_filesystems_are_accepted(self):
        self.verify()
        self.verify(mounts=MOUNT.replace("ext4", "xfs") + OTHER)

    def test_missing_duplicate_subdirectory_shared_and_nested_mounts_are_rejected(self):
        cases = [OTHER, MOUNT + MOUNT, MOUNT.replace(" / /checkouts", " /cache /checkouts"),
                 MOUNT + "32 20 8:7 / /work rw - ext4 /dev/test rw\n",
                 MOUNT + "32 31 8:8 / /checkouts/repo rw - ext4 /dev/other rw\n"]
        for mounts in cases:
            with self.subTest(mounts=mounts), self.assertRaises(ValueError):
                self.verify(mounts=mounts)

    def test_non_disk_readonly_unbounded_and_unverifiable_storage_is_rejected(self):
        for filesystem in ("overlay", "tmpfs", "nfs", "btrfs"):
            with self.subTest(filesystem=filesystem), self.assertRaises(ValueError):
                self.verify(mounts=MOUNT.replace("ext4", filesystem))
        for change in ({"blocks": 101}, {"blocks": 0}, {"size": 0}, {"ceiling": 0},
                       {"device": os.makedev(8, 9)}, {"mounts": MOUNT.replace("rw,relatime", "ro,relatime")},
                       {"mounts": "incomplete"}, {"mounts": "1 - "}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify(**change)

    def test_symlink_and_mountinfo_read_failures_are_rejected(self):
        with mock.patch.object(Path, "resolve", return_value=Path("/elsewhere")), self.assertRaises(ValueError):
            storage.verify(Path("/checkouts"), 409600)
        with mock.patch.object(Path, "resolve", return_value=Path("/checkouts")), \
                mock.patch.object(Path, "read_text", side_effect=OSError("unreadable")), self.assertRaises(OSError):
            storage.verify(Path("/checkouts"), 409600)

    def test_mount_paths_are_unescaped_before_nested_mount_check(self):
        nested = "32 31 8:8 / /checkouts/a\\040b rw - ext4 /dev/other rw\n"
        with self.assertRaises(ValueError):
            self.verify(mounts=MOUNT + nested)

    def test_service_storage_cannot_be_used_as_checkout_disk(self):
        with mock.patch.object(storage, "verify") as verify:
            for root in (pr.DATA, pr.DATA / "checkouts", pr.DATA.parent):
                with self.subTest(root=root), self.assertRaises(ValueError):
                    pr.verify_checkout_storage(root)
            verify.assert_not_called()

    def test_approved_capacity_is_passed_to_filesystem_validation(self):
        with mock.patch.dict(os.environ, {"CHECKOUT_CAPACITY_BYTES": "9000000000"}), \
                mock.patch.object(storage, "verify") as verify, mock.patch.object(os, "access", return_value=True):
            pr.verify_checkout_storage(Path("/checkouts"))
        verify.assert_called_once_with(Path("/checkouts"), 9000000000)

    def test_service_permission_check_rejects_inaccessible_valid_mount(self):
        with mock.patch.object(storage, "verify"), mock.patch.object(os, "access", return_value=False) as access, \
                self.assertRaises(PermissionError):
            pr.verify_checkout_storage(Path("/checkouts"))
        access.assert_called_once_with(Path("/checkouts"), os.R_OK | os.W_OK | os.X_OK, effective_ids=True)

    def test_listing_or_creation_failure_preserves_old_checkouts_and_skips_git(self):
        root = pr.checkout_root()
        old = root / "old"
        old.mkdir(parents=True)
        os.utime(old, (1, 1))
        for target, name in ((Path, "iterdir"), (pr.tempfile, "mkdtemp")):
            with self.subTest(operation=name), mock.patch.object(pr, "verify_checkout_storage"), \
                    mock.patch.object(target, name, side_effect=PermissionError("denied")), \
                    mock.patch.object(pr.isolation, "remove_tree") as remove, \
                    mock.patch.object(pr, "run_limited") as git, mock.patch.object(pr.appauth, "token", return_value="token"):
                self.assertIsNone(pr.checkout("o/a", 3))
                if name == "iterdir":
                    pr.clear_checkouts()
                remove.assert_not_called()
                git.assert_not_called()
                self.assertTrue(old.exists())
                self.assertFalse(any(path.parent == root for path in pr.ACTIVE_CHECKOUTS))

    def test_partial_directory_listing_does_not_start_cleanup(self):
        root = pr.checkout_root()
        old = root / "old"
        old.mkdir(parents=True)

        def interrupted_listing(path):
            yield old
            raise PermissionError("listing interrupted")

        with mock.patch.object(pr, "verify_checkout_storage"), mock.patch.object(Path, "iterdir", interrupted_listing), \
                mock.patch.object(pr.isolation, "remove_tree") as remove:
            pr.clear_checkouts()
        remove.assert_not_called()

    def test_invalid_storage_preserves_existing_files_and_never_starts_git(self):
        root = pr.checkout_root()
        existing = root / "old"
        existing.mkdir(parents=True)
        for error in (ValueError("unbounded"), OSError("missing mountinfo"), AttributeError("no statvfs")):
            with self.subTest(error=error), mock.patch.object(pr, "verify_checkout_storage", side_effect=error), \
                    mock.patch.object(pr, "run_limited") as git, mock.patch.object(pr.appauth, "token") as token, \
                    mock.patch.object(pr.isolation, "remove_tree") as remove:
                self.assertIsNone(pr.checkout("o/a", 3))
                pr.clear_checkouts()
                git.assert_not_called()
                token.assert_not_called()
                remove.assert_not_called()
                self.assertTrue(existing.exists())

    def test_startup_clears_children_but_keeps_mount_and_filesystem_recovery_folder(self):
        root = pr.checkout_root()
        (root / "old").mkdir(parents=True)
        (root / "lost+found").mkdir()
        with mock.patch.object(pr, "verify_checkout_storage"):
            pr.clear_checkouts()
        self.assertEqual(list(root.iterdir()), [root / "lost+found"])

    def test_mount_is_rechecked_by_git_guard_and_failure_removes_partial_checkout(self):
        def run(cmd, cwd, env, guard):
            guard()
            raise AssertionError("invalid mount accepted")

        with mock.patch.object(pr, "verify_checkout_storage", side_effect=[None, ValueError("mount changed")]) as verify, \
                mock.patch.object(pr, "run_limited", side_effect=run), mock.patch.object(pr.appauth, "token", return_value="token"):
            self.assertIsNone(pr.checkout("o/a", 3))
        self.assertEqual(verify.call_count, 2)
        self.assertEqual(list(pr.checkout_root().iterdir()), [])
