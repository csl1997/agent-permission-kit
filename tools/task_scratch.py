"""One private, flat scratch directory. Only this context's own disposable copies qualify."""

import hashlib
import os
from pathlib import Path
import stat
import tempfile

import _common as C


class ScratchChanged(OSError):
    """Cleanup could not safely finish. The caller must not retry recursively."""


def identity(info):
    return info.st_dev, info.st_ino, info.st_mode


def stamp(info):
    return (*identity(info), info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class TaskScratch:
    """Use within an already authorized root without concurrent writers. No adoption or recovery."""

    def __init__(self, root):
        self.root = Path(C.clean_path(os.fspath(root)))
        self._files = {}
        self._active = False
        self.retained = False
        self.path = None

    def __enter__(self):
        if self.path is not None:
            raise RuntimeError("Use a fresh directory for each task.")
        if C.check_chain(str(self.root)) is not None:
            raise FileNotFoundError
        self.path = Path(tempfile.mkdtemp(dir=self.root, prefix="apk-task-"))
        self._directory = identity(self.path.lstat())
        self._active = True
        return self

    def keep(self):
        """A single request to keep any material vetoes cleanup of the entire batch."""
        self.retained = True

    def _check_directory(self):
        if (C.check_chain(str(self.path)) is not None or
                identity(self.path.lstat()) != self._directory):
            raise ScratchChanged

    def write_disposable(self, data, *, suffix=".rules"):
        """Create a new copy with a generated name. Never accept an existing path."""
        if not self._active or self.retained:
            raise RuntimeError("Scratch directory is closed or retained.")
        if not isinstance(data, bytes) or len(data) > C.MAX_RULES:
            raise ValueError("Expected bounded bytes.")
        if type(suffix) is not str or suffix not in (".rules", ".txt", ".json", ".csv"):
            raise ValueError("Unsupported scratch format.")
        self._check_directory()
        path = self.path / f"{len(self._files)}{suffix}"
        with path.open("xb") as handle:
            handle.write(data)
            handle.flush()
            original = os.fstat(handle.fileno())
        info = path.lstat()
        if identity(original) != identity(info) or info.st_nlink != 1 or not stat.S_ISREG(info.st_mode):
            raise ScratchChanged
        self._files[path] = stamp(info), hashlib.sha256(data).digest()
        return path

    def _cleanup(self):
        self._check_directory()
        if set(self.path.iterdir()) != self._files.keys():
            raise ScratchChanged
        # Check the entire batch before removing even the first copy.
        for path, (expected, digest) in self._files.items():
            if stamp(path.lstat()) != expected:
                raise ScratchChanged
            data, info = C.inspect(path)
            if data is None or stamp(info) != expected or hashlib.sha256(data).digest() != digest:
                raise ScratchChanged
        for path, (expected, _) in self._files.items():
            self._check_directory()
            if stamp(path.lstat()) != expected:
                raise ScratchChanged
            path.unlink()
        self._check_directory()
        self.path.rmdir()

    def __exit__(self, exc_type, exc, traceback):
        self._active = False
        if not self.retained:
            try:
                self._cleanup()
            except (OSError, C.Failure) as error:
                self.retained = True
                raise ScratchChanged("Check retained scratch material manually.") from error
