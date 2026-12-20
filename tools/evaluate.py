"""Offline evaluation through the public MCP and CLI surfaces.

Cases and output may contain private data: keep them outside this repository.
Run with the repository's dependency environment; --repo selects an exact archive.
Use --raw for prompt-only input, explicit free/AI modes and hook output, with no
expected labels or quality scoring. Paid mode requires the owner's configured
environment or a transport pointer; credentials are never command arguments.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import resource
import subprocess
import sys
import time


def raw_cases(document: dict) -> list[dict[str, str]]:
    """Accept prompts only. Scoring and every expected answer belong elsewhere."""
    cases = document.get("cases") if isinstance(document, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("raw cases must be a nonempty cases array")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"id", "query"}:
            raise ValueError("raw cases accept only id and query; keep labels in a separate file")
        if not all(isinstance(case[key], str) and case[key].strip() for key in ("id", "query")):
            raise ValueError("raw case id and query must be nonempty strings")
        if case["id"] in seen:
            raise ValueError("raw case ids must be unique")
        seen.add(case["id"])
    return cases


def raw_environment(repo: Path, mode: str, config: Path | None, ai_config: Path | None) -> dict[str, str]:
    environment = dict(os.environ)
    paths = [str(repo)] + [value for value in environment.get("PYTHONPATH", "").split(os.pathsep)
                           if value and Path(value).is_absolute()]
    environment.update(PYTHONPATH=os.pathsep.join(dict.fromkeys(paths)),
                       OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", TOKENIZERS_PARALLELISM="false")
    if config is not None:
        environment["CAPALITH_CONFIG"] = str(config)
    if mode == "free":
        for key in ("CAPALITH_RANKING", "CAPALITH_RANKING_CONFIG", "TYPESAFE_API_KEY"):
            environment.pop(key, None)
    elif ai_config is not None:
        environment["CAPALITH_RANKING_CONFIG"] = str(ai_config)
    elif not environment.get("CAPALITH_RANKING_CONFIG") and environment.get("TYPESAFE_API_KEY"):
        environment["CAPALITH_RANKING"] = "typesafe"
    return environment


def raw_main(argv: list[str]) -> None:
    """Collect public-surface results without reading labels or computing quality scores."""
    parser = argparse.ArgumentParser(description=raw_main.__doc__)
    parser.add_argument("--raw", action="store_true")
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--ai-ranking-config", type=Path)
    parser.add_argument("--modes", nargs="+", choices=("free", "ai"), default=["free", "ai"])
    parser.add_argument("--repeats", type=int, default=5, help="warm MCP samples per prompt after its first call")
    parser.add_argument("--cold-calls", type=int, default=5, help="new CLI processes per prompt and mode")
    parser.add_argument("--timeout", type=float, default=120, help="seconds per public-surface call")
    args = parser.parse_args(argv)
    for key in ("repo", "database", "cases", "output", "config", "ai_ranking_config"):
        value = getattr(args, key)
        if value is not None:
            setattr(args, key, value.resolve())
    if args.output.exists():
        parser.error("output already exists; preserve earlier measurements")
    if args.repeats < 1 or args.cold_calls < 1 or args.timeout <= 0:
        parser.error("repeat counts and timeout must be positive")
    if len(set(args.modes)) != len(args.modes):
        parser.error("modes must be distinct")
    cases = raw_cases(json.loads(args.cases.read_text()))
    if "ai" in args.modes:
        env = raw_environment(args.repo, "ai", args.config, args.ai_ranking_config)
        if not env.get("CAPALITH_RANKING_CONFIG") and not (
                env.get("CAPALITH_RANKING") and env.get("TYPESAFE_API_KEY")):
            parser.error("AI mode needs the owner's configured server environment or an authorized transport pointer; never pass a key as an argument")
    resource.setrlimit(resource.RLIMIT_AS, (8 * 1024**3, 8 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    sys.path.insert(0, str(args.repo))
    if args.config is not None:
        os.environ["CAPALITH_CONFIG"] = str(args.config)
    import anyio
    from mcp import ClientSession, StdioServerParameters, stdio_client
    from capalith import answer
    from capalith.settings import load_settings

    settings = load_settings()
    if settings["suggestion"]["allow_paid"]:
        parser.error("raw task-start hook measurement requires suggestion.allow_paid=false")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def git_value(*parts: str) -> str | None:
        response = subprocess.run(["git", "-C", str(args.repo), *parts], capture_output=True, text=True)
        return response.stdout.strip() if response.returncode == 0 else None
    result = {
        "format": "capalith.raw-measurement/v1", "state": "running",
        "repo": str(args.repo), "repo_sha": git_value("rev-parse", "HEAD"),
        "product_tree": git_value("rev-parse", "HEAD:capalith"),
        "origin_main_sha": git_value("rev-parse", "origin/main"),
        "origin_main_product_tree": git_value("rev-parse", "origin/main:capalith"),
        "database_sha256_before": hashlib.sha256(args.database.read_bytes()).hexdigest(),
        "cases_sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        "config_sha256": hashlib.sha256(args.config.read_bytes()).hexdigest() if args.config else None,
        "started_at": time.time(), "load_before": os.getloadavg(),
        "modes": args.modes, "warm_repeats_per_prompt": args.repeats,
        "cold_calls_per_prompt": args.cold_calls,
        "rows": [], "errors": [], "quality_scores": "not_computed; advisor owns labels",
        "hook_order": "before_discover is task arrival; after_discover is explicitly warmed-cache behavior",
        "latency_scope": "full-record public MCP discover; cold CLI includes interpreter/model startup; OS filesystem caches are not cleared",
        "spend": {"provider_cost": None, "status": "not_exposed_by_public_discover; reconcile authorized owner receipts separately"}
                  if "ai" in args.modes else {"provider_cost": 0, "status": "free_only"},
    }
    def save() -> None:
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    save()

    def record_body(body: dict, mode: str) -> dict:
        status, signal = answer.judge(body, settings["answer"])
        ranking = body.get("ranking", {})
        return {"raw": body, "top_four": [item["name"] for item in body["candidates"][:4]],
                "status": status, "signal": signal, "refused": status == "no_match",
                "ranking_path": ranking.get("path"),
                "mode_fulfilled": ranking.get("path") == mode}

    def cold(command: list[str], environment: dict[str, str], payload: str | None = None) -> dict:
        started = time.perf_counter()
        try:
            child = subprocess.run(command, cwd=args.repo, env=environment, input=payload,
                                   capture_output=True, text=True, timeout=args.timeout)
            return {"ms": 1000 * (time.perf_counter()-started), "exit_code": child.returncode,
                    "stdout": child.stdout, "stderr": child.stderr}
        except subprocess.TimeoutExpired:
            return {"ms": 1000 * (time.perf_counter()-started), "timeout": True,
                    "exit_code": None, "stdout": "", "stderr": "measurement_timeout"}

    def add_error(mode: str, case_id: str, surface: str, reason: str) -> None:
        result["errors"].append({"mode": mode, "id": case_id, "surface": surface, "reason": reason})

    async def exercise() -> None:
        for mode in args.modes:
            environment = raw_environment(args.repo, mode, args.config, args.ai_ranking_config)
            common = ["--db", str(args.database)]
            if args.config:
                common += ["--config", str(args.config)]
            params = StdioServerParameters(command=sys.executable,
                args=["-m", "capalith.mcp_server", *common], cwd=args.repo, env=environment)
            log = args.output.with_name(args.output.stem + "." + mode + ".server.log")
            with log.open("w") as errlog:
                async with stdio_client(params, errlog=errlog) as streams:
                    async with ClientSession(*streams, read_timeout_seconds=args.timeout) as session:
                        await session.initialize()
                        for case in cases:
                            row = {"mode": mode, "id": case["id"], "query": case["query"],
                                   "mcp": [], "cold_cli": [], "hook": {}}
                            result["rows"].append(row)
                            payload = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": case["query"]})
                            hook_command = [sys.executable, "-m", "capalith", "suggest", *common, "--hook"]
                            row["hook"]["before_discover"] = cold(hook_command, environment, payload)
                            if row["hook"]["before_discover"]["stderr"] or row["hook"]["before_discover"]["exit_code"] != 0:
                                add_error(mode, case["id"], "hook_before", "diagnostic_or_failure; silence is not a successful refusal")
                            for repetition in range(args.repeats + 1):
                                started = time.perf_counter()
                                response = await session.call_tool("discover", {"query": case["query"], "limit": 4, "detail": "full"})
                                sample = {"ms": 1000 * (time.perf_counter()-started),
                                          "repetition": repetition, "is_error": response.is_error}
                                if response.is_error:
                                    sample["content"] = [block.model_dump(mode="json") for block in response.content]
                                    add_error(mode, case["id"], "mcp", "tool_error")
                                else:
                                    body = response.structured_content
                                    if body is None:
                                        body = json.loads(response.content[0].text)
                                    sample.update(record_body(body, mode))
                                    if not sample["mode_fulfilled"]:
                                        add_error(mode, case["id"], "mcp", "requested_ranking_mode_not_used")
                                row["mcp"].append(sample)
                                save()
                            row["hook"]["after_discover"] = cold(hook_command, environment, payload)
                            if row["hook"]["after_discover"]["stderr"] or row["hook"]["after_discover"]["exit_code"] != 0:
                                add_error(mode, case["id"], "hook_after", "diagnostic_or_failure")
                            cli = [sys.executable, "-m", "capalith", *common, "--limit", "4", "discover", case["query"]]
                            for _ in range(args.cold_calls):
                                sample = cold(cli, environment)
                                if sample["exit_code"] != 0:
                                    add_error(mode, case["id"], "cold_cli", "process_failure")
                                else:
                                    try:
                                        sample.update(record_body(json.loads(sample["stdout"]), mode))
                                        if not sample["mode_fulfilled"]:
                                            add_error(mode, case["id"], "cold_cli", "requested_ranking_mode_not_used")
                                    except (ValueError, KeyError, TypeError):
                                        add_error(mode, case["id"], "cold_cli", "invalid_discovery_record")
                                row["cold_cli"].append(sample)
                                save()
    try:
        anyio.run(exercise)
    except BaseException as error:
        result["state"] = "failed"
        result["failure_type"] = type(error).__name__
        save()
        raise
    result.update(state="complete" if not result["errors"] else "partial",
                  finished_at=time.time(), load_after=os.getloadavg(),
                  database_sha256_after=hashlib.sha256(args.database.read_bytes()).hexdigest(),
                  child_peak_rss_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
    save()
    print(json.dumps({"state": result["state"], "rows": len(result["rows"]),
                      "errors": len(result["errors"]), "output": str(args.output)}, indent=2))
    if result["errors"]:
        raise SystemExit(1)


def percentile(values: list[float], fraction: float) -> float:
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)]


def summarize(rows: list[dict]) -> dict:
    positives = [r for r in rows if r["acceptable_skills"] and r.get("group") != "close"]
    negatives = [r for r in rows if not r["acceptable_skills"] and r.get("group") != "close"]
    close = [r for r in rows if r.get("group") == "close"]
    return {
        "answerable": len(positives),
        "top1_hits": sum(r["top1"] for r in positives),
        "top4_hits": sum(r["top4"] for r in positives),
        "no_answer_cases": len(negatives),
        "correct_abstentions": sum(not r["names"] for r in negatives),
        "wrong_refusals": sum(not r["names"] for r in positives),
        "close_cases": len(close),
        "close_top1": sum(r["top1"] for r in close),
        "close_top4": sum(r["top4"] for r in close),
        "semantic_dropped": sum("semantic" not in r["method"] for r in rows),
        "calls": len(rows),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--cold-calls", type=int, default=3)
    args = parser.parse_args()
    args.repo = args.repo.resolve()
    args.database = args.database.resolve()
    args.output = args.output.resolve()
    if args.output.exists():
        parser.error("output already exists; preserve earlier measurements")
    # The scope bounds the entire process tree. Child address spaces get the
    # same additional bound, with core dumps disabled.
    resource.setrlimit(resource.RLIMIT_AS, (8 * 1024**3, 8 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for name in ("CAPALITH_RANKING", "CAPALITH_RANKING_CONFIG", "TYPESAFE_API_KEY"):
        os.environ.pop(name, None)
    os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", TOKENIZERS_PARALLELISM="false")
    os.environ["PYTHONPATH"] = str(args.repo)
    sys.path.insert(0, str(args.repo))
    import anyio
    from mcp import ClientSession, StdioServerParameters, stdio_client

    document = json.loads(args.cases.read_text())
    cases = document["cases"]
    result = {
        "repo": str(args.repo), "database_sha256": hashlib.sha256(args.database.read_bytes()).hexdigest(),
        "cases_sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        "started_at": time.time(), "load_before": os.getloadavg(),
        "cpu_count": os.cpu_count(), "scope_memory_max": Path("/proc/self/cgroup").read_text(),
        "memory_limit_bytes": 8 * 1024**3, "ranking": "off", "rows": [],
        "cold_cli_ms": [], "state": "running",
    }
    def save() -> None:
        args.output.write_text(json.dumps(result, indent=2) + "\n")
    save()
    memory_file = args.output.with_suffix(".mcp-memory.json")
    wrapper = (
        "import atexit,json,resource,runpy,sys; from pathlib import Path; "
        f"atexit.register(lambda: Path({str(memory_file)!r}).write_text(json.dumps({{'peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}}))); "
        "sys.argv=['capalith.mcp_server',*sys.argv[1:]]; runpy.run_module('capalith.mcp_server',run_name='__main__')"
    )
    async def exercise() -> None:
        params = StdioServerParameters(command=sys.executable, args=["-c", wrapper, "--db", str(args.database)], cwd=args.repo, env=dict(os.environ))
        with args.output.with_suffix(".server.log").open("w") as errlog:
            async with stdio_client(params, errlog=errlog) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    for repetition in range(args.repeats + 1):
                        for case in cases:
                            started = time.perf_counter()
                            response = await session.call_tool("discover", {"query":case["query"], "limit":4})
                            elapsed = 1000 * (time.perf_counter() - started)
                            if response.is_error:
                                raise RuntimeError(response.content)
                            body = response.structured_content
                            if body is None:
                                body = json.loads(response.content[0].text)
                            names = [r["name"] for r in body["candidates"]]
                            accepted = set(case["acceptable_skills"])
                            result["rows"].append({"id":case["id"], "repetition":repetition, "ms":elapsed,
                                "acceptable_skills":case["acceptable_skills"], "group":case.get("group","strong"), "names":names,
                                "top1":bool(names and names[0] in accepted), "top4":bool(accepted.intersection(names[:4])),
                                "method":body["retrieval"]["method"], "retrieval":body["retrieval"], "load":os.getloadavg()})
                        save()
    anyio.run(exercise)
    for index in range(args.cold_calls):
        started = time.perf_counter()
        child = subprocess.run([sys.executable,"-m","capalith","--db",str(args.database),"--limit","4","discover",cases[index % len(cases)]["query"]], cwd=args.repo, env=os.environ, capture_output=True, text=True, timeout=120)
        if child.returncode:
            raise RuntimeError(child.stderr)
        result["cold_cli_ms"].append(1000 * (time.perf_counter() - started))
        save()
    warm = [r["ms"] for r in result["rows"] if r["repetition"] > 0]
    result.update(quality=summarize([r for r in result["rows"] if r["repetition"] == 0]),
        warm_mcp_p50_ms=percentile(warm,.5), warm_mcp_p95_ms=percentile(warm,.95),
        first_mcp_ms=result["rows"][0]["ms"], load_after=os.getloadavg(),
        child_peak_rss_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
        mcp_memory=json.loads(memory_file.read_text()) if memory_file.exists() else None,
        finished_at=time.time(), state="complete")
    save()
    print(json.dumps({k:v for k,v in result.items() if k not in {"rows","repo","database_sha256","cases_sha256"}}, indent=2))


if __name__ == "__main__":
    if "--raw" in sys.argv:
        raw_main(sys.argv[1:])
    else:
        main()
