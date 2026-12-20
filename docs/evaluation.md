# Measuring search and task-start hints

`tools/evaluate.py` keeps the original offline scorer and adds `--raw` for an
independently scored set. Keep prompts, labels, catalog copies and output outside
this repository. A raw prompt file contains only IDs and queries:

```json
{"cases": [{"id": "case-1", "query": "The work request to measure"}]}
```

Run it with the repository's installed dependency environment:

```sh
python tools/evaluate.py --raw --repo /absolute/candidate \
  --database /absolute/prepared-catalog.sqlite3 \
  --cases /absolute/prompts.json --output /absolute/new-results.json \
  --config /absolute/settings.toml --modes free
```

Use a consistent frozen catalog and verified local model for every candidate.
The runner records the source commit, product tree, input hashes, actual semantic
state, requested and actual ranking modes, failures, and raw results. It does not
read expected labels or compute relevance scores. Existing output is never
overwritten. A product tree differing from the recorded integration branch must
be treated as a different candidate; a source change outside that product tree,
including the measurement tool itself, is also recorded by the source commit.

Each prompt gets a first persistent MCP call, five subsequent warm MCP calls,
and five new CLI processes by default. `--repeats` and `--cold-calls` change those
counts per prompt. MCP returns full records; the cold CLI path includes Python
and model startup. Filesystem caches are left alone. Retain all samples rather
than treating a fast error or a cached paid result as a fresh provider inference.
The common product status function derives status/refusal outside the timed
full-record MCP call; the unmodified full record remains in the output.

The native `suggest --hook` command is run before discovery and again after it.
The former represents task arrival; the latter measures behavior with whatever
ranking view the explicit search just cached. Score these separately. Existing
cache state can affect the before result, so use an owner-configured private,
empty ranking cache when measuring a fresh baseline. The runner does not clear
caches. Suggestion diagnostics count as errors even if the hook exits zero or
prints no hint. `suggestion.allow_paid` must be false for this measurement.

For AI, select `--modes ai` or `--modes free ai`, using the owner's authorized
server environment or `--ai-ranking-config /absolute/managed-transport.json`.
Do not export a secret into an agent's interactive shell or put one in arguments
or input files. The configuration pointer is forwarded without being copied or
inspected by the runner. Free mode removes the standard ranking/key variables.
An AI request that falls back to free ranking is retained and marked as an error,
not counted as an AI success. An unconfigured AI run fails before measurement.

Repeated AI requests may use cached views, and catalogs larger than the default
view-cache limit can evict earlier results. Public ranking/retrieval records do
not establish whether a provider request occurred and do not expose its charge:
reconcile authorized owner-side request and cost receipts;
the runner reports unknown cost rather than inventing zero. A free-only run
reports zero provider spend.

The process tree inherits an 8 GiB address-space bound and disabled core dumps,
and each public call has a timeout. These are local measurement controls, not
claims about production resource use or support on untested platforms.
