# SPDX-License-Identifier: GPL-3.0-or-later
"""A connector's own folder on the extensions volume. The connector names files; only IceTune opens them."""
import os

MAX_READ = 512 * 1024
MAX_NAMES = 10_000


class FileError(Exception):
    pass


class Folder:
    def __init__(self, root):
        self.root = os.fspath(root)

    def open(self, path: str, directory: bool = False) -> int:
        """A descriptor for a file inside the folder. Every step is opened from the one before and no link is ever
        followed, so no name leads outside, even while someone changes the folder."""
        if not isinstance(path, str) or len(path) > 1000 or "\0" in path or path.startswith("/"):
            raise FileError("not a path inside the connector's folder")
        steps = [s for s in path.split("/") if s not in ("", ".")]
        if ".." in steps or not (steps or directory):
            raise FileError("not a path inside the connector's folder")
        folder = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
        try:
            at = os.open(self.root, folder)
            for i, step in enumerate(steps):
                last = i == len(steps) - 1 and not directory
                # O_NONBLOCK: a named pipe must not hold IceTune up
                flags = (os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC if last else folder) | os.O_NOFOLLOW
                try:
                    inner = os.open(step, flags, dir_fd=at)
                finally:
                    os.close(at)
                at = inner
        except (OSError, UnicodeEncodeError):
            raise FileError("no such file") from None
        if not directory and not os.path.isfile(at):
            os.close(at)
            raise FileError("not a file")
        return at

    def read(self, path: str, most: int = MAX_READ) -> bytes:
        with open(self.open(path), "rb") as f:
            data = f.read(most + 1)
        if len(data) > most:
            raise FileError(f"larger than {most // 1024} KiB")
        return data

    def names(self, path: str) -> list[str]:
        at = self.open(path, directory=True)
        try:
            with os.scandir(at) as entries:
                names = sorted(e.name + ("/" if e.is_dir(follow_symlinks=False) else "") for e in entries)
        finally:
            os.close(at)
        if len(names) > MAX_NAMES:
            raise FileError(f"more than {MAX_NAMES} names")
        return [n for n in names if n.isprintable()]
