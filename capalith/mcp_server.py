from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
import sqlite3
import sys
import time
from importlib.resources import files
from pathlib import Path
from typing import Any, Callable, Sequence

import anyio
import mcp_types as types
from anyio.to_thread import run_sync
from jsonschema import Draft202012Validator
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError
from mcp.shared.message import SessionMessage
from pydantic import ValidationError

from capalith import __version__
from capalith.catalog import CatalogError
from capalith import answer, usage
from capalith.cli import _configuration_report
from capalith.filesystem import raise_open_file_limit
from capalith.onboarding import FOLDER_SKIPPED, PROJECT_LINK_SKIPPED, discover_sources, links_left_out, prepare_catalog, with_linked_roots
from capalith.store import Store, StoreError, StoreDirectoryUntrusted, StoreLinkRefused, StoreSchemaNewer
from capalith.settings import SettingsError, defaults, load_settings, settings_snapshot
from capalith.textsafe import visible

_DIGEST_PATTERN = "^sha256:[0-9a-f]{64}$"
_SETUP_FAILED = ("catalog_setup_failed: Check selected source paths, Git URL/ref, and writable XDG_DATA_HOME "
                 "or storage.data_dir outside the sources. Correct the cause and reconnect.")
_SETUP_CANCELLED = ("catalog_setup_cancelled: Preparation was interrupted. This connection will not retry; "
                    "reconnect to prepare the catalog again.")
