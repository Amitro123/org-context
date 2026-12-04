"""Race-free reads and writes of repository files under a scan root.

Checking a path (lstat, is_symlink) and then opening it by name leaves a window in which a
component can be swapped for a symlink (TOCTOU). Here nothing is resolved by name twice:

* POSIX: every directory component is opened relative to its parent's descriptor with
  O_NOFOLLOW | O_DIRECTORY, and the file itself with O_NOFOLLOW | O_NONBLOCK; the kind check is
  fstat on the descriptor that was actually opened. Writes create a temporary file and rename
  it inside the same directory descriptor.
* Elsewhere (Windows has no dir_fd): components are checked with lstat, the file is opened, and
  its fstat identity (device, inode) must equal the lstat identity, so a swap between the check
  and the open is detected instead of followed. Writes re-check every parent's identity after
  writing the temporary file and before the rename; that narrows the window to the rename
  itself but, unlike the POSIX path, does not close it.

The root itself must already be a resolved, non-symlink directory.
"""

import contextlib
import errno
import os
import stat
from pathlib import Path

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_BINARY = getattr(os, "O_BINARY", 0)
_DIR_FD = bool(_NOFOLLOW and _DIRECTORY) and os.open in os.supports_dir_fd
_SYMLINK_ERRNOS = {errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP)}
_CHUNK = 65_536


class UnsafePath(OSError):  # noqa: N818 - an OSError subclass, caught as such by callers
    """reason is one of: symlink, missing, not_a_file, changed."""

    def __init__(self, reason, relative):
        super().__init__(f"{relative}: {reason.replace('_', ' ')}")
        self.reason = reason


def _parts(relative):
    parts = relative.split("/")
    if not parts or any(p in ("", ".", "..") for p in parts) or "\\" in relative:
        raise UnsafePath("missing", relative)
    return parts


def _classify(exc, relative, name=None, dir_fd=None):
    """Map an open() failure to a reason. Linux reports a symlink opened with
    O_DIRECTORY | O_NOFOLLOW as ENOTDIR, so the entry itself is checked (lstat, same dir_fd)."""
    if name is not None and dir_fd is not None:
        try:
            if stat.S_ISLNK(
                os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
            ):
                return UnsafePath("symlink", relative)
        except OSError:
            pass
    if exc.errno in _SYMLINK_ERRNOS:
        return UnsafePath("symlink", relative)
    if exc.errno == errno.ENOTDIR:
        return UnsafePath("not_a_file", relative)
    if exc.errno == errno.ENOENT:
        return UnsafePath("missing", relative)
    return exc


