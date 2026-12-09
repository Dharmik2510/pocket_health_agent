# Runbook: run, debug, operate

## Run locally

```bash
make install && source .venv/bin/activate
cp .env.example .env            # DATABRICKS_TOKEN=... for the real model (never commit .env)
make temporal                   # terminal 1: Temporal dev server + search attributes (UI :8233)
prior-auth worker               # terminal 2
prior-auth ingest               # terminal 3
prior-auth board --watch        # terminal 4
```

No Temporal CLI? Install it with `brew install temporal` (macOS), or get a release from
github.com/temporalio/cli. Already running a server without our search attributes? Run
`prior-auth setup`, then re-ingest. Until then, workflows simply don't write them.

Start over: stop everything, then run `make reset` (it deletes `.runtime/`: the simulator DB, audit
log and Temporal dev DB).

Re-run the cases on a server you keep running (for example after adding the model key):

```bash
prior-auth reset --yes           # deletes all prior-auth workflows + local insurer/audit state
# restart `prior-auth worker` only if you changed .env
prior-auth ingest
```

A paused case reminds every `REVIEW_REMINDER_DAYS` simulated days and escalates after
`MAX_REVIEW_REMINDERS` reminders. The default of 1 x 30 gives a person about 5 real minutes at
`DAY_SECONDS=10`.

## Debugging a case

| Question | Command |
|---|---|
| Where is everything? | `prior-auth board` |
| Why is this case paused, and what can I do? | `prior-auth show ORD-2026-1008` |
| What did the agent read, call and decide? | `prior-auth trace ORD-2026-1008` (add `--markdown` for `reports/`) |
| Full internal state | `prior-auth dump-state ORD-2026-1008` |
| Every activity's input, output, attempts and error | Temporal UI, workflow `prior-auth-ORD-2026-1008` and its child `-agent-N` |
| Which cases are at risk? | Temporal UI query: `AtRisk = true AND ExecutionStatus = 'Running'` |
| Notifications | `prior-auth inbox` |

Reproduce a case without Temporal: `prior-auth simulate --offline`. It is the same engine and agent
loop, and the run is deterministic.

## Common situations

| Symptom | Likely cause | Action |
|---|---|---|
| Cases sit in `agent_review` and LLM activities keep retrying | Model endpoint is down or rate limited | Wait (backoff is automatic). If the key is expired the step fails fast and the case goes to `needs_human (system_error)`: fix the key, then `review --action resume` |
| `needs_human` with `system_error` | A step exhausted its retries | `show` gives the step and cause. Fix the cause, then `resume` (it retries that same step) |
| Many `RetryableError: 429` on the payer queue | Insurer rate limit | Expected. Lower `PAYER_MAX_PER_SECOND` if it persists |
| `reviewer_inconsistent` | The reviewer LLM's answer failed validation | Read the decision in `trace`. Then `record_manual_auth`, `close_denied` or `escalate` |
| Workflow task failures after a deploy | Non-deterministic change to workflow code | Roll back the workers. Use `workflow.patched()` / worker versioning for changes to in-flight logic |
| `ingest` says "case already closed" | An update for a finished case | A person decides. A closed case never reopens silently |

## Demo chaos (optional)

* `PAYER_CHAOS_FAILURE_RATE=0.3 prior-auth worker`: random 503s from the insurer. Watch the
  retries in the UI; cases still finish.
* Kill the worker (Ctrl-C) while a case is in `agent_review`, then start it again. The agent
  child workflow resumes at the next step with no repeated model calls.

## Tests

```bash
make test        # 41 tests, about 3 seconds, no network, no server
make lint
```

`tests/test_temporal_sandbox.py` runs both workflows inside Temporal's sandbox via the replayer.
It fails if the engine or agent loop uses wall clocks, randomness or I/O.
