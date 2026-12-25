"""Run README installation/connection commands outside the checkout, with no credentials.

Only the candidate pass replaces the package name with the built wheel.
The release pass executes the README literally, so it installs from PyPI. Neither imports the checkout.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def instructions(text: str) -> dict:
    blocks = {}
    for name in ("install", "model", "connect", "check"):
        matches = re.findall(r"<!-- stranger-install:" + name + r" -->\s*```bash\n(.*?)```", text, re.S)
        if len(matches) != 1:
            raise ValueError(f"README needs exactly one marked {name} block")
        blocks[name] = [shlex.split(line.strip()) for line in matches[0].splitlines() if line.strip()]
        if not blocks[name]:
            raise ValueError(f"README {name} block is empty")
    query = re.findall(r"<!-- stranger-install:query -->\s*[^\n]*for the search `([^`]+)`", text)
    if len(query) != 1:
        raise ValueError("README needs exactly one marked search query")
    blocks["query"] = query[0]
    return blocks


def install_passes(commands: list[list[str]], expected: str, wheel: Path | None) -> list[tuple[str, list[list[str]]]]:
    """The README's install command as written, then with only its last word, the package name, replaced by the built wheel."""
    if commands != [shlex.split(expected)]:
        raise ValueError(f"README's marked install block must be exactly: {expected}")
    passes = [("release", commands)]
    if wheel:
        passes.append(("candidate", [[*commands[0][:-1], str(wheel)]]))
    return passes


def environment(root: Path) -> dict[str, str]:
    # Deliberately omit all auth, host configuration and Python path variables.
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG"}}
    home = root / "home"
    folders = {"HOME": home, "USERPROFILE": home, "CLAUDE_CONFIG_DIR": home / ".claude",
               "CODEX_HOME": home / ".codex", "APPDATA": root / "appdata",
               "LOCALAPPDATA": root / "localappdata", "XDG_CONFIG_HOME": root / "config",
               "XDG_CACHE_HOME": root / "cache", "XDG_DATA_HOME": root / "data",
               "UV_TOOL_DIR": root / "tools", "UV_TOOL_BIN_DIR": root / "bin",
               "UV_CACHE_DIR": root / "uv-cache", "UV_PYTHON_INSTALL_DIR": root / "python",
               "TEMP": root / "tmp", "TMP": root / "tmp", "TMPDIR": root / "tmp"}
    for key, path in folders.items():
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        env[key] = str(path)
    env.update(CI="1", NO_COLOR="1", PYTHONNOUSERSITE="1")
    return env


