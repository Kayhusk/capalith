# Local suggestion outcomes (unreleased)

The existing optional usage log can also hold versioned lifecycle observations. They stay in the same owner-only usage.jsonl, under the same usage.enabled opt-in, folder, nonblocking locks and retention. There is no service, network destination, watcher or shared client store. Daily search counts ignore lifecycle rows.

The producer owns the fact. The host records one task start for each actual task, including tasks with no hint; it records shown only after it added the hint to the agent's context, and opened only after it observed the particular skill being read. Capalith records suggested when it generates a confident hint, never shown/opened. The review owner records reviewed from the existing review artifact: verdict and whether this particular skill fit the work are separate attestations. A passed review alone never proves fit. These are claims by trusted local callers, not cryptographic role authentication; the filesystem owner is the access boundary.

## Correlation and public commands

The host chooses a random, opaque 32-lowercase-hex task_id once per task, keeps it through prompt retries and review, and uses another for a different task. Never encode task text, account/session names or secrets in identifiers. The task record supplies its original started_at in canonical UTC seconds; retries keep that time. It is the weekly cohort date, not the time a delayed review arrives.

Run capalith suggest with --task-id TOKEN to record a generated suggestion when logging is enabled. Plain/hook stdout stays the existing short text. capalith usage task TOKEN returns JSON containing that task's retained generated suggestions and their opaque skill references, for the host's own correlation. It does not read a catalog or task text. Only skills actually retained in the rendered list get references. A skill_ref hashes the existing artifact identity and content digest, binding the exact indexed bundle version without storing names or paths. A suggestion_id hashes the task token and immutable suggestion observation (status, ranked references and numeric confidence). Identical observation replays keep the same identity; a different result has another identity.

capalith usage record reads exactly one versioned JSON event on stdin. It returns JSON with recorded, event_id and reason. Disabled logging returns recorded false with reason disabled and exit zero. A failed/busy write returns recorded false, reason unavailable and exit one; no acknowledgement is assumed. Invalid input exits two with a fixed diagnostic, without echoing values or writing anything. This is an observation command, not a prompt hook; a host must not let its failure block a person's task. Append acknowledgement is best effort, not power-loss durability or an assertion the event's external action happened.

Every input requires v equal to integer 1, event and task_id, with exactly the fields below. Unknown versions, keys, wrong types and free text are rejected. The configured usage.max_event_bytes bounds input and on-disk rows.

| event | Producer | Additional required fields |
| --- | --- | --- |
| task | host | started_at, canonical YYYY-MM-DDTHH:MM:SSZ |
| shown | host | suggestion_id, 64 lowercase hex |
| opened | host | suggestion_id and skill_ref, each 64 lowercase hex |
| reviewed | review owner | suggestion_id, skill_ref, positive integer revision, verdict (pass or fail), fit (yes, no or unknown), candidate_sha (40 or 64 lowercase hex), review_sha (SHA-256 of the existing review artifact) |

The generated suggested event is internal; record rejects callers trying to forge that event type. It carries status (exact/good), path (ai/free), ordered skill references and numeric confidence (first-choice and verification-fit probabilities, local best similarity; null when absent). No query, prompt, skill text, path, session/account identifier or credential enters lifecycle rows. Skill hashes are pseudonymous correlation, not anonymization; keep the log private. The existing ranking cache can still contain raw queries under its own contract.

Revision is the review owner's monotonic work revision within this task, not arrival order. All reviews of one work revision refer to the same candidate. A later revision supersedes the earlier verdict for the weekly outcome, even when events arrive out of order. Contradictory attestations for the same skill/revision, or different candidates at the latest revision, are unknown; the report never chooses whichever line happened to arrive last. Record a correction as a higher revision tied to the correct existing proof. Host and reviewer wiring, task boundaries, revision assignment and proof hashing remain their owners' work.

The stored envelope adds the existing install id, observed time t and a content-derived event_id. Re-delivery can append another identical row; the report deduplicates by install and immutable event content, so concurrent retries cannot inflate counts. This keeps append cost constant without a second store or index. Only retained records can be joined. Drops, malformed lines, missing tasks, conflicting task start times and expired evidence remain visible as incomplete evidence, not reconstructed history. No automatic retry or guaranteed delivery queue is installed.

## The weekly number

capalith usage weekly --week YYYY-MM-DD prints the confirmed fitting-skill tasks divided by observed task starts; --json also gives stage counts and evidence-quality counters. The date must be a Monday; weeks start Monday in UTC. Without --week it uses the current UTC week. This reports the observed cohort, never all tasks across a team whose instrumentation is not proved complete.

A task counts in the numerator only with a retained task start in that week, a generated suggestion, host-attested shown and opened for its exact skill_ref, and the latest review revision explicitly saying pass and fit yes for that same task/suggestion/skill. Multiple hints, skills, retries and review rows still count at most one task. Unknown fit, failed or conflicting review, missing links or missing task starts never count as confirmed. Newer review revisions update the task's original week. With no observed tasks the rate is null, never zero percent. The report labels unknown outcomes and orphan/invalid/conflicting records; retention can make an old week incomplete.

The observations expose status, confidence, selected bundle and review evidence for later owner-led tuning. Nothing automatically trains ranking or changes a confidence threshold. Generated, shown and opened are not evidence of successful work by themselves. No real weekly number is claimed until the host and review owner are wired and their coverage is proved.