_RELATIONSHIP_TYPES = [
    "requires",
    "complements",
    "alternatives",
    "conflicts",
    "supersedes",
]
_READ_ONLY = types.ToolAnnotations(read_only_hint=True, open_world_hint=False)
_DISCOVER_ANNOTATIONS = types.ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True)
_OUTPUT_SCHEMA = {"type": "object"}
_WHEN_TO_CALL = (
    "Find skills for a task in your own words. Search when the kind of task is new to you, before building "
    "something new, when stuck, or after a second failed fix. Your loadout is only part of the library. "
    "It returns up to 3 skills by default, each "
    "with a one-line reason and the file to read; a result marked possible or weak is a candidate to check, "
    "not a promise. It costs one call and a short answer. Don't call it to install a skill, or when your instructions already name the skill."
)
_INPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    "discover": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "minLength": 1,
                "pattern": "\\S",
                "description": "Natural-language task to search for. With AI ranking enabled (the user's own TypeSafe key or a host-managed transport) the query and the skills' descriptions and excerpts are sent to that provider and a ranking-view cache is kept locally; otherwise search stays local. Never pass an API key as an argument.",
            },
            "source_ids": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
                "uniqueItems": True,
                "description": "Sources to search, in priority order. Leave it out to search them all.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": defaults()["search"]["max_limit"],
                "default": defaults()["search"]["default_limit"],
                "description": "Maximum results per page.",
            },
            "offset": {
                "type": "integer",
                "minimum": 0,
                "default": 0,
                "description": "Number of results to skip.",
            },
            "detail": {
                "type": "string",
                "enum": ["short", "full"],
                "description": "short: a few lines per skill with where to read it. full: the complete record with ids and digests.",
            },
            "view_id": {
                "anyOf": [
                    {"type": "string", "pattern": "^d1:[0-9a-f]{64}$"},
                    {"type": "null"},
                ],
                "default": None,
                "description": "View ID returned by an earlier page of the same search.",
            },
        },
        "required": ["query"],
        "additionalProperties": False,
    },
    "inspect": {
        "type": "object",
        "properties": {
            "artifact_id": {
                "type": "string",
                "minLength": 1,
                "description": "Artifact ID returned by Capalith.",
            },
            "content_digest": {
                "type": "string",
                "pattern": _DIGEST_PATTERN,
                "description": "Content digest paired with the artifact ID.",
            },
            "resource_path": {
                "anyOf": [{"type": "string", "minLength": 1}, {"type": "null"}],
                "description": "Read only this stored resource with identity and catalog status; omit for full audit metadata and resource list.",
            },
        },
        "required": ["artifact_id", "content_digest"],
        "additionalProperties": False,
    },
    "traverse": {
        "type": "object",
        "properties": {
            "artifact_id": {
                "type": "string",
                "minLength": 1,
                "description": "Starting artifact ID returned by Capalith.",
            },
            "content_digest": {
                "type": "string",
                "pattern": _DIGEST_PATTERN,
                "description": "Content digest paired with the starting artifact ID.",
            },
            "source_ids": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
                "uniqueItems": True,
                "description": "Enabled sources to include, in priority order.",
            },
            "relationship_types": {
                "type": "array",
                "items": {"enum": _RELATIONSHIP_TYPES},
                "minItems": 1,
                "uniqueItems": True,
                "description": "Relationship types to follow.",
            },
            "direction": {
                "enum": ["outbound", "inbound", "both"],
                "default": "outbound",
                "description": "Direction to follow relationships.",
            },
            "depth": {
                "type": "integer",
                "minimum": 1,
                "maximum": 3,
                "default": 1,
                "description": "Maximum relationship depth.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "default": 10,
                "description": "Maximum results per page.",
            },
            "offset": {
                "type": "integer",
                "minimum": 0,
                "default": 0,
                "description": "Number of results to skip.",
            },
            "view_id": {
                "anyOf": [
                    {"type": "string", "pattern": "^t1:[0-9a-f]{64}$"},
                    {"type": "null"},
                ],
                "default": None,
                "description": "View ID returned by an earlier page of the same traversal.",
            },
        },
        "required": ["artifact_id", "content_digest"],
        "additionalProperties": False,
    },
    "config_show": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
}
_TOOLS = [
    types.Tool(
        name=name,
        description=description,
        input_schema=_INPUT_SCHEMAS[name],
        output_schema=_OUTPUT_SCHEMA,
        annotations=_DISCOVER_ANNOTATIONS if name == "discover" else _READ_ONLY,
    )
    for name, description in (
        ("discover", _WHEN_TO_CALL),
        ("inspect", "Return stored metadata, a resource list, or one resource for an artifact version."),
        ("traverse", "Return declared relationships for an artifact version."),
        ("config_show", "Return configured sources, source states, and Capalith features."),
    )
]
_INDEX_TOOL = types.Tool(
    name="index_skills",
    description=(
        "Find and index installed Codex, Claude Code and current Hermes profile skill directories. "
        "Refresh the current selection or select different sources; discover also handles first-use setup. "
        "Supply host_homes from known host context if the client's environment omitted a custom home. "
        "No-argument calls refresh the selection; source_paths selects only explicit custom roots. "
        "Creates Capalith's catalog, never edits sources or activates skills. config_show previews roots."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "source_paths": {
                "type": "array", "minItems": 1,
                "items": {"type": "string", "minLength": 1},
                "description": "Absolute skill directories selected by the user or task.",
            },
            "extra_source_paths": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "description": "User-added absolute skill directories alongside host defaults, after them in priority. "
                               "Replaces previous additions; [] clears them. Omit to retain. "
                               "Cannot be combined with source_paths, which selects only explicit roots.",
            },
            "workspace": {"type": "string", "minLength": 1,
                          "description": "Absolute task workspace, when it differs from the server's own; falls back to CLAUDE_PROJECT_DIR, then server cwd. The first search prepares the catalog from it and the host skill folders; index_skills refreshes it."},
            "host_homes": {
                "type": "object",
                "properties": {host: {"type": "string", "minLength": 1}
                               for host in ("hermes", "claude", "codex")},
                "additionalProperties": False,
                "description": "Known absolute host config homes (task/profile context when it differs from the server), not installation or skill paths. "
                               "Overrides filtered environment values; omitted keys use the server environment.",
            },
        },
        "additionalProperties": False,
    },
    output_schema=_OUTPUT_SCHEMA,
    annotations=types.ToolAnnotations(
        read_only_hint=False, destructive_hint=False, open_world_hint=False,
    ),
)
_AUTO_DISCOVER_TOOL = types.Tool(
    name="discover",
    description=_WHEN_TO_CALL,
    input_schema={
        **_INPUT_SCHEMAS["discover"],
        "properties": {**_INPUT_SCHEMAS["discover"]["properties"], **_INDEX_TOOL.input_schema["properties"]},
    },
    output_schema=_OUTPUT_SCHEMA,
    annotations=_DISCOVER_ANNOTATIONS,
)
_CATALOG_CODES = {
    "artifact_not_found",
    "invalid_request",
    "resource_not_found",
    "source_unavailable",
    "stale_artifact",
    "stale_view",
}