def run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: int) -> str:
    # Escape unsupported glyphs in this runner's log, without changing the
    # locale or output encoding of the installed commands under test.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    print("+ " + shlex.join(argv), flush=True)
    executable = shutil.which(argv[0], path=env["PATH"])
    if not executable:
        raise RuntimeError(f"Executable not found: {argv[0]}")
    done = subprocess.run([executable, *argv[1:]], cwd=cwd, env=env, timeout=timeout,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    print(done.stdout, end="", flush=True)
    done.check_returncode()
    return done.stdout


def python_in(folder: Path) -> Path:
    return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


async def probe(command: str, query: str, expected: Path, policy: dict) -> None:
    import capalith
    from mcp import Client, StdioServerParameters

    assert Path(capalith.__file__).resolve().is_relative_to(Path(os.environ["UV_TOOL_DIR"]).resolve()), "checkout import leaked into probe"
    async with asyncio.timeout(policy["protocol_timeout_seconds"]):
        async with Client(StdioServerParameters(command=command, env=dict(os.environ), cwd=Path.cwd())) as client:
            listed = await client.list_tools()
            assert "discover" in {tool.name for tool in listed.tools}, "discover tool missing"
            result = await client.call_tool("discover", {"query": query})
            assert not result.is_error, result.content
            value = result.structured_content
            assert value is not None, "structured result missing"
            first = value["candidates"][0]
            assert first["name"] == policy["expected_skill"], first
            assert Path(first["read"]).resolve() == expected.resolve(), first
            assert value["retrieval"]["method"] == policy["expected_retrieval"], value["retrieval"]
            report = await client.call_tool("config_show", {})
            assert not report.is_error and report.structured_content is not None, "catalog report failed"
            assert report.structured_content["catalog"]["present_artifacts"] == 3, "unexpected skills entered the clean catalog"
            print(json.dumps({"version": capalith.__version__, "protocol": client.protocol_version, "first": first["name"],
                              "read": first["read"], "retrieval": value["retrieval"]["method"], "catalog_skills": 3}))


def check(root: Path, wheel: Path | None) -> None:
    root.mkdir(parents=True, mode=0o700)  # Existing runs are never reused.
    policy = json.loads((ROOT / "tools/stranger-install.json").read_text())
    commands = instructions((ROOT / "README.md").read_text(encoding="utf-8"))
    passes = install_passes(commands["install"], policy["install"], wheel)
    bootstrap_env = environment(root / "bootstrap-home")
    workspace = root / "workspace"
    workspace.mkdir()
    timeout = policy["command_timeout_seconds"]
    started = time.monotonic()
    bootstrap = root / "bootstrap"
    run([sys.executable, "-m", "venv", str(bootstrap)], cwd=workspace, env=bootstrap_env, timeout=timeout)
    run([str(python_in(bootstrap)), "-m", "pip", "install", "uv==" + policy["uv"]],
        cwd=workspace, env=bootstrap_env, timeout=timeout)
    clients = root / "clients"
    clients.mkdir()
    # npm: "By default it writes pinned entries (`pkg@1.2.3`)".
    # https://docs.npmjs.com/cli/commands/npm-install-scripts/
    (clients / "package.json").write_text(json.dumps({
        "private": True,
        "_comment": "Claude Code postinstall places its native binary; only this pinned package is approved in the disposable fixture.",
        "allowScripts": {"@anthropic-ai/claude-code@" + policy["claude_code"]: True}
    }), encoding="utf-8")
    run(["npm", "install", "--prefix", str(clients), "--no-audit", "--no-fund",
         "@anthropic-ai/claude-code@" + policy["claude_code"], "@openai/codex@" + policy["codex"]],
        cwd=workspace, env=bootstrap_env, timeout=timeout)
    for label, install in passes:
        before = time.monotonic()
        location = root / label
        env = environment(location)
        env["PATH"] = os.pathsep.join([env["UV_TOOL_BIN_DIR"], str(bootstrap / ("Scripts" if os.name == "nt" else "bin")),
                                      str(clients / "node_modules/.bin"), env["PATH"]])
        skills = Path(env["CLAUDE_CONFIG_DIR"]) / "skills"
        shutil.copytree(ROOT / "tests/fixtures/stranger-skills", skills)
        if label == "candidate":
            print("Candidate pass: only the README's package name is replaced, by the built wheel.", flush=True)
        for command in install + commands["model"] + commands["connect"]:
            run(command, cwd=workspace, env=env, timeout=timeout)
        connected = False
        for command in commands["check"]:
            output = run(command, cwd=workspace, env=env, timeout=timeout)
            if command[0] == "claude":
                assert re.search(r"Status:\s*(?:[^\w\n]*\s*)?Connected\b", output), "Claude did not connect"
                connected = True
        assert connected, "README no longer checks the Claude connection"
        registered = tomllib.loads((Path(env["CODEX_HOME"]) / "config.toml").read_text(encoding="utf-8"))
        assert registered["mcp_servers"]["capalith"]["command"] == "capalith-mcp", "Codex registration differs"
        tool_python = python_in(Path(env["UV_TOOL_DIR"]) / "capalith")
        server = shutil.which("capalith-mcp", path=env["PATH"])
        assert server, "installed server is not on PATH"
        run([str(tool_python), "-I", str(Path(__file__).resolve()), "--probe", server,
             "--query", commands["query"], "--expected", str(skills / policy["expected_skill"] / "SKILL.md")],
            cwd=workspace, env=env, timeout=timeout)
        print(f"{label}: PASS in {time.monotonic() - before:.1f}s", flush=True)
    print(f"total: {time.monotonic() - started:.1f}s", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--wheel-dir", type=Path)
    parser.add_argument("--probe")
    parser.add_argument("--query")
    parser.add_argument("--expected", type=Path)
    args = parser.parse_args()
    if args.probe:
        asyncio.run(probe(args.probe, args.query, args.expected,
                          json.loads((ROOT / "tools/stranger-install.json").read_text())))
    elif args.root:
        wheel = None
        if args.wheel_dir:
            wheels = list(args.wheel_dir.resolve().glob("*.whl"))
            if len(wheels) != 1:
                parser.error("--wheel-dir must contain exactly one candidate wheel")
            wheel = wheels[0]
        check(args.root.resolve(), wheel)
    else:
        parser.error("--root is required")
