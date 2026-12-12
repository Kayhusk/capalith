"""The small filesystem surface that differs between POSIX and Windows.

POSIX calls remain the standard-library calls, including their existing test
seams. Windows uses held native handles, reparse-point refusal, ACL checks and
byte-range locks; it never interprets POSIX mode bits as Windows permissions.
"""
from __future__ import annotations

import os

WINDOWS = os.name == "nt"
LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8

if WINDOWS:
    from capalith._windows import (
        O_DIRECTORY, O_CLOEXEC, O_NOFOLLOW, O_NONBLOCK,
        open, mkdir, stat, listdir, replace, fchmod, flock,
        descriptor_path, trust_issue, owned_by_caller,
    )
else:
    def flock(descriptor: int, operation: int) -> None:
        import fcntl
        fcntl.flock(descriptor, operation)


def __getattr__(name: str):
    return getattr(os, name)