def _success(value: dict[str, object]) -> types.CallToolResult:
    # A short discover answer carries its plain-text form for the host (see capalith.answer).
    text = value.pop("_text", None) or json.dumps(value, sort_keys=True, separators=(",", ":"))
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=value,
    )


def _no_sources_text(searched: Sequence[str] | None, shown: int = 8) -> str:
    """Where the first search looked (from the configured hosts, not a fixed list) and what to do."""
    if not searched:
        return "no_skill_sources: No skill folders were given. Pass at least one absolute folder, or leave source_paths out."
    places = ", ".join(visible(path) for path in searched[:shown]) + (f" and {len(searched) - shown} more" if len(searched) > shown else "")
    return ("no_skill_sources: No skill folders found. Capalith looked in " + places + ". "
            "Put a skill (a folder with a SKILL.md) in one of them, or start the server with `--extra-source /absolute/path`.")


def _with_skipped(value: dict[str, object], skipped: Sequence[str]) -> dict[str, object]:
    """A search answer that also says which skill could not be indexed, and why; config_show lists them all."""
    if skipped:
        note = f"Skipped while indexing: {skipped[0]}"
        if len(skipped) > 1:
            note += f" ({len(skipped) - 1} more in config_show under catalog.skipped_skills)"
        value["skipped"] = note
        if "_text" in value:
            value["_text"] = f"{value['_text']}\n{note}"
    return value


def _failure(code: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=code)],
        is_error=True,
    )


def _store_call(database: Path, name: str, arguments: dict[str, Any]) -> dict[str, object]:
    if name == "config_show":
        return _configuration_report(database)

    store = Store(database, read_only=True)
    values = dict(arguments)
    if "source_ids" in values:
        values["source_ids"] = tuple(values["source_ids"])
    if "relationship_types" in values:
        values["relationship_types"] = tuple(values["relationship_types"])
    if name == "discover":
        detail = values.pop("detail", None)
        settings = load_settings()
        if (detail or settings["answer"]["detail"]) == "short" and "limit" not in values:
            # The short answer is a short page; an explicit limit and the full record keep today's default.
            values["limit"] = min(settings["answer"]["default_limit"], settings["search"]["default_limit"])
        started = time.perf_counter()
        result = store.discover(**values)
        shaped = answer.shape(store, result, detail, values.get("source_ids"))
        usage.record_search("discover", started, result)
        return shaped
    if name == "inspect":
        return store.get_artifact(**values)
    return store.traverse(**values)


