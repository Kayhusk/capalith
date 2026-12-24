# User settings

Capalith works without a settings file. Its defaults live in [settings-defaults.json](../capalith/settings-defaults.json), with optional AI ranking defaults in [ranking-policy.json](../capalith/ranking-policy.json).

For an override, create `$XDG_CONFIG_HOME/capalith/settings.toml`, or `~/.config/capalith/settings.toml` when `XDG_CONFIG_HOME` is unset. Use an absolute `CAPALITH_CONFIG` path to select another file; `capalith --config PATH` and `capalith-mcp --config PATH` select that same file. On Linux and macOS, the file and its containing directory must belong to the current user and have no group or world write permission. Windows checks the owner and DACL instead, as described under [directory trust](#catalog-directory-trust). The file must be regular, have one hard link, and be at most 64 KiB. Symlinks and Windows reparse points are refused. Capalith reads this file and never writes it.

On Linux and macOS, a command that finds the settings folder or file open to your group or to others answers `settings_untrusted: directory: <folder> can be written by group or others. Fix: chmod go-w <folder>` (for the file, `chmod go-w <file>`). Run the `chmod` it names (the path in the command is shell-quoted, so a name with spaces or quotes can be pasted as it is); some systems create new folders group-writable. Windows refusals report unsafe ownership or access-control grants without suggesting `chmod`. Control characters in a path are shown as code points in every message, and a path that holds any gets no command at all: the message says to rename it and repeat. A settings folder that exists is checked even when it holds no file. A link, a file with another owner or more than one hard link, or an unreadable path gets a message that says why and names no `chmod`.

```toml
version = 1

[search]
default_limit = 4

[search.weights]
path = 3.0
body = 1.0

[semantic.projection]
body_chars = 128
```

Only supplied keys replace defaults; lists replace the whole list. Unknown keys, wrong types and invalid core values produce `settings_error`; unsafe files produce `settings_untrusted`. Errors do not echo values. The CLI exits 2 for invalid core settings; the hook-oriented `suggest` command instead exits zero with a diagnostic and no suggestion. MCP tools return an error rather than searching with a partial configuration. An explicitly selected missing file is an error; an absent default file uses packaged defaults.

Project files, skill contents and tool-call arguments cannot set configuration. Existing call arguments such as `limit` and source selection keep their documented meaning. A configuration snapshot lasts for one search, traversal or indexing operation, so an edit during indexing applies to the next operation.

## Search and traversal

| Table | Keys | Meaning |
| --- | --- | --- |
| `search` | `default_limit`, `max_limit` | Positive page sizes; the default cannot exceed the maximum. An explicit call limit overrides the default. |
| `search` | `lexical_candidates`, `rrf_k`, `excerpt_chars` | `lexical_candidates` is kept for compatibility and has no effect: the word search reads every match once (the value must still be a positive number). `rrf_k` is the reciprocal-rank constant and `excerpt_chars` the excerpt length; both must be positive. |
| `search` | `minimum_similarity` | Semantic gate from 0 to 1; exact skill names retain their bypass. This is not an overall no-answer threshold. |
| `search` | `stopwords`, `operator` | A list of individual words to omit from queries, and `OR` or `AND` between the remaining words. |
| `search` | `metadata_first` | Default `true`: add a weighted name/description BM25 contribution to resource BM25. This is a soft boost, not a categorical metadata priority. Set `false` for resource-only lexical order. Exact-name precedence and semantic fusion still apply. |
| `search` | `metadata_ties` | Default `true`: with `metadata_first`, exactly equal fused scores within the same source priority prefer the metadata lexical rank before alphabetical order. A candidate without a lexical rank comes last in that tie. Higher fused scores, exact names and source priority retain precedence. `false` restores the previous tie order. This setting participates in pagination view identity; changing it invalidates earlier continuations. |
| `search.weights` | `metadata`, `name`, `description`, `path`, `body` | Nonnegative BM25 weights. `metadata` scales the overall metadata contribution (default `1.0`); zero removes that contribution. `name` and `description` weight fields in the scoped temporary metadata index (defaults `3.0` and `1.0`); `path` and `body` weight the resource index. Metadata uses native Porter stemming over Unicode61, and its query omits `answer.hide_words` as well as `search.stopwords`. The semantic query is unchanged. These scores are ordering evidence, not probabilities. |
| `search.fusion_weights` | `lexical`, `semantic` | Nonnegative reciprocal-rank contribution weights; at least one must be positive. |
| `search` | `cached_catalogs`, `cache_max_bytes` | Bounds on retained prepared catalogs and their estimated Python/vector bytes. Set either to zero to disable retention. This does not limit total process RSS or SQLite's own temporary storage. |
| `traversal` | `default_limit`, `max_limit`, `max_depth` | Positive default/maximum page sizes and maximum graph depth. |

Warm search reuses catalog lookups and a local vector matrix. Every search still securely opens and checks the catalog identity. A replaced file, another connection's commit, a source-scope change or a relevant configuration change invalidates preparation. The cache keeps no read transaction between calls; the next query observes a committed refresh. It does not rescan source files or create a background worker; the only timer is the one that drops the search model when it has been idle (see [Releasing the search model when idle](#releasing-the-search-model-when-idle)). A new process or evicted catalog pays preparation cost again.

Metadata ranking uses SQLite temporary storage on the same prepared connection,
with the selected sources and name precedence already applied. The metadata
index does not change the catalog format or require reindexing. Resource-only
matches can outrank metadata matches and remain available on later pages.
A generic description match can still be wrong; this ordering is not confirmation. Upgrade every reader of shared
settings before using the new keys; earlier versions reject them.

## Semantic model and index identity

`semantic.enabled` controls local semantic search. `threads` and `batch_size` must be positive. `semantic.projection.body_chars` chooses how much body text joins the name and description; its default is now 2048 characters, previously 64. `projection.version` is a positive projection revision. Development comparisons for the expanded projection used BGE only; alternate profiles inherit this setting and have not been measured with it. An explicit `body_chars = 64` selects the previous projection.

`semantic.download_bytes` is the size `capalith-model provision` shows before it downloads (a whole number of bytes: about 67 MB for the default model; a profile sets it, and 0 shows "an unknown size"). `semantic.model` accepts `id`, `artifact`, `revision`, positive `dimensions`, an absolute `dir` (or empty for the standard cache), and a `files` table mapping model-relative paths to SHA-256 hashes. Choose a model supported by the installed embedding library and provide its complete matching file/hash inventory. Hashes remain mandatory. Changing a model does not download it during search: use `capalith-model provision`, then `capalith-model verify` in the server's environment.

Model content and projection settings determine the vector fingerprint. Moving the same files to another directory does not change it. The expanded default projection has a different fingerprint from existing 64-character indexes, so upgrading requires one refresh before semantic ranking resumes. Internal `compatibility` metadata preserves the older identity and is not a user setting. Search never mixes vectors from different fingerprints. While semantic search is on and a file of its model is missing, search reports `semantic.status = "unavailable"`, `reason = "model_not_installed"` and `action = "capalith-model provision"`, whatever the state of the index. Otherwise an incomplete or mismatched index reports `semantic.status = "stale"` and `action = "index_skills"`. Lexical retrieval continues in both cases. Refresh with `index_skills`, or scan registered sources in CLI mode. Default-mode first preparation may index automatically; an explicit `--db` MCP connection stays read-only and must be refreshed by its owner. Suggestions do not rebuild an index.

After successful embedding, `storage.keep_old_vectors = false` removes old model vectors for refreshed artifacts. Set it to true to retain them. Source files and artifact history are unaffected. An unavailable local model leaves lexical search available and reports its fallback.

## Releasing the search model when idle

`semantic.idle_release_seconds` is how long a server waits after its last use of the search model before it drops the model from memory. The default is `300` (five minutes); `0` keeps the model for as long as the process runs. Any number from 0 to 86,400 is valid, whole or with a fraction; anything else is a `settings_error`. Once the model is dropped, the memory it held is handed back to the operating system where the platform's C library allows it (glibc, so Linux; elsewhere the model is still dropped and the system may get back less). The next search loads the model again from the files already on disk (nothing is downloaded) and answers as before: the vectors are the same, and a release never takes the model from a call that is using it. The setting is not part of the index fingerprint, so changing it re-indexes nothing; a change takes effect with the next search.

What we measured, in plain words. One machine, Linux, real MCP servers, the setting at 3 seconds; memory is proportional set size (PSS) in MiB, summed over the servers. On a 174-skill catalog, eight runs with one server (on two builds of the idle release) went from 238 to 246 MiB before the release to 129 to 161 MiB after it, and one run with five servers from 1,038 to 539 MiB. The first search after a release took about 0.14 to 0.16 s in those eight runs, against about 0.04 s for a warm search. On a catalog of 100,125 skills (mostly synthetic filler), one run with one server went from 844 to 729 MiB and one with five servers from 4,087 to 3,512 MiB, and the first search after the release took 0.30 s. The saving varies from run to run; what is given back is the model's share of a server, so a large catalog saves a smaller part of the total. Not measured: macOS, more than five servers, a long-running real server, and a host under other load.

## Choosing the embedding model

`semantic.profile` selects a packaged model: `bge-small-en-v1.5` (the default, the model in the packaged defaults) or `arctic-embed-s` (`snowflake/snowflake-arctic-embed-s`, Apache-2.0, 130 MB, 384 dimensions, pinned by revision and file hashes in `capalith/model-profiles.json`). A profile replaces the model identity, semantic gate (`search.minimum_similarity`, which is 0 for `arctic-embed-s`: the 0.66 gate belongs to bge-small) and free confidence gate (`answer.good_from`, left off for Arctic); your own model, search and answer overrides still win. Run `capalith-model provision` after choosing it; files are checked against the pinned hashes like the default model's. Changing the model changes the index fingerprint: searches report `semantic: stale` and fall back to words until `index_skills` re-embeds the catalog.

**Free refusal uses meaning and declared evidence together.** With
`answer.refuse_unsupported` enabled, a query with enough useful terms and an
observed `semantic.status = no_match` with a best similarity value says `no_match`
when the nearest skill has fewer
than `answer.refusal_min_terms` useful query terms in its name or description.
The query itself must contain at least that many useful terms; short keyword
lookups remain uncertain lexical results. Strong declared evidence keeps a below-gate lexical match available. Unavailable
or stale semantic results cannot establish this refusal. The semantic gate is
the selected model profile's `search.minimum_similarity`; this adds no second
hidden cosine threshold. This rule is off by default; opt in with
`refuse_unsupported = true` under `[answer]`.
This is a relevance heuristic, not proof that the catalog contains no suitable
skill, and it does not change retrieval order or raw nearest-match evidence.

**An explicit model-only floor remains available.** For example, select
`arctic-embed-s` under `[semantic]`, provision it, and set `refuse_below = 0.768`
under `[answer]`. That owner-selected absolute floor still applies even with
strong lexical evidence. Exact names and accepted AI results retain precedence.

What we measured, in plain words, as totals. On our test tasks (87 tasks we wrote for one 174-skill catalog; development data, not a promise for your skills) this setting refused 21 of the 31 tasks that have no skill and wrongly refused 2 of the 56 tasks that do. It refused 13 of 15 far-off tasks (tasks nowhere near any skill) but only 4 of 12 near misses (tasks that sound close to a skill but have none). On a small separate set of tasks we had not looked at while tuning it, the same rule refused 3 of 7 tasks with no skill and wrongly refused 2 of 28 others. That set is small; read it as a check, not a measurement. So expect a clear "no" for far-off tasks and often a `possible` or `weak` answer for near misses.

The number 0.768 belongs to that model and catalog. Those historical measurements
evaluate the model-only floor, not the newer combined evidence rule. The earlier
bge-small model-only rule refused 12 of 31 no-skill tasks and 1 of 12 near misses;
that does not calibrate the current rule either. Test the selected model and
catalog on your own tasks. The absolute `refuse_below` floor remains off by
default, as is combined `refuse_unsupported`.

## The agent's answer

| Table | Keys | Meaning |
| --- | --- | --- |
| `answer` | `detail` | `short` (default) or `full`. MCP `discover` returns the short answer; `full` returns the complete record, as before. A call's `detail` argument overrides it. The CLI always returns the complete record. |
| `answer` | `default_limit` | How many skills the short answer lists when the call gives no `limit` (default 3, at least 1). The smaller of this and `search.default_limit` applies; a call's `limit` and the full record keep their own page size. |
| `answer` | `summary_chars`, `max_chars` | The longest summary per skill (at least 20) and the character budget for the whole text (0 turns it off). Over the budget the text gives up, in order: summary length (to 50 characters), summaries, the `instead` and `related` lines and redirect extras, then long paths (said as "path too long", never cut), then the end of the list ("N more in the structured result"). The first line, the `more` line and the last lines about a missing search model or a skipped skill count in the budget but always stay. The structured record always holds every skill and the full paths. |
| `answer` | `skipped_path_chars` | The longest path in the line about a skill or folder left out while indexing (default `120`, at least 20). A longer one is cut in the middle; `config_show` keeps it whole. |
| `answer` | `max_matched_words`, `hide_words` | How many useful matched words to show per skill, and the configured hidden words. Hidden words do not count as confidence evidence in either names or descriptions. Emptying the list still leaves the token-shape and description-frequency rules below. |
| `answer` | `min_word_length` | Positive integer, default `2`. Shorter terms do not count as evidence or appear as shared words in the short explanation. A useful term must also contain a letter, so numeric-only tokens never count. Raw query terms and full match evidence are retained. Exact-name status is checked first and bypasses these filters. |
| `answer` | `max_description_frequency`, `common_description_min_skills` | Maximum useful description frequency, default `0.05`, from 0 to 1; and the minimum number of distinct skills containing the word before it can be common, default `3`. A word appearing in at least that many descriptions and more than that fraction of the searched distinct skills is excluded from confidence and short shared-word explanations, including name hits. Statistics respect source scope and precedence; duplicate copies of one name count once. Full discovery records expose the query's counts under `lexical.description_count` and `lexical.description_frequency`. |
| `answer` | `good_min_terms` | Positive integer, default `2`. A free `good` answer needs at least this many distinct useful terms across the first skill's name and description, as well as `good_from`'s meaning threshold. One useful topic word can support `possible` without confirming a task. |
| `answer.signals` | `weak_meaning_body`, `weak_meaning_common`, `weak_meaning`, `weak_body`, `weak_common` | The reason the `weak` line gives (it fills `{signal}` in `answer.messages.weak`): close in meaning with your words only in the body or file names; close in meaning and only common words shared; close in meaning and no word shared; your words only in the body or file names; only common words shared. Plain sentences: no braces. |
| `answer` | `close_margin` | With no query word in the first result's name or description, two results are `close` when their semantic scores differ, either way, by no more than this (0 to 1). |
| `answer` | `ai_good_from` | From 0 to 1, default `0.9`. AI results read `good` only when the first skill's broad-comparison probability and the verification's probability that some skill fits (`1 - none_probability`) both meet this threshold, with no near tie. This changes the status, never order or abstention. |
| `answer` | `ai_close_margin` | From 0 to 1, default `0.1`. AI results read `close` when the first two returned skills' broad-comparison probabilities differ by at most this. This check precedes `ai_good_from`. It is independent of the free search's semantic `close_margin`. |
| `answer` | `redirects`, `max_redirects` | A skill whose description says "for X use Y" lists Y after the page when X shares a word with the task; at most `max_redirects` such skills. |
| `answer` | `max_redirect_lookups` | How many different names from such sentences one search looks up in the catalog, over all skills on the page together (default `5`; `0` looks up none). Each lookup takes about as long as a search. The skills on the page take turns, one name each, and names after the limit are left out of the answer. A skill already on the page needs no lookup, and text that cannot be a skill name, such as one longer than 64 characters, is never looked up. |
| `answer` | `refuse_below` | A number from 0 to 1, default `0.0` (off). When above 0, a free search whose best meaning score over all searched skills is below it says `no_match`, with the nearest skills named as near misses. The value belongs to the embedding model: see `semantic.profile`. An exact name match is never refused. |
| `answer` | `refuse_unsupported`, `refusal_min_terms` | Combined refusal, off by default (opt in with `refuse_unsupported = true`), and a positive useful-term threshold (see [packaged defaults](../capalith/settings-defaults.json)). A sufficiently detailed query (at least that many useful terms) with an observed semantic miss and fewer than that many distinct useful terms in the nearest name/description says `no_match`. Token-shape, hidden-word and scoped-frequency rules qualify terms. Short keyword queries and strong declared evidence preserve lexical results below the gate. No observed semantic miss means this rule does not refuse. |
| `answer` | `good_from` | A number from 0 to 1. The default BGE model enables it at `0.70`; the Arctic profile leaves it at `0.0` (off) until calibrated. A first result with enough useful name/description terms (`good_min_terms`) and a meaning score at or above the enabled threshold reads `good`. This also enables its task-start hint. An explicit user value wins over the profile; `0` restores uncertain free answers and silences those hints. The value belongs to the embedding model and catalog: see `semantic.profile`. Earlier one-word measurements do not calibrate this stricter rule. |
| `answer.messages` | `exact`, `good`, `possible`, `close`, `weak`, `no_match`, `no_match_nearest` | The sentence after each status. Only `{name}`, `{nearest}`, `{signal}` (the reason the rule gave), `{sent}` and `{total}` may appear in them. `no_match_nearest` replaces `no_match` when AI ranking was shown only the nearest skills (`ranking.roster.sent` is below `total`): "None of the {sent} nearest skills fits this task. Carry on without one." |

The status comes from `judge` in `capalith/answer.py`. It checks an empty result, then an exact name, then the AI signals, then the free search's rules. `exact` means the name equals the query, not a relevance guarantee. An AI abstention stays `no_match`. An accepted AI result reads `close`, `good` or `possible` from the two settings above. Missing probabilities read `possible`. The local `answer.refuse_below` gate never overrules an accepted AI result.

Upgrade all readers of a shared settings file before overriding the new refusal
keys; earlier versions reject unknown keys. `refuse_unsupported` does not affect
an explicitly configured `refuse_below` floor.

Local model scores can differ slightly between processes: two observed scores for the same case were 0.753201048 and 0.753221436. A configured local threshold between them can change a status or whether suggest prints. Rounding or adding a hidden margin would move that boundary, not make every threshold stable, so Capalith preserves the configured rule and raw ranking evidence. Free confidence is now enabled for BGE, so scores near its threshold can change status or hint emission across processes. Exact-name status ignores it, and an unchanged accepted cached AI view uses its AI probabilities rather than the local score. Refusal and close/good thresholds have boundary sensitivity; cross-process local decisions at those boundaries are not promised identical.

On the free path, `good` requires `answer.good_from`, a meaning score at or above it, and `answer.good_min_terms` useful query terms in the name or description. Token shape, `answer.hide_words` and scoped description frequency qualify those terms equally for both fields. After refusal checks, some useful evidence but insufficient count or meaning confidence reads `possible`. Without that evidence, a meaning or body-only match reads `weak`, or `close` if the first two semantic scores are within `close_margin`. Raw retrieval counts and ranking order are unchanged by answer judgment. `no_match` means nothing matched, the best meaning score is below an enabled `answer.refuse_below`, or an observed semantic miss lacks the declared evidence required by `refuse_unsupported`. These rules do not overrule exact names or accepted AI judgments, and are not a detector of task intent.

Evidence settings are user-owned configuration. Upgrade every reader of a shared settings file before overriding newer keys; earlier versions reject unknown keys. With no overrides the packaged defaults and selected model profile apply. The BGE confidence threshold is a development policy subject to held-out evaluation, not a precision guarantee for a different catalog.

AI probabilities can be wrong. The defaults were selected on the same 61 development cases used to score them, so they may overfit. Replaying saved signals reduced wrong first choices tagged `good` from 16 to 2, while 19 of 42 right first choices retained `good`. Both remaining wrong choices had strong model signals and were in the four separately labelled close cases. This is development evidence, not independent acceptance or a guarantee; ranking order and refusals did not change.

The path after `read:` is the real path of `SKILL.md`, shown only while it is a file inside its own source folder; otherwise, and when the path holds a control or direction character, the answer gives the `inspect` call instead. Control characters in names, summaries and relationships are shown as code points in the text; the structured record keeps the raw values.

## Optional AI ranking and existing environment variables

The user file's `[ranking]` table can override `model`, `enable_env`, `key_env`, `transport`, `endpoint`, `cache_dir`, `timeout_seconds`, `shortlist`, `wide_candidates`, `body_excerpt_chars`, `none_threshold`, `cache_views` and `cache_max_age_seconds`. `[ranking.instructions]` accepts `wide`, `verify` and `none_description`. `cache_dir` must be absolute; numeric values must be positive, counts integral, and the timeout and none threshold must remain within the limits in the ranking policy. Unknown ranking keys fail at settings load, even when ranking is off. Invalid optional ranking values report `ranking.reason = "configuration_error"` and retain the free path. Safety caps remain the packaged contract. Settings alone do not enable paid ranking.

`ranking.endpoint` comes only from the trusted user file, never from project files, the ranking pointer, search input or environment proxy settings. It must be HTTPS, with a hostname and valid port, without user information, query parameters or fragments. There are no redirects or automatic retries. Configure an endpoint only when you trust it to receive the selected key, queries and skill excerpts. `ranking.key_env` names the secret environment variable; its value is never a file setting. Existing managed transports retain their own controls.

## Task-arrival suggestions

These settings apply only to `capalith suggest`, not ordinary CLI or MCP searches. Defaults live in the packaged [settings-defaults.json](../capalith/settings-defaults.json). Upgrade every process sharing a settings file before adding `[suggestion]`: versions before 0.2.3 reject this table. Remove it before downgrading.

| Key | Meaning |
| --- | --- |
| `suggestion.allow_paid` | Off by default. Reuse a valid AI view or fall back to free search, without calling a provider. Turning this on permits the already configured ranking route to make new requests; it does not configure a transport, credential, spending cap or ledger. |
| `suggestion.operational_patterns` | Trusted regular expressions matched at the beginning of the extracted task body or queue summary before opening the catalog or model. Packaged patterns skip queue-handoff/watchdog routing notices without a task summary, explicit information-only continuity notices and standalone no-action messages. Review prose goes through ordinary search, including any following task; the closed-review pattern has been removed. Lists replace defaults; `[]` disables pattern filtering, while structural envelope extraction still applies. Invalid patterns produce a redacted settings diagnostic. Matching runs inside the existing bounded worker. |
| `suggestion.timeout_seconds` | Positive finite operation budget from worker startup through search and worker exit. The ranking deadline leaves its existing accounting grace inside this budget; local retrieval and cache access also consume it. Imports, settings parsing and reading standard input happen before the budget starts; set a whole-command timeout in the host. |
| `suggestion.max_input_bytes` | Positive UTF-8 byte limit for task or hook input. The reader accepts at most this many plus one characters before measuring bytes, so reading itself is bounded; an oversized input is silent. |
| `suggestion.max_output_bytes` | Positive byte cap on the worker's JSON response. Overflow discards the whole response. The final text adds a fixed untrusted-content label and a newline. |

Only `exact` or `good` answers produce context. The existing answer limits and status thresholds apply; unranked redirect additions are omitted. The command opens an existing catalog read-only and never prepares one. On handled errors it emits a diagnostic to standard error, no context, and exits zero. Input schema, host responsibilities and paid-timeout limits are in the [README](../README.md#optional-task-arrival-suggestions-023).

Suggestions unwrap only one complete outer `From`/`To`/`Sent` envelope
followed by `---`, optionally preceded by an urgency marker. A final `---` plus
one routing reply or router attribution line is removed. A native
`Queue handoff: qitem-... - check your queue. Summary: ...` supplies its summary
as the task. Both notice patterns and suggestion search use this payload, so
headers, routing row IDs and reply commands supply no match evidence. Ordinary
CLI/MCP discovery is unchanged. Embedded examples or a real work request ahead of a
quoted envelope do not become routing notices. This conservative filter is not
a general detector of task intent: messages outside these patterns still use
ordinary confidence judgment. A skipped notice emits no hint, catalog diagnostic,
search usage event or generated-suggestion receipt. Upgrade shared readers before
adding `operational_patterns`; older versions reject the key.

Enable arrival hooks only when the host filters pure notices, including bare
short replies, before calling Capalith. Skip "Blocker resolved; check your queue." and pass "Design a database
migration and verify rollback." A wrap-up or coordination notice can itself
match a workflow skill: body extraction removes routing evidence but does not
decide whether the body is a new task. The host owns that decision.

The optional usage log records completed suggestion searches as tool `suggest`. That means a search completed; it does not attest that a host showed a suggestion, that an agent opened a skill or that a review found it useful. A killed worker can leave no search record.

Suggestion diagnostics name their fixed stage without echoing arbitrary exception values: `suggestion_catalog_unavailable`, `suggestion_timeout`, `suggestion_output_limit`, `suggestion_invalid_task`, `suggestion_invalid_input`, `suggestion_invalid_response`, `suggestion_settings_error`, `suggestion_worker_failed` or `suggestion_worker_unavailable`. Known directory-trust refusals additionally expose the escaped owner-selected folder and safe repair advice, even when no hint is shown. Parent-side trusted settings errors keep their existing settings diagnostic. Every handled failure still exits zero with no partial hint. If a generated outcome observation cannot be saved, `suggestion_observation_unrecorded: 1` reports the per-invocation count on stderr while preserving the hint. It is not a persistent drop total or weekly adoption evidence.

## A local usage log (off by default)

`usage.enabled = true` makes Capalith add one line per search to a file on your own machine, so you can see how it is used. Nothing is sent anywhere. It is off by default, and only your own settings file can turn it on (a project file or a tool call cannot).

**Upgrading and going back.** Turn the log on only after every Capalith server that reads that settings file runs 0.2.2 or newer, and turn it off (remove the `[usage]` table) before you go back to 0.2.1. A 0.2.1 server rejects the table: every search it answers, a server already running included, fails with `settings_error: unknown key usage` from its next call on (it reads the file on every call), and a new 0.2.1 server on the file exits at start when it has `--source`, and otherwise starts but answers every call with that error. Removing the table fixes it with no restart. In released 0.2.2, an explicit-source server reports invalid settings and exits at startup. In 0.2.3 it connects before preparation and returns the settings error on the first catalog call; correct it and reconnect to retry. Automatic-source servers report invalid settings on each call.

| Key | Default | Meaning |
|---|---|---|
| `usage.enabled` | `false` | write the log |
| `usage.max_event_bytes` | see packaged defaults | positive input and line bound for the optional versioned outcome events; upgrade all settings readers before adding this new override |
| `usage.dir` | empty | an absolute folder for it; empty means `$XDG_DATA_HOME/capalith/usage` (`~/.local/share/capalith/usage` when unset) |
| `usage.retention_days` | `30` | lines older than this many days are removed the next time a line is written (1 to 3650) |
| `usage.skill_names` | `false` | also write the names of the first three results (each name cut to letters, digits, `.`, `_` and `-`) |

Each line (in `usage.jsonl`) holds: the time in UTC to the second; the tool (`discover` for the MCP server, `cli` for ordinary command-line search, `suggest` for task-arrival search); the ranking path (`ai` or `free`, `none` when the call failed) and its reason code; how many results; the status word (`exact`, `good`, `possible`, `weak`, `close`, `no_match`, or `error`); the duration in milliseconds; the error code or `none`; and a random id of this install (kept in `install-id` in the same folder). It never holds your query, a skill's text, a path, your user name or your host name, and it holds a skill's name only when you set `usage.skill_names`. Values come from fixed lists or lowercase codes; anything else is written as `other`.

The folder is owner-only (folder mode 0700, files 0600, no symbolic link followed). If the folder is not yours or is open to your group or to others, nothing is written. Logging never fails a search and never waits for one: every lock is non-blocking, so while another program is trimming old lines a new line is dropped, not waited for, and a write that fails is dropped too. Each dropped line is counted, and `config_show` shows the count as `usage.write_failures` while the log is on.

`capalith usage` prints one line per day from the log and nothing else: searches, how many used AI ranking, how many were free (by reason), errors, and the median and 95th percentile duration. `capalith usage --json` prints the same as JSON. It needs no catalog (`--config PATH` selects a settings file). Versioned outcome rows are excluded from these search counts. The `usage record`, `usage task TOKEN` and `usage weekly` operations, available since 0.2.3, use the same private log; their [separate lifecycle contract](outcomes.md) defines explicit receipts, opaque correlation, owner attestations and the observed-task denominator. A generated suggestion is never inferred to have been shown, opened or reviewed.

What we measured. One machine (shared and busy: load average 5 to 14), Linux, the program pinned to six cores, a 174-skill catalog, three runs of 400 searches each, timing the logging call that follows each search: median 0.18 ms and 95th percentile 0.21 ms, against a search median of 65 ms (about 0.3 percent). A single call occasionally took much longer on this busy machine (13 to 234 ms in about 1 in 1,000 calls, in 2,000-call runs; the first version of the log, without the folder checks, showed the same kind of outliers); we did not find their cause (the machine's load or a slow disk write are the likely ones). Not measured: another machine, a very large log, many servers writing the same folder at the same moment, macOS, or a network file system.

## Sources, storage and Git

During first catalog preparation, `config_show` reports `catalog.state = "preparing"` without waiting or opening an unfinished snapshot. Source inventory is unavailable in that preview. Generic `catalog_setup_failed` errors name source/Git/storage checks without exposing exception values. Explicit-source preparation is retained across normal MCP cancellation; an interrupted hard task wait is cached as `catalog_setup_cancelled` and needs reconnecting, not an automatic retry. Automatic mode still permits the owner's explicit `index_skills` recovery.

`sources.hosts` has entries for `claude`, `codex` and `hermes`. Each accepts `home_env` (an environment-variable name, or empty to disable that lookup), `home_default` (an absolute or `~` path), `user_dirs` (relative to that host home) and `project_dirs` (relative to each task workspace). Directory lists replace their defaults. Relative directory entries cannot escape with `..`. Claude and Codex project folders are checked from the workspace up to its Git root; Hermes project folders are checked at that root, as before. With no Git root, only the current workspace is checked, and Hermes project folders are omitted.

`sources.shared_user_dirs` lists absolute or `~` folders shared by hosts; `shared_project_dirs` lists workspace-relative shared folders. Both replace their defaults, so an empty list disables them. `sources.workspace_env` chooses the existing workspace environment variable; explicit connection/call context still takes precedence. `sources.extra` lists additional absolute or `~` folders after host locations. Missing extra folders fail setup rather than silently narrowing the catalog. `sources.hermes_config_max_bytes` is a positive bound on reading the current Hermes profile's skill-location configuration.

Default source priority is unchanged: shared and host workspace folders, shared user folders, legacy Codex user skills, Claude user skills, current Hermes profile skills and configured profile folders, then extras. Connection `--extra-source` overrides the file's extras; a permitted call's `extra_source_paths` replaces the current additions, `[]` clears them, and omission retains that selection. Changes to user source settings or storage location invalidate automatic selection and discard remembered call-selected roots. Explicit `--db` connections retain their selected database.

`storage.data_dir` is the catalog directory itself, with no suffix appended. Empty means `$XDG_DATA_HOME/capalith/catalogs`, falling back to `~/.local/share/capalith/catalogs`; a nonempty absolute or `~` path overrides that default. The three folder settings (`storage.data_dir`, `semantic.model.dir`, `ranking.cache_dir`) share one path-syntax rule: the path must be absolute (after `~`), must not contain a `..` step, must not hold a NUL byte, and `~user` must name a known user; otherwise the file is refused with `settings_error` naming the setting. Catalog and ranking-cache directory trust is checked when storage is opened (below), rather than while parsing settings; model-directory policy is unchanged. `--db` overrides automatic storage; the [CLI path rules](../README.md#advanced-manage-a-catalog-through-the-cli) apply. `storage.busy_timeout_seconds` applies to fresh and retained SQLite connections; it is nonnegative and must fit SQLite's signed 32-bit millisecond range. It does not set a search deadline. Model storage remains `semantic.model.dir` with `CAPALITH_SEMANTIC_MODEL` taking precedence. Choose `storage.keep_old_vectors = true` when clients using different semantic models intentionally share a catalog, to preserve each other's vectors.

`git.timeout_seconds` and `git.fetch_timeout_seconds` are positive finite durations for each native Git step and fetch respectively. Protocol restrictions, disabled hooks and credential helpers, file safety checks and catalog identity remain fixed contracts.

### Catalog directory trust

On Linux and macOS, the immediate directory containing a catalog or ranking cache must belong to the caller's effective user or root and have no other-user write bit. A group-write bit is allowed only on a caller-owned, non-root directory whose gid is the caller's effective primary gid and account primary gid, whose group name equals the account name, and whose group and user databases show no other supplementary or primary member. If the lookup fails or does not establish that private group, group write is refused. Membership is checked when opening, not cached. Root-owned directories must have neither group nor other write bits.

Capalith checks the opened directory descriptor before database access, before creating a catalog preparation lock, and during the existing post-open identity check. POSIX settings share the base helper but keep their stricter rule: only the caller owns the settings directory and no group or other writes are allowed. The catalog rule applies to automatic catalogs, `storage.data_dir` and explicit `--db` catalogs, including read-only opens; it also applies to `ranking.cache_dir` (and its managed-pointer override). Missing directories created by preparation use POSIX mode 0700 or a protected Windows DACL; existing permissions and ownership are never changed automatically. The table below describes the POSIX rule.

| Location | Before this change | Now |
| --- | --- | --- |
| Caller-owned directory, mode 0700 or 0755 | Allowed | Allowed |
| Caller-owned 0775/0770 directory with a verified user-private primary group | Allowed | Allowed; ordinary umask 002 projects keep working with that scheme |
| Directory writable by a shared/unknown group, or with any other-user write bit (for example 0702 or 0777) | Allowed when filesystem access permitted | Refused before database/lock access |
| Root-owned directory without group/other write bits | Allowed when filesystem access permitted | Allowed; administrator-installed read-only catalogs remain usable |
| Directory owned by another non-root user | Allowed when filesystem access permitted | Refused |
| Sticky shared directory used as the immediate catalog directory | Allowed when filesystem access permitted | Refused; sticky does not protect all catalog and journal names |
| Caller-owned 0700/0755 child beneath a sticky shared directory | Allowed | Allowed |
| Group-writable or foreign-owned ancestor above a trusted immediate directory | Allowed | Still allowed; owner/mode policy does not cover ancestors |

On Windows, Capalith checks the actual owner and DACL of the opened handle. Catalog and ranking-cache owners may be the current user, SYSTEM or Administrators. Settings and transport files and their directories must be owned by the current user or the process token's default owner, which can be Administrators for an elevated process. Write grants to other accounts, including inherit-only grants that could expose new SQLite journal or WAL files, unrestricted DACLs and unsupported access-control entries are refused. Private usage files also refuse other-account read grants. Creator-owner inheritance remains allowed because Windows substitutes the new child's creator, rather than another account. Owner Rights entries are accepted only after the actual owner passes the corresponding ownership check; the entry never makes a foreign owner trusted. New private files and directories grant the current user, SYSTEM and Administrators access without inheriting other grants. POSIX `chmod` is not a substitute for this Windows policy.

For a refused writable POSIX directory, remove its group/other write bits if you own it and no longer need shared writes, or select another protected directory. Do not change an administrator's or another user's folder. Refusals begin `catalog_directory_untrusted`, name the escaped directory, and give a shell-quoted `chmod go-w` command only when the caller owns the writable folder. A different POSIX owner, including root, instead gets advice to choose a caller-owned or protected root-owned folder with `--db` or the storage/cache setting. Windows refusals advise choosing an owned folder with a protected ACL. Paths with control/direction characters receive no command; rename them first. Filesystem permissions still determine actual read/write access; a trusted owner does not grant write access to its files.

The catalog or ranking-cache file itself, and any `-journal`, `-wal` or `-shm` file beside it, follow the same owner and write rule, and each must be a plain file. They are checked on every open, before SQLite reads them. Refusals begin `catalog_file_untrusted`, name the file and give a shell-quoted `chmod go-w` command when you own it. The command only closes the file to others from then on. If another account may have changed it, move the catalog and its journal files away and index again instead.

A refused ranking cache does not silently downgrade search: free results carry `ranking.reason = "cache_unavailable"` and an optional `ranking.warning` naming the folder and repair. CLI also prints it to stderr. Short MCP answers carry the warning in text and an optional `warning` field; the full record retains `ranking.warning`. The diagnostic is outside the optional answer character budget so its repair is never truncated. Suggestions print the warning to stderr even when no confident hint is emitted. No new provider call is made when the initial cache check refuses; if permissions change after a paid response, that response may already have incurred a charge before its cache write is refused.

Catalog and settings path components reject symbolic links and Windows reparse points, including directory junctions. Native Windows opens inspect the reparse entry itself; metadata checks use one opened handle, and held directory handles deny deletion or renaming. Explicit local source roots are also refused when they are links; source-location discovery can separately resolve selected host links to canonical roots before intake.

Ownership and write checks cover the immediate directory, not every ancestor. Use ancestors you trust. POSIX ancestors can still be renamed; the documented macOS path-open limits, same-user or privileged changes, and permission changes after validation remain outside the guarantees. Linux and macOS check uid, mode bits and available account/group records without separate POSIX ACL analysis. Windows checks local owner/DACL and handle behavior. Network filesystem trust is not established on any platform.

## Agent source selection

`security.allow_call_sources` defaults to `true`, preserving current behavior. Set it to `false` to ignore every source-selection argument in MCP calls: `source_paths`, `extra_source_paths`, `workspace` and `host_homes`. The server then uses user settings, process environment, server working directory and connection flags. Changing the switch clears earlier call-selected roots, so they cannot survive revocation. Other arguments such as query and limit still work, and unknown settings arguments are refused. This switch does not disable workspace folders that the trusted configuration itself selects; empty the appropriate project-directory lists to exclude them. `config_show` reports the switch under `security.allow_call_sources`. `ranking.endpoint` is checked when ranking runs, not when the file loads.

Existing process environment and flags retain precedence for their documented inputs:

| Input | Effect |
| --- | --- |
| `CAPALITH_SEMANTIC_MODEL` | Overrides `semantic.model.dir`. |
| `XDG_CACHE_HOME` | Base for default model and ranking cache directories. |
| `XDG_DATA_HOME` | Base for automatically selected catalog storage. |
| `CAPALITH_RANKING_CONFIG` | Existing trusted JSON transport pointer; its timeout, none threshold and cache directory override user ranking settings. |
| `CAPALITH_RANKING`, `TYPESAFE_API_KEY` | Existing built-in ranking opt-in and secret environment variable, unless their names are overridden in trusted ranking settings. |
| `--db`, source flags, host-home environment | Existing catalog and source-selection behavior; see the [README](../README.md). |

Keep secrets in the server's secret environment, never in TOML, JSON, skill text or search arguments. The managed ranking route retains its own credential and budget controls; see [ranking configuration](ranking.md).
