import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from capalith.store import Store

CATALOG_SETUP_MESSAGE = ("catalog_setup_failed: Check selected source paths, Git URL/ref, and writable XDG_DATA_HOME "
                         "or storage.data_dir outside the sources. Correct the cause and reconnect.")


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
