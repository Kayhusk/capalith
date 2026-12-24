"""The small filesystem surface that differs between POSIX and Windows.

POSIX calls remain the standard-library calls, including their existing test
seams. Windows uses held native handles, reparse-point refusal, ACL checks and
byte-range locks; it never interprets POSIX mode bits as Windows permissions.
"""
from __future__ import annotations

import os
import stat as _stat

WINDOWS = os.name == "nt"
LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8


def is_link(information: os.stat_result) -> bool:
    """Include Windows junctions and other reparse points in no-follow checks."""
    return _stat.S_ISLNK(information.st_mode) or (
        WINDOWS and bool(information.st_file_attributes & _stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )


def raise_open_file_limit() -> None:
    """Let this process hold a folder open per skill while it scans; called once by each command as it starts.

    A plain terminal allows 256 open files on macOS and 1,024 on Linux, though the system lets a process ask for more.
    macOS reports no upper limit but refuses a value above its own maximum, so a smaller one is tried next.
    """
    if WINDOWS:
        return
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft == resource.RLIM_INFINITY:
        return
    for wanted in (65536, 10240):
        target = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
        if target <= soft:
            return
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
            return
        except (OSError, ValueError):
            continue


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
