"""The queue and control files a worker reads, written so that two writers cannot tear a line.

The worker takes a line only once its newline is there, so a partial write is never mistaken for a
job. Everything here writes whole lines and takes a lock around the append, so that several
processes may share one queue.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import Iterator

try:  # pragma: no cover - the import depends on the platform
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None

try:  # pragma: no cover - the import depends on the platform
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


@contextlib.contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Holds an exclusive lock on `path` for the duration of the block."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+b")
    try:
        if msvcrt is not None:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        elif fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if msvcrt is not None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            elif fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def append_line(path: Path, line: str) -> None:
    """Appends one whole line, under a lock, and flushes it to the file system."""
    if "\n" in line.strip():
        raise ValueError("a queue line must not contain a newline")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (line.rstrip("\n") + "\n").encode("utf-8")
    with file_lock(path.with_name(path.name + ".lock")):
        with open(path, "ab") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())


def write_atomic(path: Path, text: str) -> None:
    """Replaces `path` with `text` in one step, so a reader sees the old file or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(path.parent), prefix=path.name + ".", suffix=".partial", delete=False
    )
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(handle.name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(handle.name)
        raise


def read_lines(path: Path) -> list[str]:
    """The non-empty, non-comment lines of a control file."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def add_to_list(path: Path, entry: str) -> None:
    """Adds `entry` to a control file that holds a list, without losing what is already there."""
    entries = read_lines(path)
    if entry in entries:
        return
    entries.append(entry)
    write_atomic(path, "".join(f"{line}\n" for line in entries))


def read_json_lines(path: Path, offset: int = 0) -> list[dict]:
    """Every complete JSON line of a log or trace file from `offset` bytes in, skipping a line that
    is still being written.

    A file that is shorter than `offset` was replaced, and is read from its start.
    """
    import json

    try:
        size = path.stat().st_size
        with open(path, "rb") as handle:
            handle.seek(offset if size >= offset else 0)
            text = handle.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return []
    entries = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries
