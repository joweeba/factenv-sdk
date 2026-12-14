"""Turning a build directory into the .tar.gz the service grades."""
from __future__ import annotations

import io
import os
import tarfile
from pathlib import Path
from typing import Iterable, Union

PathLike = Union[str, os.PathLike]

# Never useful to the grader, often huge, sometimes sensitive.
DEFAULT_EXCLUDES = ("node_modules", ".DS_Store", "__pycache__", ".venv", ".env")


def pack_dir(directory: PathLike, *, include_git: bool = False, excludes: Iterable[str] = DEFAULT_EXCLUDES) -> bytes:
    """Archive `directory` (an app workspace, or a folder holding app/ + trace/ + rollout.json) as gzip'd tar bytes.

    Paths are stored relative to `directory`. Symlinks, devices and macOS AppleDouble (._*) files are skipped, because
    the service rejects archives that contain links or devices. `.git` is skipped unless include_git=True.
    """
    root = Path(directory)
    if not root.is_dir():
        raise NotADirectoryError(str(root))
    skip = set(excludes) | (set() if include_git else {".git"})
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tar:
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in skip and not os.path.islink(os.path.join(dirpath, d)))
            for fn in sorted(filenames):
                if fn in skip or fn.startswith("._"):
                    continue
                p = Path(dirpath) / fn
                if p.is_symlink() or not p.is_file():
                    continue
                info = tar.gettarinfo(str(p), arcname=str(p.relative_to(root)))
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with open(p, "rb") as fh:
                    tar.addfile(info, fh)
    return buf.getvalue()


def read_submission(submission) -> tuple[bytes, str]:
    """Accept bytes, a path to a .tar.gz/.tgz/.tar, or a directory. Returns (archive bytes, filename)."""
    if isinstance(submission, (bytes, bytearray, memoryview)):
        return bytes(submission), "submission.tar.gz"
    p = Path(submission)
    if p.is_dir():
        return pack_dir(p), f"{p.name or 'submission'}.tar.gz"
    if p.is_file():
        return p.read_bytes(), p.name
    raise FileNotFoundError(str(p))