def create_server(
    database: Path | None = None, *, managed: bool = False, extra_paths: Sequence[Path] = (),
    prepare: Callable[[], Path] | None = None, skipped: list[str] | None = None,
) -> Server[Any]:
    """`skipped` is the list a deferred `prepare` fills with the skills it left out."""
    if extra_paths and (database is not None or managed):
        raise ValueError("extra sources require automatic source discovery")
    if any(not path.is_absolute() for path in extra_paths):
        raise ValueError("extra sources must be absolute")
    if prepare is not None and (not managed or database is not None):
        raise ValueError("deferred preparation requires an unprepared managed catalog")
    agent_managed = database is None and not managed
    skipped = [] if skipped is None else skipped
    setup_error: str | None = None
    preparing = False
    catalog_lock = anyio.Lock()
    selected_paths: list[Path] | None = None
    selected_workspace: Path | None = None
    selected_homes: dict[str, Path] = {}
    selected_extras = list(extra_paths) if extra_paths else None
    selected_source_config: str | None = None
    setup_attempted = False
    tools = deepcopy([_AUTO_DISCOVER_TOOL, *_TOOLS[1:], _INDEX_TOOL] if agent_managed else _TOOLS)
    try:
        config = load_settings()
    except SettingsError:
        config = defaults()
    for tool in tools:
        if tool.name in ("discover", "traverse"):
            limits = config["search" if tool.name == "discover" else "traversal"]
            tool.input_schema["properties"]["limit"].update(default=limits["default_limit"], maximum=limits["max_limit"])
            if tool.name == "discover" and config["answer"]["detail"] == "short":
                tool.input_schema["properties"]["limit"]["default"] = min(config["answer"]["default_limit"], limits["default_limit"])
            if tool.name == "traverse":
                tool.input_schema["properties"]["depth"]["maximum"] = limits["max_depth"]
    validators = {tool.name: Draft202012Validator(tool.input_schema) for tool in tools}
    bundle = files("capalith").joinpath("skills/capalith")
    guides = {
        f"capalith://guide/{path}": bundle.joinpath(path).read_text(encoding="utf-8")
        for path in ("SKILL.md", "references/operations.md")
    }

    async def list_resources(
        _context: object, _params: types.PaginatedRequestParams | None
    ) -> types.ListResourcesResult:
        return types.ListResourcesResult(resources=[
            types.Resource(uri=uri, name=uri.removeprefix("capalith://guide/"), mime_type="text/markdown")
            for uri in guides
        ])

    async def read_resource(
        _context: object, params: types.ReadResourceRequestParams
    ) -> types.ReadResourceResult:
        if params.uri not in guides:
            raise MCPError(types.INVALID_PARAMS, "Unknown guide resource")
        return types.ReadResourceResult(contents=[
            types.TextResourceContents(uri=params.uri, mime_type="text/markdown", text=guides[params.uri])
        ])

    async def list_tools(
        _context: object, _params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    def catalog_report(value: dict[str, Any], current: Path | None, state: str) -> dict[str, Any]:
        value["catalog"] = {"database_path": str(current) if current else None,
                            "mode": "agent_managed" if agent_managed else "managed", "state": state}
        if current is not None and skipped:
            value["catalog"]["skipped_skills"] = list(skipped)
        refresh = "context_change_only" if agent_managed else "first_catalog_call_per_connection"
        value["automatic_behavior"] = ({"source_discovery": "documented_host_locations",
                                        "source_scan": "first_discover_or_context_change_or_index_skills",
                                        "automatic_refresh": refresh} if agent_managed else
                                       {"automatic_refresh": refresh, "discovery": "operator_invoked", "source_scan": refresh})
        value["capabilities"]["automatic_refresh"] = refresh
        if agent_managed:
            value["capabilities"]["agent_indexing"] = "available"
        return value

    async def perform_call(
        _context: object, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        nonlocal database, selected_paths, selected_workspace, selected_homes, selected_extras, selected_source_config, setup_attempted, setup_error, preparing
        name = params.name
        if name not in validators:
            raise MCPError(types.METHOD_NOT_FOUND, "Unknown tool")
        try:
            config = load_settings()
            arguments = dict(params.arguments or {})
            errors = list(validators[name].iter_errors(arguments))
            if errors:
                return _failure("invalid_request")
            if name == "config_show" and database is None and (preparing or catalog_lock.locked()):
                # Never open a partially prepared catalog or wait for its index lock.
                value = catalog_report(_configuration_report(None), None, "preparing" if preparing else "not_indexed")
                if agent_managed:
                    value["catalog"]["present_artifacts"] = 0
                    value["source_discovery"] = {"sources": [], "warnings": ["preparation_in_progress" if preparing else "catalog_busy"]}
                return _success(value)
            async with catalog_lock:
                if managed and database is None and name != "config_show":
                    # The MCP handshake and tool discovery never wait for a scan or its cross-process lock.
                    # A failed refresh must not expose a previous catalog or silently retry the work.
                    if setup_error is None:
                        preparing = True
                        try:
                            if prepare is None:
                                raise ValueError("missing catalog preparation")
                            database = await run_sync(prepare)
                        except anyio.get_cancelled_exc_class():
                            # Normal SDK cancellation is shielded by run_sync until completion.
                            # A hard task cancellation must not launch a second thread on the next request.
                            setup_error = _SETUP_CANCELLED
                            raise
                        except (StoreSchemaNewer, StoreLinkRefused, StoreDirectoryUntrusted, SettingsError) as error:
                            setup_error = str(error)
                        except Exception:
                            setup_error = _SETUP_FAILED
                        finally:
                            preparing = False
                    if setup_error is not None:
                        return _failure(setup_error)
                if agent_managed:
                    source_config = json.dumps({
                        "sources": config["sources"], "data_dir": config["storage"]["data_dir"],
                        "allow_call_sources": config["security"]["allow_call_sources"],
                    }, sort_keys=True)
                    if source_config != selected_source_config:
                        selected_workspace, selected_paths, selected_homes = None, None, {}
                        selected_extras = list(extra_paths) if extra_paths else None
                        database, setup_attempted = None, False
                        selected_source_config = source_config
                    if not config["security"]["allow_call_sources"]:
                        arguments = {key: value for key, value in arguments.items()
                                     if key not in _INDEX_TOOL.input_schema["properties"]}
                if agent_managed and name in ("index_skills", "discover"):
                    # Keep cross-field validation here: some hosts rewrite JSON Schema `not` clauses.
                    if "source_paths" in arguments and "extra_source_paths" in arguments:
                        return _failure("invalid_request")
                    workspace = Path(arguments["workspace"]) if "workspace" in arguments else selected_workspace
                    homes = ({host: Path(p) for host, p in arguments["host_homes"].items()}
                             if "host_homes" in arguments else selected_homes)
                    extras = ([Path(p) for p in arguments["extra_source_paths"]]
                              if "extra_source_paths" in arguments else selected_extras)
                    roots = None if any(key in arguments for key in ("workspace", "host_homes", "extra_source_paths")) else selected_paths
                    if "source_paths" in arguments:
                        roots = [Path(p) for p in arguments["source_paths"]]
                    if (workspace is not None and not workspace.is_absolute()) or (
                        roots is not None and any(not root.is_absolute() for root in roots)
                    ) or any(not path.is_absolute() for path in [*homes.values(), *(extras or [])]):
                        return _failure("invalid_request")
                    changed = (workspace, roots, homes, extras) != (selected_workspace, selected_paths, selected_homes, selected_extras)
                    if name == "index_skills" or changed or not setup_attempted:
                        selected_workspace, selected_paths, selected_homes = workspace, roots, homes
                        selected_extras = extras
                        database = None
                        setup_attempted = True
                        skipped.clear()
                        searched = None
                        preparing = True
                        try:
                            if roots is None:
                                discovery = await run_sync(lambda: discover_sources(selected_workspace, selected_homes, selected_extras))
                                warnings = discovery["warnings"]
                                assert isinstance(warnings, list)
                                if "source_unavailable:extra" in warnings:
                                    return _failure(_SETUP_FAILED)
                                skipped.extend(warning.partition(": ")[2] for warning in warnings
                                               if warning.startswith((PROJECT_LINK_SKIPPED, FOLDER_SKIPPED)))
                                searched = discovery["searched"]
                                discovered = discovery["sources"]
                                assert isinstance(discovered, list)
                                roots = [Path(s["path"]) for s in discovered]
                            else:
                                chosen = roots
                                skipped.extend(await run_sync(lambda: links_left_out(chosen)))
                            if not roots:
                                return _failure(_no_sources_text(searched) + (f" Left out: {skipped[0]}" if skipped else ""))
                            database = await run_sync(lambda: prepare_catalog(roots, skipped=skipped))
                        except (StoreSchemaNewer, StoreLinkRefused, StoreDirectoryUntrusted) as error:
                            return _failure(str(error))        # fixed texts: two numbers, or the owner's own link, escaped
                        except Exception:
                            return _failure(_SETUP_FAILED)
                        finally:
                            preparing = False
                    if name == "index_skills":
                        name = "config_show"
                    else:
                        arguments = {key: value for key, value in arguments.items()
                                     if key not in _INDEX_TOOL.input_schema["properties"]}
                if agent_managed and name == "config_show":
                    value = await run_sync(lambda: _configuration_report(database))
                    artifacts = await run_sync(Store(database, read_only=True).list_artifacts) if database else []
                    value = catalog_report(value, database, "ready" if database else "not_indexed")
                    value["catalog"]["present_artifacts"] = sum(bool(a["present"]) for a in artifacts)
                    value["source_discovery"] = (
                        {"sources": [{"path": str(p), "origins": ["explicit"]} for p in selected_paths],
                         "warnings": []} if selected_paths is not None else
                        await run_sync(lambda: discover_sources(selected_workspace, selected_homes, selected_extras))
                    )
                    return _success(value)
                active_database = database
                if active_database is None and not (managed and name == "config_show"):
                    return _failure("index_required")
                value = await run_sync(lambda: _configuration_report(None) if active_database is None
                                       else _store_call(active_database, name, arguments))
                if name == "discover":
                    value = _with_skipped(value, skipped)
            if name == "config_show" and managed:
                value = catalog_report(value, database, "ready" if database else "setup_failed" if setup_error else "not_indexed")
            return _success(value)
        except SettingsError as error:
            return _failure(str(error))
        except (StoreSchemaNewer, StoreLinkRefused, StoreDirectoryUntrusted) as error:
            return _failure(str(error))
        except StoreError as error:
            code = str(error).partition(":")[0]
            return _failure(code if code in _CATALOG_CODES else "internal_error")
        except CatalogError:
            return _failure("invalid_request")
        except (OSError, sqlite3.Error):
            return _failure(
                "database_unavailable"
                if name in ("discover", "inspect", "traverse")
                else "internal_error"
            )
        except Exception:
            return _failure("internal_error")

    async def call_tool(
        _context: object, params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        try:
            with settings_snapshot():
                started = time.perf_counter()
                outcome = await perform_call(_context, params)
                if params.name == "discover" and outcome.is_error:
                    text = outcome.content[0].text if outcome.content and hasattr(outcome.content[0], "text") else ""
                    usage.record_search("discover", started, error=text.partition(":")[0])
                return outcome
        except SettingsError as error:
            return _failure(str(error))

    server = Server(
        "capalith",
        version=__version__,
        instructions=guides["capalith://guide/SKILL.md"].split("---", 2)[-1].strip().replace(
            "(references/operations.md)", "(capalith://guide/references/operations.md)"
        ),
        on_list_resources=list_resources,
        on_read_resource=read_resource,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )
    server.middleware.clear()
    return server


async def _serve(
    database: Path | None, managed: bool = False, extra_paths: Sequence[Path] = (),
    prepare: Callable[[], Path] | None = None, skipped: list[str] | None = None,
) -> None:
    server = create_server(database, managed=managed, extra_paths=extra_paths, prepare=prepare, skipped=skipped)
    async with stdio_server() as (read_stream, write_stream):
        incoming_send, incoming_receive = anyio.create_memory_object_stream[Any](0)

        async def forward() -> None:
            async with read_stream, incoming_send:
                async for message in read_stream:
                    if isinstance(message, Exception):
                        code = types.INVALID_REQUEST
                        text = "Invalid Request"
                        if isinstance(message, ValidationError) and any(
                            error["type"] == "json_invalid"
                            for error in message.errors()
                        ):
                            code = types.PARSE_ERROR
                            text = "Parse error"
                        await write_stream.send(
                            SessionMessage(
                                types.JSONRPCError(
                                    jsonrpc="2.0",
                                    id=None,
                                    error=types.ErrorData(code=code, message=text),
                                )
                            )
                        )
                    else:
                        await incoming_send.send(message)

        async with incoming_receive, anyio.create_task_group() as tasks:
            tasks.start_soon(forward)
            await server.run(
                incoming_receive,
                write_stream,
                server.create_initialization_options(),
                raise_exceptions=False,
            )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="capalith-mcp",
        description="Skill search with first-use catalog setup over stdio; --db keeps the catalog read-only, while discover may write its ranking cache.",
    )
    parser.add_argument("--version", action="version", version=f"capalith-mcp {__version__}")
    parser.add_argument("--db", type=Path, metavar="PATH", help="existing database; no setup or refresh")
    parser.add_argument("--config", metavar="PATH", help="absolute user settings file")
    parser.add_argument(
        "--source", type=Path, action="append", metavar="ROOT",
        help="skill directory to index on first catalog call; repeat in priority order",
    )
    parser.add_argument(
        "--git", nargs=2, action="append", metavar=("URL", "REF"),
        help="Git branch or tag to index on first catalog call; repeat in priority order after local sources",
    )
    parser.add_argument(
        "--extra-source", type=Path, action="append", default=[], metavar="ROOT",
        help="add an absolute skill directory alongside host defaults; repeat in priority order",
    )
    arguments = parser.parse_args(argv)
    if arguments.config:
        os.environ["CAPALITH_CONFIG"] = arguments.config
    managed = bool(arguments.source or arguments.git)
    if arguments.db and managed:
        parser.error("--db cannot be combined with --source/--git")
    if arguments.extra_source and (arguments.db or managed):
        parser.error("--extra-source cannot be combined with --db/--source/--git")
    if any(not path.is_absolute() for path in arguments.extra_source):
        parser.error("--extra-source requires an absolute path")
    try:
        raise_open_file_limit()
        database = Path(os.path.abspath(arguments.db)) if arguments.db else None
        skipped: list[str] = []
        prepare = (lambda: prepare_catalog(with_linked_roots(arguments.source or (), skipped), arguments.git or (), skipped=skipped)) if managed else None
        anyio.run(_serve, database, managed, arguments.extra_source, prepare, skipped)
    except Exception:
        print("internal_error", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