def _open_parent(root, parts, relative):
    """Descriptor of the directory holding the last component, walked without following links."""
    fd = os.open(str(root), os.O_RDONLY | _DIRECTORY)
    try:
        for part in parts[:-1]:
            try:
                child = os.open(part, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                raise _classify(exc, relative, part, fd) from None
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _identity(path):
    info = os.lstat(path)
    return info, (info.st_dev, info.st_ino)


def _open_fallback(root, parts, relative):
    current = Path(root)
    for n, part in enumerate(parts):
        current = current / part
        try:
            info, expected = _identity(current)
        except FileNotFoundError:
            raise UnsafePath("missing", relative) from None
        if stat.S_ISLNK(info.st_mode):
            raise UnsafePath("symlink", relative)
        # Windows reports a path through a file as "not found"; POSIX says ENOTDIR. Same answer.
        if n < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise UnsafePath("not_a_file", relative)
    if not stat.S_ISREG(info.st_mode):
        raise UnsafePath("not_a_file", relative)
    fd = os.open(str(current), os.O_RDONLY | _BINARY | _NONBLOCK)
    opened = os.fstat(fd)
    if (opened.st_dev, opened.st_ino) != expected:
        os.close(fd)
        raise UnsafePath("changed", relative)
    return fd


def open_regular(root, relative):
    """Open root/relative for reading; return (fd, fstat). Raises UnsafePath."""
    parts = _parts(relative)
    if _DIR_FD:
        parent = _open_parent(root, parts, relative)
        try:
            fd = os.open(parts[-1], os.O_RDONLY | _NOFOLLOW | _NONBLOCK, dir_fd=parent)
        except OSError as exc:
            raise _classify(exc, relative, parts[-1], parent) from None
        finally:
            os.close(parent)
    else:
        fd = _open_fallback(root, parts, relative)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise UnsafePath("not_a_file", relative)
    return fd, info


def _read_fd(fd, limit):
    chunks = []
    remaining = limit
    while remaining > 0:
        chunk = os.read(fd, min(remaining, _CHUNK))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_bytes(root, relative, limit):
    """Read at most limit + 1 bytes, so the caller can tell an oversized file apart."""
    fd, _ = open_regular(root, relative)
    try:
        return _read_fd(fd, limit + 1)
    finally:
        os.close(fd)


def read_bounded(root, relative, max_bytes):
    """Read the whole file, or return (None, size) when it is larger than max_bytes."""
    fd, info = open_regular(root, relative)
    try:
        if info.st_size > max_bytes:
            return None, info.st_size
        data = _read_fd(fd, max_bytes + 1)
        if len(data) > max_bytes:  # grew after fstat
            return None, len(data)
        return data, len(data)
    finally:
        os.close(fd)


def _parent_identities(root, parts, relative):
    """lstat identity of each parent directory; refuses symlinks and non-directories."""
    current, identities = Path(root), []
    for part in parts[:-1]:
        current = current / part
        try:
            info, identity = _identity(current)
        except FileNotFoundError:
            raise UnsafePath("missing", relative) from None
        if stat.S_ISLNK(info.st_mode):
            raise UnsafePath("symlink", relative)
        if not stat.S_ISDIR(info.st_mode):
            raise UnsafePath("missing", relative)
        identities.append(identity)
    return current, identities


def _write_fallback(root, parts, relative, temporary, data):
    """Write without dir_fd: narrows the window, but is not race-free like the POSIX path.

    The parents are checked by name before the temporary file is created and again just before
    the rename; a parent swapped for a symlink or another directory in between is refused, and
    the temporary file is left in the directory it was written to. A swap in the instant between
    that re-check and os.replace is not detected: without directory descriptors it cannot be.
    """
    directory, before = _parent_identities(root, parts, relative)
    target, scratch = directory / parts[-1], directory / temporary
    with contextlib.suppress(FileNotFoundError):
        os.unlink(scratch)
    fd = os.open(
        str(scratch), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BINARY | _NOFOLLOW, 0o644
    )
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    try:
        after = _parent_identities(root, parts, relative)[1]
    except UnsafePath as exc:
        reason = "changed" if exc.reason == "missing" else exc.reason
        raise UnsafePath(reason, relative) from None
    if after != before:
        # The temporary file stays where it was written: removing it by name now would
        # follow the swapped path.
        raise UnsafePath("changed", relative)
    try:
        if target.is_symlink():
            raise UnsafePath("symlink", relative)
        os.replace(scratch, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(scratch)
        raise


def write_text_atomic(root, relative, text):
    """Replace root/relative with text (UTF-8, LF) without following links on the way."""
    parts = _parts(relative)
    data = text.encode("utf-8")
    temporary = parts[-1] + ".tmp"
    if not _DIR_FD:
        _write_fallback(root, parts, relative, temporary, data)
        return
    parent = _open_parent(root, parts, relative)
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=parent)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW
        fd = os.open(temporary, flags, 0o644, dir_fd=parent)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view) :]
        finally:
            os.close(fd)
        try:
            if stat.S_ISLNK(
                os.stat(parts[-1], dir_fd=parent, follow_symlinks=False).st_mode
            ):
                os.unlink(temporary, dir_fd=parent)
                raise UnsafePath("symlink", relative)
        except FileNotFoundError:
            pass
        # rename() replaces a symlink entry itself, never its target.
        os.replace(temporary, parts[-1], src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        os.close(parent)
