"""safe_io: reads and writes under a root that a symlink swap cannot redirect (review F-2)."""

import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from org_context import safe_io

POSIX_DIR_FD = safe_io._DIR_FD


def can_symlink(base):
    try:
        (base / ".probe").symlink_to(base)
    except (OSError, NotImplementedError):
        return False
    (base / ".probe").unlink()
    return True


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "root"
        (self.root / "d").mkdir(parents=True)
        (self.root / "d/f.txt").write_bytes(b"inside\n")
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "f.txt").write_bytes(b"SECRET\n")
        self.symlinks = can_symlink(self.base)

    def reason(self, func, *args):
        with self.assertRaises(safe_io.UnsafePath) as ctx:
            func(self.root, *args)
        return ctx.exception.reason


class ReadTests(Base):
    def test_reads_and_limits(self):
        self.assertEqual(safe_io.read_bytes(self.root, "d/f.txt", 100), b"inside\n")
        self.assertEqual(safe_io.read_bytes(self.root, "d/f.txt", 2), b"ins")
        self.assertEqual(
            safe_io.read_bounded(self.root, "d/f.txt", 100), (b"inside\n", 7)
        )
        self.assertEqual(safe_io.read_bounded(self.root, "d/f.txt", 3), (None, 7))
        with mock.patch.object(safe_io, "_read_fd", return_value=b"x" * 10):
            self.assertEqual(safe_io.read_bounded(self.root, "d/f.txt", 8), (None, 10))

    def test_missing_directory_and_bad_paths(self):
        self.assertEqual(self.reason(safe_io.read_bytes, "d/none.txt", 10), "missing")
        self.assertEqual(self.reason(safe_io.read_bytes, "none/f.txt", 10), "missing")
        self.assertEqual(self.reason(safe_io.read_bytes, "d", 10), "not_a_file")
        self.assertEqual(self.reason(safe_io.read_bytes, "d/f.txt/x", 10), "not_a_file")
        for bad in ("../outside/f.txt", "d//f.txt", "./d/f.txt", "d\\f.txt", ""):
            with self.subTest(path=bad):
                self.assertEqual(self.reason(safe_io.read_bytes, bad, 10), "missing")

    def test_symlinks_anywhere_on_the_path_are_refused(self):
        if not self.symlinks:
            self.skipTest("symlinks unavailable")
        (self.root / "link_dir").symlink_to(self.outside, target_is_directory=True)
        (self.root / "d/link.txt").symlink_to(self.outside / "f.txt")
        self.assertEqual(
            self.reason(safe_io.read_bytes, "link_dir/f.txt", 10), "symlink"
        )
        self.assertEqual(self.reason(safe_io.read_bytes, "d/link.txt", 10), "symlink")

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs mkfifo")
    def test_fifo_is_not_a_file_and_does_not_block(self):
        os.mkfifo(self.root / "d/pipe")
        self.assertEqual(self.reason(safe_io.read_bytes, "d/pipe", 10), "not_a_file")

    @unittest.skipUnless(POSIX_DIR_FD, "dir_fd walk is POSIX only")
    def test_directory_swapped_for_a_symlink_mid_walk_is_not_followed(self):
        """The race the review describes: 'd' is replaced by a link right before it is opened."""
        if not self.symlinks:
            self.skipTest("symlinks unavailable")
        real_open = os.open
        swapped = []

        def racing_open(path, flags, *args, **kwargs):
            if path == "d" and kwargs.get("dir_fd") is not None and not swapped:
                os.rename(self.root / "d", self.root / "d_real")
                (self.root / "d").symlink_to(self.outside, target_is_directory=True)
                swapped.append(True)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(safe_io.os, "open", racing_open):
            self.assertEqual(self.reason(safe_io.read_bytes, "d/f.txt", 100), "symlink")
        self.assertTrue(swapped)

    @unittest.skipUnless(POSIX_DIR_FD, "dir_fd walk is POSIX only")
    def test_other_open_errors_propagate(self):
        with (
            mock.patch.object(
                safe_io.os, "open", side_effect=OSError(errno.EACCES, "denied")
            ),
            self.assertRaises(PermissionError),
        ):
            safe_io.read_bytes(self.root, "d/f.txt", 10)
        exc = OSError(errno.EACCES, "denied")
        self.assertIs(safe_io._classify(exc, "x", "nope", None), exc)


