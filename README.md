<p align="center">
  <img src="assets/capalith-mark.svg" alt="Capalith logo" width="120">
</p>

# Capalith

<!-- mcp-name: io.github.Kayhusk/capalith -->

**Capalith helps your coding agent find the right skill for a task.** It indexes the Agent Skills (folders with a `SKILL.md`) on your machine and answers over MCP with ranked matches and where to read them. Search runs locally; AI ranking is optional and off by default.

It is for people who use Claude Code, Codex or another MCP client and keep a folder of skills. Version 0.3.0 is a public beta for native Windows and Linux on x86_64 and macOS on Apple silicon, with Python 3.11 or 3.12. The installation check below has passed on GitHub's hosted Linux, macOS and Windows runners.

Install it from PyPI with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```bash
uv tool install --python 3.11 capalith
```

Then run `capalith-model provision` and connect your agent. The [full steps](#full-installation) say what each one does and how to update an earlier version.

Capalith is a local-first catalog for portable agent skills. It indexes each skill with its supporting files from local directories or Git branches and tags. Search returns ranked matches, declared relationships, and the IDs a host needs to read a selected skill.

Capalith provides:

- local directories and Git branches or tags, with the resolved commit recorded for each scan;
- SQLite FTS5 search, optionally combined with a local semantic model;
- AI ranking for explicit searches with your own TypeSafe key or a host-managed transport, with abstention, local fallback and a reported answer path;
- stable pagination, inspection of stored files, and relationship traversal that handles cycles and enforces depth and result limits;
- sources that can be enabled, disabled, or removed without deleting history;
- read-only checks for changes to Git branch or tag sources;
- an MCP server over stdio with first-search catalog setup and stored-snapshot retrieval.

## Connect and use

Connect Capalith, then ask your agent to find a skill for a task. The server starts without a catalog or source arguments. The first search discovers supported skill directories, prepares the local catalog, and returns matches. No readiness call, database path, source IDs, separate scan command, or companion-guide installation is required. Capalith provides navigation; the agent decides when to use it and the host retains control of skill loading.

Version 0.3.0 supports these native platforms with SQLite FTS5. Git is needed only for Git sources, in version 2.29 or newer.

| Platform | Python | Configured automated checks |
| --- | --- | --- |
| Linux x86_64 | 3.11, 3.12 | Full suite, pinned dependency install, default model download and embedding |
| macOS arm64, Apple silicon | 3.11, 3.12 | Full suite, pinned dependency install, default model download and embedding |
| Windows x86_64, native | 3.11, 3.12 | Full suite, pinned dependency install, default model download and embedding |

The [CI matrix](https://github.com/Kayhusk/capalith/actions/workflows/ci.yml) runs the checks above on pushes to `main` and on every pull request. Platform-specific tests run on the relevant operating system; POSIX-only tests skip on Windows, where native handle, ACL and junction tests run instead. Linux Python 3.13 and WSL2 are additional experimental checks. These checks do not establish a person completing installation, Intel Mac or Windows ARM compatibility, network filesystem behavior, or performance across platforms.

The `README install and MCP` jobs additionally run the marked commands below outside the checkout, in clean homes on Linux, macOS and Windows with Python 3.11. One pass runs the install command exactly as written, which installs the published package from PyPI; another replaces only the package name with the wheel CI builds from the checkout. Each provisions and verifies the model, checks Claude Code's real stdio connection and Codex's registration, then searches three example skills through the installed server's MCP protocol. Before 0.3.0 was published, the check passed with the 0.3.0 wheel built by CI on GitHub's hosted Linux, macOS (macos-15) and Windows runners. The full suite passed for 0.3.0 on Linux, native Windows and macOS arm64, each with Python 3.11 and 3.12. These checks need no account or API key and do not prove a model choosing a tool, a desktop application's PATH, macOS Gatekeeper, Windows SmartScreen, or a person completing installation.

Version 0.3.0 is the first one on [PyPI](https://pypi.org/project/capalith/). The [GitHub pre-release](https://github.com/Kayhusk/capalith/releases/tag/v0.3.0) holds the same wheel and source archive. Version [0.2.4](https://github.com/Kayhusk/capalith/releases/tag/v0.2.4), available only on GitHub, has the same native platform support. The earlier [0.2.2 pre-release](https://github.com/Kayhusk/capalith/releases/tag/v0.2.2) predates the native Windows port; its README describes that version. Earlier releases are on the [releases page](https://github.com/Kayhusk/capalith/releases); 0.1.4, 0.1.5 and 0.2.0 were never published, and the [changelog](CHANGELOG.md) includes them in 0.2.1.

### Versions and upgrades

Starting with 0.3.0, a minor release (0.4.0, 0.5.0 and so on) may require settings changes, a catalog migration or a re-index.
Any such change will include upgrade instructions in the changelog, including backup and shared-client steps where needed.
Patch releases (0.3.1, 0.3.2 and so on) will keep existing settings and catalogs compatible, without a required migration or re-index.

This policy starts with the beta. Earlier releases used patch numbers for some upgrade steps: 0.2.1 upgraded the catalog format, 0.2.2 and 0.2.3 added settings that older readers reject, and 0.2.4 changed the semantic index fingerprint. Read those releases' [upgrade notes](CHANGELOG.md) when coming from 0.1.3 through 0.2.4. Version 0.3.0 keeps the catalog format of 0.2.4 and adds two optional settings, `answer.max_redirect_lookups` and `answer.skipped_path_chars`; upgrade every program that shares a settings file before you use them.

<a id="optional-task-arrival-suggestions-unreleased"></a>

### Optional task-arrival suggestions (0.2.3)

`capalith suggest --db /absolute/catalog.sqlite3` reads a task from standard input and prints the existing short answer only when its leading status is `exact` or `good`. Other statuses produce no output. An exact name is a name match, and strong AI signals can still be wrong; the agent decides what to read. Catalog text is labelled untrusted, and unranked redirect additions are omitted.

Free `good` needs the configured meaning-score threshold and enough useful terms in the skill's name or description. Single letters, numeric-only tokens, configured hidden words and words common across the searched descriptions do not confirm a match. One useful topic word alone stays unconfirmed; exact skill-name queries keep their existing behavior. The [answer settings](docs/settings.md#the-agents-answer) control these rules. This reduces incidental hints; it does not determine whether a message requests work.

Prepare the catalog through an ordinary search first; `config_show` reports its path. This command opens that snapshot read-only: it never scans, upgrades a catalog, downloads a model or changes host configuration. A missing catalog produces a short diagnostic on standard error and no suggestion.

Enable task-start hooks only when the host skips pure notices, including bare short replies,
and passes work requests. For example, skip "Blocker resolved; check your queue." and pass
"Design a database migration and verify rollback." The host decides which is
work; a notice that reaches Capalith can still produce a false hint. Short work
requests can also be missed.

Free task-start hints use the same `answer.good_from` rule as ordinary answers.
The default BGE model now enables that rule, requiring useful declared evidence
as well as semantic confidence. Set `answer.good_from = 0` to keep free matches
uncertain and silence their hints. Explicit routing notices and standalone
no-action messages are skipped before catalog access; the owner can configure
`suggestion.operational_patterns`. Suggestions search the body of a complete
outer `From`/`To`/`Sent` envelope, without its single routing reply/footer line.
For a native `Queue handoff: qitem-... - check your queue. Summary: ...`, the
summary supplies the task. Real work in that summary still searches; headers,
row routing and reply commands cannot supply match evidence. Ordinary CLI/MCP
discovery keeps its original query. These are narrow notice patterns, not a general task classifier.
Review prose goes through ordinary search: a closed-review sentence cannot
categorically suppress a following task. Equal fused scores
within a source priority use metadata lexical order before alphabetical order
when `search.metadata_ties` and `search.metadata_first` are enabled.

With `--hook`, standard input is a JSON object with `hook_event_name: "UserPromptSubmit"` and a string `prompt`; other fields are ignored. Without it, input is plain task text. Nonempty standard output is plain context for the agent, not an instruction to activate a skill or block a prompt. Invalid or empty input is silent. Handled configuration, argument and worker failures exit zero with diagnostics on standard error, so they cannot return the hosts' prompt-blocking exit code. A process killed by its host or operating system can still exit abnormally.

CLI input, hints and diagnostics use UTF-8, including through Windows pipes.
Malformed UTF-8 task input produces a short diagnostic without echoing the input.

Suggestions make **no new paid requests by default**. They reuse a valid existing AI view or use free search; an unfamiliar task can therefore stay silent. Enabling ordinary AI search alone does not opt task-arrival suggestions into spending. The owner can separately set `suggestion.allow_paid = true` in trusted user settings after choosing a transport and its budget controls. An uncached AI search can then make the existing two provider requests, with no automatic retry. Queries and skill text follow the [existing AI data and cache contract](docs/ranking.md).

The configurable operation budget covers the child search, including ranking, and cleanup stops its nested ranking worker on timeout. It starts after settings and bounded input are read; it does not cover imports or a stalled input stream. The host must set its own whole-command timeout. Input and worker output are bounded by [suggestion settings](docs/settings.md#task-arrival-suggestions); no partial worker output is forwarded. A timed-out paid request can still be charged, and a missing usage receipt is unknown spend.

Capalith installs no hook. The host operator owns wiring, timeout, catalog selection and whether to enable this feature. Its `UserPromptSubmit` payload follows the [Claude Code](https://code.claude.com/docs/en/hooks) and [Codex](https://developers.openai.com/codex/hooks/) contracts; subprocess tests cover those payload shapes, not a live host installation. Upgrade every reader of a shared settings file before adding the new `[suggestion]` table; versions before 0.2.3 reject it.

<a id="optional-suggestion-outcomes-unreleased"></a>

### Optional suggestion outcomes (0.2.3)

With local usage logging enabled, a host can pass an opaque `--task-id TOKEN` to `capalith suggest` and correlate the generated hint through `capalith usage task TOKEN`. The normal hint stays plain text. The host separately records task starts, hints shown and skills opened; the review owner records its existing proof's verdict and an explicit assessment of skill fit. Capalith observes none of those external actions itself.

For exact correlation to one invocation, add `--json`. A nonempty hint becomes a versioned JSON object with `v: 1` and `text` containing the unchanged hint. An optional `receipt` carries its saved `task_id`, `suggestion_id` and ordered `skills` version references. It is absent without a task token, when logging is off or when saving fails. Uncertain searches and handled errors still print nothing on stdout. The host extracts `text` before showing the hint and uses that receipt for later attestations; receiving it alone never means shown or opened. See the [receipt contract](docs/outcomes.md#invocation-receipts) for ordering, failure and privacy limits.

The token is unique per task; a hash of a durable host task id is fine. Never derive it from task text, account/session identity or a secret. Review revisions cover the whole task: each new revision must restate evidence for all still-relevant opened skills, or omitted skills become unknown. Outcome unknown also includes no observed skill use. If saving generation fails, stderr reports `suggestion_observation_unrecorded: 1` without failing the hint; this is an invocation count, not a durable weekly drop total.

`capalith usage record` accepts one strict, versioned JSON observation on stdin. The existing private usage log stores opaque task/bundle references, status and numeric confidence, never task text or paths. Logging remains off by default, best effort and subject to its existing retention. Concurrent retries may append duplicate rows; reports count an identical event once. A failed write returns an explicit unconfirmed receipt, not a claim of delivery.

`capalith usage weekly --week YYYY-MM-DD` reports confirmed fitting-skill tasks divided by observed task starts for that Monday's UTC week. Confirmation needs the matching generated, shown, opened and latest review evidence, with both a pass and an explicit fit. A pass alone does not prove fit. Missing or contradictory evidence stays unknown; no observed tasks means no rate, and the report makes no claim about uninstrumented tasks. `--json` includes stage and evidence-quality counts. Daily search counts keep their existing meaning.

See the [event and correlation contract](docs/outcomes.md) for exact fields, review revisions, replay, privacy and retention. Host/reviewer wiring is owner work; no hook, collector, automatic training or real weekly coverage is installed or claimed. Upgrade shared settings readers before adding the new `usage.max_event_bytes` override; old readers reject it.

### Full installation

Use Python 3.11 or 3.12 on a native platform in the table above. The commands below install the published package from PyPI; uv can fetch the requested Python. WSL2 is optional on Windows. If you choose it, keep your skill folders and Capalith's files on its Linux filesystem.

The earlier Linux installation measurement used about 300 MB of disk, plus about 100 MB when uv also installed Python: the program and libraries took 236 MB, the default model about 67 MB, and uv's Python 3.11 about 96 MB. Windows and macOS installation sizes and times have not been measured.

1. Install [uv using its instructions for your operating system](https://docs.astral.sh/uv/getting-started/installation/), then open a new terminal if the installer asks you to update your PATH.
2. Install Capalith:

   <!-- stranger-install:install -->
   ```bash
   uv tool install --python 3.11 capalith
   ```

   If an earlier version is already installed, this command can end without an error and leave it in place: run `uv tool install --python 3.11 --upgrade capalith` to update it, then `capalith --version` to see the version.

   Python 3.12 can be selected with `--python 3.12`. To install from source instead, download or clone this version, open a terminal beside `pyproject.toml`, and run `uv tool install --python 3.11 .`.

3. If uv warns that its tool folder is not on your PATH, run `uv tool update-shell` and open a new terminal ([uv's tool documentation](https://docs.astral.sh/uv/concepts/tools/)). If a command below says "command not found", this is why.
4. Download the search model once, then check it. `capalith-model provision` says what it will download before it starts (about 67 MB from Hugging Face) and where the files go (`$XDG_CACHE_HOME/capalith/models`, `~/.cache/capalith/models` by default); it needs the network once. Both commands print the model's path when they work.

   <!-- stranger-install:model -->
   ```bash
   capalith-model provision
   capalith-model verify
   ```

On the earlier Linux test machine the install took about 40 seconds and the model download about 10.

To see which version a command runs, use `capalith --version`, `capalith-mcp --version` or `capalith-model --version`: each prints its own name and the installed version and exits 0. 0.1.3 does not have the flag; its three commands exit 2.

This installs the CLI, MCP server, bundled guidance, and semantic-search dependencies in an isolated environment. Provisioning downloads and verifies the pinned local model once. Indexing and the free search path then run locally. Enable AI ranking with your own TypeSafe key or a host-managed transport; otherwise the free ranking answers. See [ranking configuration and data flow](docs/ranking.md). The full install includes every shipped capability; there are no optional feature extras. SQLite BM25 remains the fallback if the local model is unavailable, not a reduced installation tier.

In an existing isolated Python 3.11 or 3.12 environment, `python -m pip install .` installs the same package. Do not install Capalith's dependencies into an agent host's own environment.

To rebuild a reviewed development wheel with matching bytes, use the [declared backend and fixed-timestamp recipe](docs/building.md). Its scoped check distinguishes archive timestamps from changed product files; no shared installation or release is performed by that recipe.

### Connect your agent

Install your client first using its own instructions: [Claude Code](https://code.claude.com/docs/en/setup) or [Codex](https://developers.openai.com/codex/cli). Then run its connection command below ([Claude Code's MCP documentation](https://code.claude.com/docs/en/mcp), [Codex's MCP documentation](https://developers.openai.com/codex/mcp)). The `--` separates the client's own options from Capalith's command:

<!-- stranger-install:connect -->
```bash
claude mcp add --transport stdio capalith -- capalith-mcp
codex mcp add capalith -- capalith-mcp
```

Check the connections without an API key or login:

<!-- stranger-install:check -->
```bash
claude mcp get capalith
codex mcp list
```

Claude Code should report `Status: Connected`: it starts the server and completes its MCP handshake. Codex's list confirms registration only. A model conversation in either client needs that client's own account; these checks do not prove an agent choosing or calling a tool.

To search one more skill folder of your own, add `--extra-source /absolute/path` after `capalith-mcp` in the same command. Other clients take the same command in their own MCP settings, as below.

Clients that use `mcpServers` accept this form; other clients expose the same command through their native MCP settings:

```json
{
  "mcpServers": {
    "capalith": {
      "command": "capalith-mcp"
    }
  }
}
```

Use an absolute executable path if the client does not inherit your shell's `PATH`. On Linux and macOS, `command -v capalith-mcp` returns it. On Windows, `uv tool dir --bin` shows the directory containing `capalith-mcp.exe`. Capalith owns catalog setup. Your client owns connecting the server and exposing its tools. After connecting, ask the agent to find a skill for a task.

Hermes filters subprocess environment variables. This POSIX shell example preserves its current profile in the same native connection operation:

```bash
PROFILE=default
hermes --profile "$PROFILE" mcp add capalith \
  --command "$(command -v capalith-mcp)" \
  --env "HERMES_HOME=$(dirname "$(hermes --profile "$PROFILE" config path)")"
```

Set `PROFILE` to the intended Hermes profile. The native config path resolves its actual directory, without relying on the shell's inherited profile environment. Use Hermes's `/reload-mcp` in the intended conversation after changing its connection. Clients that filter environment variables must also forward any custom `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, or variables used in external skill paths. Capalith sees the subprocess environment supplied by the client, not private parent-process state.

For profile-local model and catalog storage, set `CAPALITH_SEMANTIC_MODEL` during provisioning and in the MCP entry, and set the entry's `XDG_DATA_HOME` to that profile's chosen data directory. These settings change storage locations, not available features.

### Check that it works

<!-- stranger-install:query -->
Ask your agent: "Find a skill for tuning a violin." The agent searches in its own words; for the search `tuning a violin` the answer below is exactly what Capalith returned, on three made-up skills (violin tuning, pasta cooking, tide tables). The first search prepares the catalog and answers in about a second or two; later searches answer in a fraction of a second. The path after `read:` is the full path of that skill's `SKILL.md`; here it is shown with your home folder as a placeholder.

```
possible: Possible match. Read the first summary before you load it.
1. violin-tuning: Tune a violin by ear or with a tuner, string by string, and keep it in tune. (matched by meaning and your words 'tuning', 'violin')
   read: <your home folder>/.claude/skills/violin-tuning/SKILL.md
2. pasta-cooking: Cook dried pasta to al dente and pair it with a simple sauce. (matched by words only)
   read: <your home folder>/.claude/skills/pasta-cooking/SKILL.md
3. tide-tables: Read a harbour tide table and decide when a small boat can leave or return. (matched by words only)
   read: <your home folder>/.claude/skills/tide-tables/SKILL.md
```

The first skill is the one that fits; the other two are listed only because a search lists up to three skills by default. Read the status and the first summary, not the whole list.

The status word says how far to trust the answer. A storage warning may precede it; address that warning even when free results remain usable. A result marked `possible` or `weak` is a candidate to check, not a promise:

- `exact`: the skill's name is what you asked for.
- `good`: AI ranking strongly favors the first skill and its verification strongly favors some skill fitting, with no near tie; or free search meets `answer.good_from` with enough useful name/description evidence. That free rule is enabled for the default BGE model; the Arctic profile leaves it off until the owner calibrates it. This reports the model's signal, not a guarantee that the skill fits. See [settings](docs/settings.md).
- `possible`: AI ranking is uncertain about its first choice or whether any skill fits, or its probabilities are unavailable. On the free path, useful words of your task support the skill's name or description after the refusal checks, and nothing confirms it. Hidden words and scoped description frequency qualify evidence in both fields; see [settings](docs/settings.md). Read the summary, then use the skill if it fits.
- `weak`: no word of yours, other than common ones, is in the name or description; only the meaning, or only the skill's body, relates, and the line says which. Read the summary, and carry on without a skill if it does not fit.
- `close`: the first two AI probabilities are nearly tied; on the free path, the first two results score nearly the same by meaning and no word of yours is in the first one's name or description. It does not say that either fits: read both summaries and pick one, or carry on without a skill.
- `no_match`: nothing matched; your opt-in combined refusal rule finds a sufficiently detailed query with an observed semantic miss and too little useful name/description evidence; the best meaning score is below your optional absolute floor; or AI says none of the skills it was shown fits. Combined free refusal is off by default; enable it with `answer.refuse_unsupported = true`. Short keyword lookups remain uncertain, a strong lexical match can survive below the semantic gate, and an unavailable model cannot establish this rule's refusal. These are model/catalog relevance signals, not a guarantee. See [settings and opt-in](docs/settings.md#choosing-the-embedding-model).

If the first search answers `no_skill_sources`, Capalith found no skill folder (the message lists where it looked): put a skill (a folder with a `SKILL.md`) in a folder your agent reads, such as `~/.claude/skills`, or connect with `--extra-source` as above.

### Bring your own TypeSafe key

The built-in transport is included. Use your own TypeSafe account and key; Capalith supplies no key and never borrows another user's credentials.

1. Create a dedicated, revocable key for Capalith in the [TypeSafe console](https://console.typesafe.ai/keys).
2. Validate it before your first search with the free models endpoint. Run this in your own trusted Bash terminal, outside the agent's shell, with shell tracing off. The prompt hides input; the key is not exported or placed in curl's command-line arguments:

   ```bash
   read -rs -p 'Your dedicated TypeSafe API key: ' capalith_key
   printf '\n'
   printf 'Authorization: Bearer %s\n' "$capalith_key" |
     curl --disable --silent --show-error --fail --noproxy '*' \
       --header @- --output /dev/null --write-out 'HTTP %{http_code}\n' \
       https://api.typesafe.ai/v1/models
   unset capalith_key
   ```

   HTTP 200 confirms the key can list models; HTTP 401 means authentication failed. This check makes no paid inference request and does not prove a search works.
3. Set `CAPALITH_RANKING=typesafe` and `TYPESAFE_API_KEY` only in the MCP server's own secret or environment entry, then reconnect that server. Avoid exporting the key into an interactive shell shared with the agent. Run an explicit `discover` search and check `ranking.path` is `ai`; a `free` path includes `ranking.reason`. `missing_key` means TypeSafe was enabled but its key was absent or blank in the server environment; check that the client forwards it, then reconnect. Without the opt-in or a key, this route stays disabled; search is free unless a host-managed route is configured. Never put a key in a search, catalog file, ranking JSON or chat message.

A key in a shell or server environment can be read by the agent's own tools, and a malicious skill could try to obtain it. A server-specific secret entry limits where it is inherited; it does not isolate it from tools that can inspect that server. Use a dedicated key, watch its usage in the console, and revoke it to stop further spending.

The key is read from the worker's environment and sent only in the HTTPS authorization header to [TypeSafe's System One endpoint](https://docs.typesafe.ai/api/system-one), or to the `ranking.endpoint` you set in your own settings file (no query, project file or environment proxy can change it). The built-in transport follows no redirects, uses no environment proxy and retries no paid request. It sends your query, scoped skill names and descriptions, and shortlisted instruction excerpts. Source paths, catalog IDs and supporting resource files stay local. There are no automatic prompt hints or background provider calls.

An uncached successful search normally makes two requests. TypeSafe [currently charges $0.042 per million input tokens](https://docs.typesafe.ai/models), with output tokens free: 20,000 combined input tokens cost $0.00084. The [shipped policy](capalith/ranking-policy.json) caps each request at 240,000 bytes (240 KB). At roughly 60,000 input tokens, a near-limit request costs about $0.0025, or about $0.005 for a two-request search. Tokenization varies: the byte cap is not an exact token or dollar cap. There is no limit on how many searches an agent makes. Only identical queries with unchanged catalog, scope and configuration can reuse an unexpired cached view; different queries can each cost money. Cached continuation makes no provider request. A timeout or failed cache write can still leave a charge.

The built-in route has no spending cap or usage journal. [TypeSafe documents no per-key spend limit](https://help.typesafe.ai/articles/8310295754-who-can-create-and-manage-api-keys); its organization balance can still limit prepaid spending, subject to [auto-recharge and invoice billing](docs/ranking.md#bring-your-own-typesafe-key). Monitor Settings → Usage and revoke the dedicated key when needed. A valid-key search through the built-in route was not tested live before release; transport checks used a local stub.

Results report the AI or free path, and an AI abstention returns no candidates or recommendations. The private cache stores raw queries and accepted rankings with the policy's one-hour maximum age. Expired entries are never served and are securely deleted on the next access; an idle file persists until then. Unset `CAPALITH_RANKING` to disable the built-in route. The [ranking contract](docs/ranking.md) describes errors, retention and the host-managed alternative.

### Host-managed transport

An operator can keep its existing managed TypeSafe callable, importable by Capalith's Python interpreter. Put its `module:function` name and pointer-only options in a local JSON file, then set `CAPALITH_RANKING_CONFIG` to that file's absolute path in the CLI or MCP server environment. This explicit route takes precedence over the built-in opt-in. The file and containing directory must belong to the caller and have no group or world write permission, normally 0600 and 0700. Clients that filter environment variables must forward this setting and the transport's explicit absolute `PYTHONPATH` roots. See the [configuration example and transport contract](docs/ranking.md#host-managed-configuration).

Configured explicit searches send the query, scoped skill names and descriptions, and shortlisted instruction excerpts to the host's provider. Source paths, catalog IDs and supporting resource files stay local. The managed client owns credentials, permission, spending limits and attempted-call accounting; keys do not go in Capalith configuration. There are no automatic prompt hints or background provider calls.

The same ranking, fallback and continuation contract applies to both routes. The operator's managed client retains its credential and budget controls.

### Check readiness in the search runtime

Run `capalith-model verify` with the same environment that starts the server. A model provisioned under another profile's cache does not make this runtime ready. If verification fails because the pinned model is absent, use the documented `capalith-model provision` command in that environment, then verify again. If the model folder is there but incomplete, provisioning adds the missing files. It never replaces a file: if one fails its check, it names that file; move it away and provision again. Provisioning downloads model files; searching never downloads them. Keep the selected location within the current profile's permitted storage.

Check `retrieval.method` on a free search result: `sqlite_fts5_bm25_local_semantic_rrf` confirms that query used both local rankings. `sqlite_fts5_bm25` can mean the local model or indexed vectors were unavailable, or that no semantic candidate met the similarity threshold. Run the native model verification and check the selected catalog before attributing that result to setup. Stored vectors alone do not establish model readiness; a ready model does not guarantee a semantic match for every query. Do not lower the threshold just to change the reported method.

Measure model provisioning, first catalog preparation, the first query and repeated queries separately. A warm search does not include first-use setup, and a successful local setup does not establish ranking quality. Compare the same queries and expected skills before and after changing readiness or sources.

A server that has not searched for five minutes drops the search model from memory and loads it again, from the files already on disk, at its next search. `semantic.idle_release_seconds` sets the wait (`0` keeps the model); the first search after a release took about 0.14 to 0.16 s against about 0.04 s warm on our 174-skill catalog, and results are unchanged. The measurements cover a few runs on one Linux machine; their limits are in [the settings page](docs/settings.md#releasing-the-search-model-when-idle).

### Select the host's actual skill roots

A fixed `--source` list searches only those roots and the folders that category or skill links inside them lead to. `source_paths`, which an agent can set, does not follow links that lead outside its folders; the search answer names them instead. The CLI's `source add-local` ignores such links. A catalog with no invalid or missing entries can still omit skills that the host exposes elsewhere, including a managed seat's projected skill directory. Catalog coverage counts describe the selected sources, not the host's active loadout.

When the host supplies exact authorized roots, pass them as `source_paths` to default-mode `discover` or `index_skills`, in precedence order. To retain selected shared roots, include those after the host root in the same explicit list. Capalith prepares a separate catalog for the selection; it does not require a copied skill tree or an edit to an existing catalog's registrations. Explicit `--source` connections instead require their owner to select the intended roots at startup; they reject per-search source changes.

Use the host's current inventory to check expected skill names against returned artifacts. Source discovery and a successful scan do not grant permission to load a skill. Do not infer managed locations from a seat name, scan other profiles, or treat stale catalog contents as a substitute for the host's current instructions.

### Automatic discovery and refresh

`discover` accepts a query directly and prepares the catalog on first use. It also accepts the actual absolute task `workspace`, including project switches. Without an explicit workspace, Capalith uses [Claude Code's `CLAUDE_PROJECT_DIR`](https://code.claude.com/docs/en/mcp#option-3-add-a-local-stdio-server) when supplied, then the server's working directory. Its installation directory, host profile, task workspace, and catalog can all live separately. `config_show` optionally previews readiness, source locations, and discovery context without creating a catalog.

In automatic mode, `catalog.present_artifacts` counts present artifacts in the ready snapshot. It is zero before preparation and during first preparation, when no ready snapshot is exposed. This counts catalog entries, not the host's active skills.

When a client omits a custom host home from the MCP environment, the agent can supply the known `hermes`, `claude`, or `codex` config home through `host_homes` on the search itself. This overrides discovery context, not host configuration. `source_paths` accepts exact task-authorized roots or roots supplied by native host metadata instead of automatic location discovery. Users do not need to register those sources manually. `index_skills` remains available for an explicit refresh. Omitted context retains the selected workspace and host homes; switching projects does not require reconnecting.

The detector checks these locations, not the whole filesystem:

- [Codex](https://developers.openai.com/codex/skills): `~/.agents/skills`, plus the legacy `$CODEX_HOME/skills` location, defaulting to `~/.codex/skills`.
- [Claude Code](https://code.claude.com/docs/en/skills): `$CLAUDE_CONFIG_DIR/skills`, defaulting to `~/.claude/skills`.
- [Hermes](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills): the current `$HERMES_HOME/skills`, defaulting to `~/.hermes/skills`, plus `skills.create_dir` and `skills.external_dirs` from that profile's `config.yaml`. Configured paths expand `~` and environment variables; relative paths resolve against that profile home. Config reads are limited to 1 MiB and must be regular, non-symlinked files.
- Project `.agents/skills` and `.claude/skills` from the task directory through its nearest Git root, plus `.hermes/skills` at that root. Outside Git, only the task directory is checked.

Root symlinks and linked category or skill directories, including links nested inside categories, resolve to canonical intake roots. In a project's own skill folders, a link is followed only when it stays inside the project or leads into one of your own skill folders; any other is skipped with a warning that names it, and `--extra-source` adds such a folder on purpose. Traversal stops at each skill bundle and skips previously visited directories to avoid cycles. Links inside a skill are not followed: a skill that holds one, or a file that cannot be read, is left out as a whole and the other skills are still indexed. So is a folder that cannot be read or whose path is not valid UTF-8, linked or not, unless you named it yourself as a source. A skill whose front matter is not valid cannot be found either, for example one with a colon in a description without quotes, or with a YAML alias or merge key. The search answer gives the reason for the first such skill, and for front matter what to correct, then its path in quotes, shortened in the middle if it is long. `config_show` lists them all with their full paths under `catalog.skipped_skills`, and the CLI `scan` reports them under `skipped`. A `.git`, `.hg` or `.svn` folder or file inside a skill is never indexed. Identical canonical source roots are deduplicated. Discovery reports warnings and origins; it does not prove a host loaded or used the skills. Other Hermes profiles, plugin registries, managed enterprise locations, dynamic host state, and arbitrary workspace descendants are not searched. This is source-location discovery, not a replacement for each host's skill inventory, enablement, precedence, quarantine, or project-trust rules. The agent must honor those decisions before using retrieved guidance.

The catalog lives under `$XDG_DATA_HOME/capalith/catalogs`, or `~/.local/share/capalith/catalogs` by default. Its path depends on the selected sources and their order, so clients with the same selection and data directory reuse one catalog. First search and changed context prepare the catalog. Searches with unchanged context, including pagination, read stored snapshots without rescanning. Use `index_skills` to observe later source changes. There is no watcher or background service; the only timer drops the search model after it has been idle ([settings](docs/settings.md#releasing-the-search-model-when-idle)). Default-mode `discover` is annotated as catalog-writing and non-destructive; the other retrieval tools remain read-only.

The catalog's immediate containing directory must be owned by your effective user or root, with no other-user write permission. Group write is allowed only for your verified user-private primary group: its name matches your account and neither the group nor user database lists another member. Thus 0700/0755 folders and ordinary 0775 project folders under umask 002 with that scheme work; protected administrator-owned read-only catalogs also work. Other shared writable destinations, including sticky shared folders, are refused with the folder name and repair advice. The catalog file and any journal file beside it follow the same rule. This applies before database/lock access and to read-only opens. First preparation creates missing directories as 0700. The ranking cache uses the same storage rule; refusal gives a visible warning with free results. Symlinks are refused throughout the path; owner/mode checks cover only the immediate directory, so use ancestors you trust. See [catalog directory trust](docs/settings.md#catalog-directory-trust).

After failed setup, correct the cause and use `index_skills`, or supply corrected context to `discover`. Unchanged searches do not retry setup or serve the prior catalog. A skill left out of a scan is not searchable until a later scan can read it. Completed source scans remain stored; a failed source scan preserves that source's previous complete observation. Sources commit independently. Generic setup errors redact source and configuration details; specific settings, link and directory-trust diagnostics can name the escaped owner-selected path or rejected key. A catalog written by a newer Capalith is refused with a fixed sentence holding only two numbers and no path. Do not manually change registrations in an automatically managed catalog.

If you see `catalog_newer: this catalog was written by a newer Capalith (catalog format N; this version reads up to M). Upgrade Capalith, or point at another catalog.`, a newer Capalith has written this catalog (for example, a client that shares it was upgraded first). Upgrade this one, or select another catalog (another `--db`, another `storage.data_dir`, or a different source list); do not delete or edit the file. The same sentence comes from the first catalog call over MCP and the command line. 0.1.3 cannot say it: its MCP server answers `catalog_setup_failed` (or `database_unavailable` on a `--db` server) with no cause, and its command line prints only `unsupported store schema version: N`.

### Add your own folders

Keep native source discovery and add folders in the MCP connection's arguments:

```json
{
  "command": "capalith-mcp",
  "args": ["--extra-source", "/absolute/team-skills", "--extra-source", "/absolute/my-skills"]
}
```

These additions survive reconnects because the client owns the connection settings. Startup stays lazy. No new Capalith config file is needed. Native roots take precedence, followed by extras in the supplied order; canonical duplicates are merged. Missing or unreadable additions fail setup instead of silently dropping the folder.

For connection-local changes, `discover` and `index_skills` accept `extra_source_paths`. A supplied list replaces previous additions; `[]` clears them, and omission retains them. `source_paths` instead selects only explicit roots and cannot appear in the same call. Supplying workspace, host homes, or additions returns to automatic discovery unless explicit roots are also supplied. `--extra-source` cannot be combined with the explicit-only modes below or `--db`.

### Explicit startup sources

The installed server accepts local directories and Git branches or tags:

```bash
capalith-mcp --source /absolute/path/to/skills
capalith-mcp --git https://example.com/skills.git refs/heads/main
```

These optional modes connect and list tools before indexing. Their first `discover`, `inspect`, or `traverse` call indexes only the supplied sources and then keeps the catalog read-only. `config_show` previews readiness (`not_indexed`, `preparing`, `ready`, or `setup_failed`) without preparing a catalog. During preparation, including automatic mode's first index, it answers without waiting or opening the unfinished catalog: the database path is absent and the source inventory is not yet available. `discover` can maintain its separate ranking cache and is marked writing and non-destructive; the other query tools remain read-only. `--source` follows links in the folder you name, also to places outside it, so point it only at folders you trust. `--git` needs Git 2.29 or newer. Repeat `--source` or `--git` to select more sources. Local sources take priority over Git sources; within each group, the first listed source wins a name collision.

Each connection refreshes this explicit selection at its first catalog call. Git preparation may fetch the configured ref; local preparation needs no network. Restart these connections to pick up later source changes. A failed refresh returns a tool error and leaves the connection available; it never serves the old catalog or automatically retries indexing. Correct the cause and reconnect to try again. `automatic_behavior.source_scan` and `automatic_refresh` report `first_catalog_call_per_connection`. Use `--db` below for manual source lifecycle control.

A generic first-call failure keeps `catalog_setup_failed` and names the safe checks: selected source paths, Git URL/ref, and writable catalog storage outside the sources. It does not echo the underlying exception. Specific settings, link, directory-trust and newer-catalog errors retain their own messages. Normal MCP cancellation waits for the already-running preparation thread and retains its result for the next request; it does not start another index. If a hard task cancellation interrupts that wait, the connection records `catalog_setup_cancelled` and requires reconnecting, so an abandoned thread cannot be followed by another preparation in the same connection. Automatic mode retains its explicit `index_skills` recovery operation.

### Count your own usage (off by default)

To see how often your agents search, and how, turn on the local usage log in your settings file (`usage.enabled = true`). Turn it on only after every Capalith server that reads that settings file runs 0.2.2 or newer, and turn it off (remove the `[usage]` table) before you go back to 0.2.1: a 0.2.1 server does not know the table, so every search it answers, including one already running, fails with `settings_error: unknown key usage`; a new one started with `--source` does not start, and one with automatic source discovery starts but fails every call the same way. It writes one line per search on your own machine: the time, how many results, the status word, the duration and a random install id. It never writes the query, a skill's text, a path or an account, and nothing leaves your machine. `capalith usage` prints one line per day from it. Every setting, what a line holds and the measured cost are in [docs/settings.md](docs/settings.md#a-local-usage-log-off-by-default).

### Bundled guidance

The server supplies the companion skill as MCP initialization instructions. It also exposes the exact bundled files at `capalith://guide/SKILL.md` and `capalith://guide/references/operations.md`. Clients decide how to expose those instructions and resources. Capalith does not install or activate a native host skill, and no separate skill installation is required by the server.

## Development setup

The hash locks pin the test dependencies, including MCP and `fastembed`, for each CI interpreter and platform. SQLite must include FTS5.

| Platform | Python 3.11 lock | Python 3.12 lock |
| --- | --- | --- |
| Linux x86_64 | `requirements.txt` | `requirements-linux-py312.txt` |
| macOS arm64 | `requirements-macos-arm64-py311.txt` | `requirements-macos-arm64-py312.txt` |
| Windows x86_64 | `requirements-windows-py311.txt` | `requirements-windows-py312.txt` |

In an isolated Python environment, install the matching lock. This example uses Linux Python 3.11; substitute the lock from the table for your environment:

```bash
python -m pip install --require-hashes -r requirements.txt
python -W error -m unittest discover -s tests -v
```

Counting CI runs the full suite on each native platform and interpreter above, then downloads and executes the default model. Linux Python 3.13 uses `requirements-linux-py313.txt` as an experimental check; WSL2 also remains experimental. These tests cover package and MCP protocol behavior. They do not verify integration with a specific host, remote access, deployment, or package publication.

The semantic model is local. It converts skill text and queries into vectors so related wording can match when BM25 does not. `fastembed` runs the pinned ONNX model on the CPU.

Download and verify the model once:

```bash
python3 -m capalith.semantic provision
python3 -m capalith.semantic verify
```

The semantic model uses the network only during `python3 -m capalith.semantic provision`; its scans and queries use local files with `local_files_only=True`. ONNX Runtime, the library that runs the model, reports usage to its maker by default; Capalith turns that off before the library loads. On Windows the library can still write one start-up event to the system's own tracing, which is recorded only while a trace session is running. An enabled AI ranking transport separately sends explicit search inputs to its provider as described above.

## Advanced: manage a catalog through the CLI

The example below works in a 0755 project folder, or a 0775 folder when its group is your own verified user-private primary group. For other group-writable folders, use a private catalog subdirectory or, if you own the folder and do not need shared writes, remove group/other write permission with `chmod go-w`. Refusals name the exact folder and safely quote the command; do not change someone else's permissions.

These commands are optional. Use them when you want direct control of database placement, source lifecycle, or scan timing instead of source-selected MCP startup.

For these commands, `--db` must name the real database path: symbolic links in its folders or at the database file are refused, including links you own. Earlier versions resolved those links before opening the catalog. A refused link now exits 1 with `catalog_link_refused` and asks you to pass the real path with `--db`. Plain paths, including relative paths and new catalog folders, still work.

```bash
DB="${DB:-capalith.sqlite3}"
ROOT="/path/to/a/skills/root"

SOURCE_ID="$(
  python3 -m capalith --db "$DB" source add-local "$ROOT" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["source_id"])'
)"

python3 -m capalith --db "$DB" scan "$SOURCE_ID"
python3 -m capalith --db "$DB" --source-id "$SOURCE_ID" discover "your query"
```

By default an MCP `discover` call returns a short answer for an agent: a status, then each skill's name, one-sentence summary, reason and the absolute path of its `SKILL.md` (a Git-source skill gets an `inspect` call instead). Pass `detail: full`, or set `answer.detail = "full"` in your [settings](docs/settings.md), for the complete record. The CLI keeps the complete record. A full search returns ranked matches with their source, IDs, matching excerpts, declared relationships, recommendations, and pagination fields. The default page contains five matches. You can request up to 50 per page.

To request the next page without changing the result set, reuse its `view_id` and `next_offset`:

```bash
python3 -m capalith --db "$DB" --source-id "$SOURCE_ID" --limit 10 \
  --offset "$NEXT_OFFSET" --view-id "$VIEW_ID" discover "your query"
```

A view becomes stale if the query, selected sources, catalog, retrieval method, model, or ranking rules change.

## Inspect and traverse

Use the artifact ID and content digest returned by discovery:

```bash
python3 -m capalith --db "$DB" artifact show "$ARTIFACT_ID" "$CONTENT_DIGEST"
python3 -m capalith --db "$DB" artifact show \
  "$ARTIFACT_ID" "$CONTENT_DIGEST" "references/guide.md"

python3 -m capalith --db "$DB" --source-id "$SOURCE_ID" \
  --relationship-type requires --direction both --depth 2 --limit 10 \
  traverse "$ARTIFACT_ID" "$CONTENT_DIGEST"
```

Inspection reads the copy stored in SQLite. It does not reopen the source directory. A resource-specific read returns identity, catalog status, and that resource without manifests, version history, other resources, or relationships. Omit the resource path for full audit inspection. Prefer the host's native reader for ordinary skill use, and reuse instructions already loaded instead of fetching a second copy.

Traversal follows only declared `requires`, `complements`, `alternatives`, `conflicts`, and `supersedes` relationships. It is deterministic and cycle-safe; depth is bounded by `traversal.max_depth` (see [settings](docs/settings.md)).

## Add a Git branch or tag source

Capalith accepts credential-free `https://` URLs without query data and local `file://` URLs. The requested ref must be a fully qualified branch or tag.

```bash
SOURCE_ID="$(
  python3 -m capalith --db "$DB" source add-git \
    "$GIT_URL" "refs/heads/main" |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["source_id"])'
)"
python3 -m capalith --db "$DB" scan "$SOURCE_ID"
python3 -m capalith --db "$DB" source review "$SOURCE_ID"
```

Each scan records the requested ref and resolved commit. Later scans of a moving ref keep records of earlier revisions. `source review` compares the ref with the last scan without storing anything: `absent` lists skills that are gone, and `skipped` lists skills that are still there but cannot be used, each with the reason.

Review fetches the configured ref, compares its commit and skill contents with the last successful scan, and reports any changes without updating the catalog. After upgrading an older database that stores multiple Git revisions for one source, scan that source once before review.

## Enable, disable, or remove sources

```bash
python3 -m capalith --db "$DB" source list
python3 -m capalith --db "$DB" source disable "$SOURCE_ID"
python3 -m capalith --db "$DB" source enable "$SOURCE_ID"
python3 -m capalith --db "$DB" source remove "$SOURCE_ID"
python3 -m capalith --db "$DB" config show
```

Disabled sources remain in the database and can be enabled without another scan. Removed sources remain in history but cannot be enabled again. `config show` is read-only and works before the database exists.

## Connect an existing catalog read-only

```bash
python3 -m capalith.mcp_server --db "$DB"
```

Every mode exposes `discover`, `inspect`, `traverse`, and `config_show`. The default agent-managed connection also exposes `index_skills`. With `--db`, the server uses the exact database path supplied, does not create, migrate, or refresh the catalog, and does not read source files. `--db` cannot be combined with `--source`, `--git`, or `--extra-source`. Explicit-only connections reject automatic-discovery context arguments on search. No mode opens a network listener or configures hosts.

## Retrieval behavior

User-owned [settings](docs/settings.md) can override search, traversal, semantic-model and ranking defaults. No settings file is required.

Configured AI ranking compares the selected skills and verifies shortlisted instructions before accepting a match. The free path ranks BM25 and semantic matches separately, then combines those rankings. Exact names can still match below the semantic similarity threshold. If local semantic search cannot run safely, SQLite BM25 handles the free query.

The lexical order combines resource BM25 with a configurable BM25 contribution
from the skill's declared name and description. A single incidental description
word does not create an absolute priority class. English inflections are matched
in the metadata index. Instruction and reference matches remain searchable,
including on later pages. `search.metadata_first = false` restores resource-only lexical order;
see [field weights and limits](docs/settings.md#search-and-traversal). This is an
ordering rule, not a guarantee that a returned skill fits.

Free results also include `semantic.status`, `reason`, `indexed` and `total`. `used` confirms a semantic contribution; `no_match` means no semantic candidate passed the gate; `unavailable` names a model or vector failure; with reason `model_not_installed`, run `capalith-model provision` and refresh. With the model in place, `stale` asks for `index_skills` after an incomplete index or changed model/projection. A stale index falls back to lexical search until refreshed.

The default projection now includes up to 2048 body characters, previously 64,
using the same local model. Existing catalogs need one index refresh before
semantic ranking and its hints resume. The first automatic-mode catalog call
after upgrading waits for this re-index to finish. An explicit `--db` connection never
rebuilds its catalog. Set `semantic.projection.body_chars = 64` to retain the
older projection; see [index identity](docs/settings.md#semantic-model-and-index-identity).

Only enabled sources are searched. Newer registrations win name collisions by default. Callers can pass an ordered list of source IDs to choose which sources to search and their priority. The agent decides when to search and the host controls skill loading and whether to enable AI ranking.

## Limits

Capalith does not install itself into an agent host. It catalogs, ranks and retrieves skills; it does not install, activate, execute, change, synchronize, sign, or publish them. The current release has no background service, user interface, general-purpose graph API or built-in host credential adapter. Git sources do not support embedded credentials, SSH, proxies, custom certificates, submodules, or LFS.

Dependency, model, and license records are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [DEPENDENCIES.json](DEPENDENCIES.json).

## Contributing, bugs and security

- A bug or an idea: [open an issue](https://github.com/Kayhusk/capalith/issues/new/choose); the forms ask for what we need.
- A change: read [CONTRIBUTING.md](CONTRIBUTING.md) first; it has the setup and the exact test command.
- A security problem: don't open an issue; follow [SECURITY.md](SECURITY.md).
- Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).

## License

Capalith is available under the [MIT License](LICENSE). Copyright 2026 Edward Bowie and Capalith contributors.
