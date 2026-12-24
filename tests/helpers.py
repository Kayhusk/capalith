import contextlib
import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator
from unittest.mock import patch

if TYPE_CHECKING:
    from capalith.store import Store

CATALOG_SETUP_MESSAGE = ("catalog_setup_failed: Check selected source paths, Git URL/ref, and writable XDG_DATA_HOME "
                         "or storage.data_dir outside the sources. Correct the cause and reconnect.")


def skipped_line(path: object, reason: str, *, count: str = "", listed: str = "catalog.skipped_skills") -> str:
    """The line of a search answer for a first skill or folder that was left out."""
    from capalith.settings import defaults
    from capalith.textsafe import quoted

    return (f"Skipped while indexing: {reason}{count}. Full list: config_show, {listed}. "
            f"Path (untrusted text): {quoted(path, defaults()['answer']['skipped_path_chars'])}")


def make_skill(root: Path, name: str = "demo", resource: bytes = b"v1") -> Path:
    bundle = root / name
    references = bundle / "references"
    references.mkdir(parents=True)
    (bundle / "SKILL.md").write_bytes(
        f"---\nname: {name}\ndescription: Test skill.\n---\n\n# Test\n".encode("utf-8"),
    )
    (references / "data.bin").write_bytes(resource)
    return bundle


def current_artifact(
    store: "Store", artifact_id: object, resource_path: str | None = None
) -> dict[str, Any]:
    identifier = str(artifact_id)
    artifact = next(
        item for item in store.list_artifacts() if item["artifact_id"] == identifier
    )
    return store.get_artifact(
        identifier,
        str(artifact["current_digest"]),
        resource_path,
    )


def open_descriptors() -> set[str]:
    """The descriptors this process holds, as names: /proc/self/fd on Linux, /dev/fd on macOS (which has no /proc)."""
    if os.name == "nt":
        import msvcrt
        import win32file
        descriptors = set()
        for descriptor in range(win32file._getmaxstdio()):
            try:
                msvcrt.get_osfhandle(descriptor)
            except OSError:
                continue
            descriptors.add(str(descriptor))
        return descriptors
    folder = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
    return set(os.listdir(folder))


def isolated_environment(values: dict[str, str]) -> dict[str, str]:
    """Keep fixture homes isolated using each platform's actual home variable."""
    if os.name != "nt":
        return values
    environment = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    environment.update(values)
    if "HOME" in values:
        environment["USERPROFILE"] = values["HOME"]
    return environment


def set_access(path: Path, mode: int) -> None:
    """Create real fixture permissions: POSIX modes or explicit Windows ACLs.

    Other-user mode bits select equivalent Everyone read/write/execute grants
    on Windows. This configures the fixture, never emulates chmod in product code.
    """
    if os.name != "nt":
        path.chmod(mode)
        return
    import ntsecuritycon
    import win32api
    import win32con
    import win32security
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        user = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()
    acl = win32security.ACL()
    flags = win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE if path.is_dir() else 0
    for sid in (user, win32security.CreateWellKnownSid(win32security.WinLocalSystemSid),
                win32security.CreateWellKnownSid(win32security.WinBuiltinAdministratorsSid)):
        acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, ntsecuritycon.FILE_ALL_ACCESS, sid)
    other = 0
    for bits, rights in ((0o044, ntsecuritycon.FILE_GENERIC_READ),
                         (0o022, ntsecuritycon.FILE_GENERIC_WRITE),
                         (0o011, ntsecuritycon.FILE_GENERIC_EXECUTE)):
        if mode & bits:
            other |= rights
    if other:
        acl.AddAccessAllowedAceEx(win32security.ACL_REVISION, flags, other,
                                 win32security.CreateWellKnownSid(win32security.WinWorldSid))
    win32security.SetNamedSecurityInfo(str(path), win32security.SE_FILE_OBJECT,
        win32security.DACL_SECURITY_INFORMATION | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
        None, None, acl, None)


def process_running(pid: int) -> bool:
    """Observe a child without sending a signal (os.kill(pid, 0) kills on Windows)."""
    if os.name == "nt":
        import win32api
        import win32con
        import win32event
        import pywintypes
        try:
            process = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
        except pywintypes.error as error:
            if error.winerror == 87:  # the process no longer exists
                return False
            raise
        try:
            return win32event.WaitForSingleObject(process, 0) == win32event.WAIT_TIMEOUT
        finally:
            process.Close()
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, encoding="utf-8", errors="strict", check=False).stdout.strip()
    return bool(state and not state.startswith("Z"))


class _DeadlineWhen:
    """Passes when something has happened, not at a point in time, so no test races a starting process.

    The exchange only asks how much time is left: again and again on POSIX, once on Windows, where the answer waits.
    """

    def __init__(self, happened: Callable[[], bool]) -> None:
        self.happened = happened
        self.limit = time.monotonic() + 60     # only ends a test whose event never comes

    def __sub__(self, now: float) -> float:
        passed = self.happened() or time.monotonic() > self.limit
        while os.name == "nt" and not passed:
            time.sleep(0.01)
            passed = self.happened() or time.monotonic() > self.limit
        return -1.0 if passed else 0.02


@contextlib.contextmanager
def exchange_deadline_when(happened: Callable[[], bool]) -> Iterator[list[float]]:
    """The real worker exchange, out of time once `happened`; yields the deadlines that the code itself set."""
    from capalith import ranking

    exchange, asked = ranking._exchange, []

    def run(command, payload, environment, deadline, limit, **options):
        asked.append(deadline)
        return exchange(command, payload, environment, _DeadlineWhen(happened), limit, **options)

    with patch.object(ranking, "_exchange", run):
        yield asked