class FallbackTests(Base):
    """Platforms without dir_fd (Windows): lstat checks plus an identity check after open."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(safe_io, "_DIR_FD", False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_reads_and_refusals(self):
        self.assertEqual(safe_io.read_bytes(self.root, "d/f.txt", 100), b"inside\n")
        self.assertEqual(self.reason(safe_io.read_bytes, "d/none.txt", 10), "missing")
        self.assertEqual(self.reason(safe_io.read_bytes, "d", 10), "not_a_file")
        self.assertEqual(self.reason(safe_io.read_bytes, "d/f.txt/x", 10), "not_a_file")
        if self.symlinks:
            (self.root / "link_dir").symlink_to(self.outside, target_is_directory=True)
            self.assertEqual(
                self.reason(safe_io.read_bytes, "link_dir/f.txt", 10), "symlink"
            )

    def test_file_swapped_between_check_and_open_is_detected(self):
        real_identity = safe_io._identity

        def stale_identity(path):
            info, (dev, ino) = real_identity(path)
            return info, (dev, ino + 1) if str(path).endswith("f.txt") else (dev, ino)

        with mock.patch.object(safe_io, "_identity", stale_identity):
            self.assertEqual(self.reason(safe_io.read_bytes, "d/f.txt", 10), "changed")

    def test_writes(self):
        safe_io.write_text_atomic(self.root, "d/out.txt", "x\n")
        self.assertEqual((self.root / "d/out.txt").read_bytes(), b"x\n")
        self.assertEqual(
            self.reason(safe_io.write_text_atomic, "none/out.txt", "x"), "missing"
        )
        if self.symlinks:
            (self.root / "link_dir").symlink_to(self.outside, target_is_directory=True)
            (self.root / "d/link.txt").symlink_to(self.outside / "f.txt")
            self.assertEqual(
                self.reason(safe_io.write_text_atomic, "link_dir/x", "x"), "symlink"
            )
            self.assertEqual(
                self.reason(safe_io.write_text_atomic, "d/link.txt", "x"), "symlink"
            )
            self.assertEqual((self.outside / "f.txt").read_bytes(), b"SECRET\n")

    def test_parent_swapped_while_writing_is_refused(self):
        if not self.symlinks:
            self.skipTest("symlinks unavailable")
        real = safe_io._parent_identities
        calls = []

        def swap_after_first_check(root, parts, relative):
            calls.append(relative)
            if (
                len(calls) == 2
            ):  # after the temporary file is written, before the rename
                (self.root / "d").rename(self.root / "d-moved")
                (self.root / "d").symlink_to(self.outside, target_is_directory=True)
            return real(root, parts, relative)

        with mock.patch.object(safe_io, "_parent_identities", swap_after_first_check):
            reason = self.reason(safe_io.write_text_atomic, "d/f.txt", "x")
        self.assertEqual(reason, "symlink")
        self.assertEqual(sorted(os.listdir(self.outside)), ["f.txt"])
        self.assertEqual((self.outside / "f.txt").read_bytes(), b"SECRET\n")
        # The temporary file is not removed through the swapped path.
        moved = self.root / "d-moved"
        self.assertEqual(sorted(os.listdir(moved)), ["f.txt", "f.txt.tmp"])
        self.assertEqual((moved / "f.txt").read_bytes(), b"inside\n")

    def test_parent_replaced_by_another_directory_is_refused(self):
        real = safe_io._parent_identities
        calls = []

        def replace_after_first_check(root, parts, relative):
            calls.append(relative)
            if len(calls) == 2:
                (self.root / "d").rename(self.root / "d-moved")
                (self.root / "d").mkdir()
            return real(root, parts, relative)

        with mock.patch.object(
            safe_io, "_parent_identities", replace_after_first_check
        ):
            reason = self.reason(safe_io.write_text_atomic, "d/f.txt", "x")
        self.assertEqual(reason, "changed")
        self.assertEqual(os.listdir(self.root / "d"), [])
        self.assertEqual((self.root / "d-moved/f.txt").read_bytes(), b"inside\n")


class WriteTests(Base):
    def test_atomic_write_replaces_content(self):
        safe_io.write_text_atomic(self.root, "d/f.txt", "new\n")
        self.assertEqual((self.root / "d/f.txt").read_bytes(), b"new\n")
        (self.root / "d/f.txt.tmp").write_text("stale temp")
        safe_io.write_text_atomic(self.root, "d/f.txt", "newer\n")
        self.assertEqual((self.root / "d/f.txt").read_bytes(), b"newer\n")
        self.assertFalse((self.root / "d/f.txt.tmp").exists())
        safe_io.write_text_atomic(self.root, "d/created.txt", "c")
        self.assertEqual((self.root / "d/created.txt").read_text(), "c")

    def test_symlinked_parent_or_target_is_never_written_through(self):
        if not self.symlinks:
            self.skipTest("symlinks unavailable")
        (self.root / "link_dir").symlink_to(self.outside, target_is_directory=True)
        (self.root / "d/link.txt").symlink_to(self.outside / "f.txt")
        self.assertEqual(
            self.reason(safe_io.write_text_atomic, "link_dir/f.txt", "x"), "symlink"
        )
        self.assertEqual(
            self.reason(safe_io.write_text_atomic, "d/link.txt", "x"), "symlink"
        )
        self.assertEqual((self.outside / "f.txt").read_bytes(), b"SECRET\n")
        self.assertTrue((self.root / "d/link.txt").is_symlink())
        self.assertFalse((self.root / "d/link.txt.tmp").exists())


class _OnFallback:
    """Run a whole test class through the path without dir_fd, the one Windows takes.

    A Windows-only divergence (a path through a file reported as missing) once surfaced only in
    Windows CI; running every case through both paths catches that on Linux.
    """

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(safe_io, "_DIR_FD", False)
        patcher.start()
        self.addCleanup(patcher.stop)


class ReadTestsOnFallback(_OnFallback, ReadTests):
    def test_directory_swapped_for_a_symlink_mid_walk_is_not_followed(self):
        self.skipTest("the descriptor walk does not exist on the fallback path")

    def test_other_open_errors_propagate(self):
        self.skipTest("the descriptor walk does not exist on the fallback path")


class WriteTestsOnFallback(_OnFallback, WriteTests):
    pass


if __name__ == "__main__":
    unittest.main()
