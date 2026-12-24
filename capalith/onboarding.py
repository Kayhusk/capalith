from __future__ import annotations

import hashlib
import json
import os
from capalith import filesystem as fs
import stat
from pathlib import Path
from typing import Sequence

import yaml

from capalith.identity import BundleEntryError, _entry_error
from capalith.intake import _skip_reason, scan_git_source, scan_local_source
from capalith.store import LinkInPath, Store, StoreError, StoreLinkRefused, open_or_create
from capalith.settings import load_settings, settings_operation
from capalith.textsafe import LeftOut

PROJECT_LINK_SKIPPED = "project_link_skipped"
FOLDER_SKIPPED = "folder_skipped"


def _reported(path: Path) -> str:
    """The path as a tool answer can carry it: bytes of a name that are not UTF-8 show as code points."""
    return str(path).encode("utf-8", "backslashreplace").decode("utf-8")


def _is_within(path: Path, folders: Sequence[Path]) -> bool:
    return any(path.is_relative_to(folder) for folder in folders)


def _require_usable(folder: Path) -> None:
    """Raise when the catalog cannot store the folder's real path, or, with the system's own error, when the folder
    cannot be listed, or can be listed but not entered."""
    try:
        os.path.realpath(folder).encode("utf-8")
    except UnicodeEncodeError as error:
        raise _entry_error(folder, "its real path is not valid UTF-8") from error
    with os.scandir(folder) as entries:
        for entry in entries:
            entry.stat(follow_symlinks=False)
            return


def _linked_roots(root: Path, allowed: Sequence[Path] | None, refused: list[Path], unreadable: list[LeftOut]) -> list[Path]:
    """A skill folder and the folders its category and skill links lead to, never links inside a bundle.

    With `allowed`, a link that leads outside those folders is noted in `refused` and not followed. A link to a folder
    that cannot be used is noted in `unreadable`, with the reason. Intake still owns no-follow observation and rejects
    bundle links; it names an unreadable folder that is not a link.
    """
    roots = [root]
    visited: set[Path] = set()
    for directory, dirs, filenames in os.walk(root, followlinks=True):
        path = Path(directory)
        resolved = path.resolve(strict=True)
        if resolved in visited:
            dirs.clear()
            continue
        visited.add(resolved)
        if path.is_symlink():
            roots.append(resolved)
        names = [] if "SKILL.md" in filenames or "SKILL.md" in dirs else sorted(
            name for name in dirs if not name.startswith(".")
        )
        outside = [name for name in names if allowed is not None and not _is_within((path / name).resolve(), allowed)]
        refused.extend(path / name for name in outside)
        dirs[:] = [name for name in names if name not in outside]
        for name in [name for name in dirs if os.path.islink(path / name)]:       # False, not an error, where it cannot look
            try:
                _require_usable(path / name)
            except (OSError, BundleEntryError) as error:
                unreadable.append(_skip_reason(path / name, error))
                dirs.remove(name)
    return roots


def with_linked_roots(roots: Sequence[Path], unreadable: list[LeftOut]) -> list[Path]:
    """Folders the user configured, each followed by the folders its category and skill links lead to."""
    selected: list[Path] = []
    for root in roots:
        selected.append(root)
        try:
            selected.extend(_linked_roots(root.expanduser().resolve(strict=True), None, [], unreadable)[1:])
        except (OSError, RuntimeError):
            continue               # preparation checks the folder itself and reports what is wrong with it
    return selected


def links_left_out(roots: Sequence[Path]) -> list[LeftOut]:
    """One line per category or skill link that leads outside the folders an agent chose: those are not followed."""
    refused: list[Path] = []
    allowed = [root.resolve() for root in roots]
    for root in allowed:
        try:
            _linked_roots(root, allowed, refused, [])     # links that stay inside are intake's to read and to name
        except (OSError, RuntimeError):
            continue
    return [LeftOut.of(link, "it links outside the folders in source_paths; add its target there to search it") for link in refused]


@settings_operation
def discover_sources(
    workspace: Path | None = None, host_homes: dict[str, Path] | None = None,
    extra_paths: Sequence[Path] | None = None, *, skipped: list[LeftOut] | None = None,
) -> dict[str, object]:
    """Probe host skill locations, not the disk or other Hermes profiles.

    `skipped`, when given, receives the links and folders left out, which `warnings` names too.
    """
    config = load_settings()["sources"]
    homes = {
        host: Path((host_homes or {}).get(host) or os.environ.get(values["home_env"]) or values["home_default"]).expanduser()
        for host, values in config["hosts"].items()
    }
    hermes = homes["hermes"]
    current = (workspace or Path(os.environ.get(config["workspace_env"]) or Path.cwd())).expanduser().resolve(strict=True)
    candidates: list[tuple[Path, str]] = []
    warnings: list[str] = []
    repository = next((p for p in (current, *current.parents) if (p / ".git").exists()), None)
    directory = current
    while True:
        candidates.extend((directory / path, "workspace:agents") for path in config["shared_project_dirs"])
        for host in ("claude", "codex"):
            candidates.extend((directory / path, f"workspace:{host}") for path in config["hosts"][host]["project_dirs"])
        if repository is None or directory == repository:
            break
        directory = directory.parent
    if repository is not None:
        candidates.extend((repository / path, "workspace:hermes") for path in config["hosts"]["hermes"]["project_dirs"])
    candidates.extend((Path(path).expanduser(), "user:agents") for path in config["shared_user_dirs"])
    for host, origin in (("codex", "user:codex-legacy"), ("claude", "user:claude"), ("hermes", "profile:hermes")):
        candidates.extend((homes[host] / path, origin) for path in config["hosts"][host]["user_dirs"])
    hermes_config = hermes / "config.yaml"
    try:
        # Read only skill-location settings, never credentials or other profiles.
        parent = Store(hermes_config)._open_parent()
        try:
            descriptor = fs.open(hermes_config.name, fs.O_RDONLY | fs.O_NOFOLLOW | fs.O_NONBLOCK,
                                 dir_fd=parent)
        finally:
            os.close(parent)
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("configuration must be a regular file")
            # ponytail: bounded config read; raise explicitly if larger configs are needed.
            data = stream.read(config["hermes_config_max_bytes"] + 1)
            if len(data) > config["hermes_config_max_bytes"]:
                raise ValueError("configuration too large")
        settings = yaml.safe_load(data) or {}
        skills = settings.get("skills", {})
        external = skills.get("external_dirs", [])
        external = [external] if isinstance(external, str) else external
        if not isinstance(external, list) or any(not isinstance(p, str) for p in external):
            raise ValueError("invalid external directories")
        create = skills.get("create_dir") or ""
        if not isinstance(create, str):
            raise ValueError("invalid creation directory")
        for value, origin in [(create, "profile:hermes-create"),
                              *((p, "profile:hermes-external") for p in external)]:
            if value.strip():
                path = Path(os.path.expandvars(value.strip())).expanduser()
                candidates.append((path if path.is_absolute() else hermes / path, origin))
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        warnings.append("hermes_config_unavailable")
    additions = (Path(path).expanduser() for path in config["extra"]) if extra_paths is None else extra_paths
    candidates.extend((path, "extra") for path in additions)
    # The user's own folders come first: a project's link may lead into them, or stay inside the project, and nowhere else.
    allowed = [repository or current]
    found: dict[int, list[Path]] = {}
    left_out: set[tuple[str, LeftOut]] = set()
    for position in sorted(range(len(candidates)), key=lambda index: candidates[index][1].startswith("workspace:")):
        supplied, origin = candidates[position]
        project = origin.startswith("workspace:")
        try:
            if not supplied.is_absolute():
                raise ValueError("host directories must be absolute")
            root = supplied.resolve(strict=True)
            if not root.is_dir():
                raise ValueError("skill source must be a directory")
            refused: list[Path] = []
            unreadable: list[LeftOut] = []
            if project and not _is_within(root, allowed):
                refused.append(supplied)
            else:
                try:
                    _require_usable(supplied)
                except (OSError, BundleEntryError) as error:
                    if origin == "extra":
                        raise                  # the user asked for this folder: setup stops
                    left_out.add((FOLDER_SKIPPED, _skip_reason(supplied, error)))
                    continue
                found[position] = _linked_roots(root, allowed if project else None, refused, unreadable)
            if not project:
                allowed.extend(found[position])
            left_out.update((PROJECT_LINK_SKIPPED, LeftOut.of(link, "it links outside the project and your own skill folders"))
                            for link in refused)
            left_out.update((FOLDER_SKIPPED, reason) for reason in unreadable)
        except FileNotFoundError:
            if origin == "extra":
                warnings.append("source_unavailable:extra")
            continue
        except (OSError, ValueError, RuntimeError, BundleEntryError):
            warnings.append(f"source_unavailable:{origin}")
    sources: dict[Path, dict[str, object]] = {}
    for position, (_, origin) in enumerate(candidates):
        for resolved in found.get(position, ()):
            entry = sources.setdefault(resolved, {"path": str(resolved), "origins": []})
            origins = entry["origins"]
            assert isinstance(origins, list)
            if origin not in origins:
                origins.append(origin)
    warnings.extend(f"{code}: {line}" for code, line in left_out)
    if skipped is not None:
        skipped.extend(line for _, line in sorted(left_out))
    return {"sources": list(sources.values()), "warnings": sorted(set(warnings)),
            "searched": list(dict.fromkeys(_reported(path) for path, _ in candidates)),
            "workspace": _reported(current), "host_homes": {host: _reported(path) for host, path in homes.items()},
            "scope": "host_directories_not_active_host_inventory"}


@settings_operation
def prepare_catalog(
    roots: Sequence[Path] = (), git_sources: Sequence[Sequence[str]] = (),
    *, skipped: list[LeftOut] | None = None,
) -> Path:
    """Prepare only explicitly selected sources before serving read-only calls.

    `skipped`, when given, receives one line per skill left out: its path and why.
    """
    configured = load_settings()["storage"]["data_dir"]
    if configured:
        catalogs = Path(configured).expanduser()
    else:
        data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        if not data_home.is_absolute():
            raise StoreError("XDG_DATA_HOME must be an absolute path")
        catalogs = data_home / "capalith" / "catalogs"
    validator = Store(catalogs / "catalog.sqlite3")
    selected: list[tuple[str, str, str | None]] = [
        ("local", str(validator.validate_local_source(root.expanduser())), None)
        for root in roots
    ]
    for locator, requested_ref in git_sources:
        validator.validate_git_source(locator, requested_ref)
        selected.append(("git", locator, requested_ref))
    selected = list(dict.fromkeys(selected))
    if not selected:
        raise StoreError("select at least one skill source")
    identity = hashlib.sha256(json.dumps(selected).encode()).hexdigest()
    database = catalogs / f"{identity}.sqlite3"
    store = Store(database)
    # Validate the final destination before creating any directories or files.
    for kind, locator, _ in selected:
        if kind == "local":
            store.validate_local_source(Path(locator))
    try:
        parent_descriptor = store._open_parent(create=True, trusted=True)
    except LinkInPath as error:   # the open itself refused a link; any other failure passes on unchanged
        raise StoreLinkRefused(error.link) from error
    try:
        # Two servers starting together both create this file; see open_or_create for why a plain O_CREAT is not enough on macOS.
        descriptor = open_or_create(
            database.with_suffix(".lock").name,
            fs.O_RDWR | fs.O_CLOEXEC | fs.O_NOFOLLOW, 0o600,
            dir_fd=parent_descriptor,
        )
    finally:
        os.close(parent_descriptor)
    try:
        # The same selected sources share a catalog across clients, not profiles.
        fs.flock(descriptor, fs.LOCK_EX)
        store.initialize()
        existing = store.list_sources()
        registered = {(s.kind, s.locator, s.requested_ref): s for s in existing}
        if (
            len(registered) != len(existing)
            or not registered.keys() <= set(selected)
            or any(s.status != "enabled" for s in existing)
        ):
            raise StoreError("managed sources changed; use --db for manual catalog control")
        # Existing precedence is newest registration first. First source wins.
        for kind, locator, requested_ref in reversed(selected):
            source = registered.get((kind, locator, requested_ref))
            if kind == "local":
                source = source or store.add_local_source(Path(locator))
                result = scan_local_source(store, source.id)
            else:
                assert requested_ref is not None
                source = source or store.add_git_source(locator, requested_ref)
                result, _revision = scan_git_source(store, source.id)
            if skipped is not None:
                skipped.extend(result.skipped)
    finally:
        os.close(descriptor)
    return database
