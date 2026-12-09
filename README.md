# Prior authorization agent on Temporal

A durable prior-authorization system for an outpatient imaging group. It takes orders from the
EHR feed and drives every one to a final state: **authorized**, **not required**, **denied** or
**escalated**. One AI agent does the judgment, and code checks every claim before it reaches the insurer.

> Everything in `kit/` is synthetic (from the Build Night domain kit). No real patient data.

```
Temporal workflow  = the supervisor   (state machine, deadlines, retries, waits of days, human pauses)
One LLM agent      = the judgment     (reads the order and note, picks its own tool calls, writes the case)
Guardrails in code = the checker      (every quote verbatim, every number sourced, nothing sent unverified)
A person           = the exception    (missing evidence, no coverage, contested denials)
```

## Results on the kit

The five core orders end five different ways. Each outcome is checked in
`tests/test_end_to_end.py`:

| Order | Scan | What happens | Final state |
|---|---|---|---|
| ORD-2026-1001 | MRI lumbar spine | 8 weeks of physio documented, symptoms persist. The `order.updated` message moves the appointment time; it's applied, not worked twice. | **authorized** |
| ORD-2026-1003 | CT abdomen/pelvis | Northlake's table says no auth needed. Answered without calling the reviewer. | **not required** |
| ORD-2026-1005 | MRI brain | Headache alone, no red flags. The agent says *don't submit*; a person submits anyway; Northlake denies; the agent finds no grounds to contest. | **denied** |
| ORD-2026-1007 | MRI shoulder | Coverage ended 2026-11-30. Never reaches the insurer; paused for the front desk. | **escalated** |
| ORD-2026-1008 | Low-dose lung CT | Pack-years aren't stated as a number. Paused for a person, who adds an addendum. The agent re-checks and cites it, then it's approved. | **authorized** |

## Quick start

```bash
make install && source .venv/bin/activate     # Python 3.11+
cp .env.example .env                           # add DATABRICKS_TOKEN to use the real model

# Option A: no server needed. The whole kit runs in-process with virtual time (about 1 second).
prior-auth simulate                # real model if a key is set; add --offline for the stand-in
prior-auth trace ORD-2026-1008     # what the agent read, which tools it called, what it decided, why

# Option B: the real thing on Temporal (four terminals)
make temporal                      # 1. dev server + search attributes; UI at http://localhost:8233
prior-auth worker                  # 2. all worker pools
prior-auth ingest                  # 3. deliver the six feed messages
prior-auth board --watch           # 4. live operator board
```

With `DAY_SECONDS=10`, an insurer's "1 to 3 days" takes 10 to 30 seconds. When a case is
waiting for a person:

```bash
prior-auth show ORD-2026-1008      # the reason, and the actions allowed right now
prior-auth review ORD-2026-1008 --action resume --reviewer dharmik \
  --note "Called the provider's office" \
  --addendum "Telephone addendum from SYN-PROV-108's office: smoking history 40 pack-years. Quit in 2019."
prior-auth review ORD-2026-1007 --action escalate --reviewer dharmik --note "Front desk to call patient"
prior-auth review ORD-2026-1005 --action submit_anyway --reviewer dharmik --note "Provider insists"
```

To run it again: `prior-auth reset --yes`, then `prior-auth ingest`.

No key, or after the shared key expires? Set `LLM_PROVIDER=offline` and `REVIEWER_PROVIDER=offline`.
A deterministic stand-in then speaks the same tool protocol, so everything still runs. It's labelled
`offline-heuristic` in every trace.

## How it works

```mermaid
flowchart LR
    feed["EHR feed"] -->|"signal-with-start<br/>ID = prior-auth-ORDER"| wf
    subgraph temporal ["Temporal"]
      wf["PriorAuthWorkflow<br/>(state machine)"] -->|child| agent["AgentReviewWorkflow<br/>(agent loop)"]
    end
    agent -->|"each model call = activity"| llm["prior-auth-llm<br/>rate-limited"]
    agent -->|"each tool call = activity"| tools["prior-auth-tools"]
    wf -->|"verify, then submit / poll"| payer["prior-auth-payer-northlake<br/>30/min"]
    llm --> dbx["Databricks<br/>Claude Sonnet"]
    payer --> sim["Northlake simulator"] --> rev["northlake-reviewer"]
    ops["Ops CLI / console"] -->|"Update: review<br/>Query: status"| wf
```

The lifecycle, in short: received → coverage → auth rules → agent review → **verify** → submit →
await decision → authorized, or a pend/denial goes back to the agent. Any step can pause for a
person. The full state machine and its diagrams are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
Open [docs/temporal-workers.html](docs/temporal-workers.html) in a browser for an interactive walk-through
of how Temporal and the workers hand jobs to each other, [docs/flow.html](docs/flow.html) for the
animated order lifecycle, and [docs/flow-by-worker.html](docs/flow-by-worker.html) for the same route
drawn as swimlanes, one per place where code runs. [docs/sequence.html](docs/sequence.html) steps
through one order (ORD-2026-1008) as a sequence diagram, one arrow per job or result between the workers.

## Design in one page

| Concern | How |
|---|---|
| **Pattern** | The workflow (code) supervises, one agent does the reasoning, deterministic guardrails check. We didn't use an LLM supervisor with sub-agents: that costs more calls on a shared, rate-limited key, is harder to audit, and lets routing skip required steps. |
| **Agent autonomy** | It picks its own tool calls and order inside a step cap (`MAX_AGENT_STEPS`), then returns a structured assessment: route, each criterion met/not met with the quote, confidence. It is not a fixed pipeline around one LLM call. |
| **Agent can't act alone** | Read-only tools only. It cannot submit: it *proposes*, the workflow submits after guardrails pass. `ask_human` is always available. |
| **No invented facts** | Every statement must cite a document by ID, with a quote found word for word. Every number must appear in its quotes. A failure means redraft (max 2), then a person. |
| **Durability** | Each model call and tool call is its own activity, recorded in history. A worker dying mid-reasoning resumes at the next step with no repeated model calls. Submits carry idempotency keys. |
| **Waiting days** | Durable timers poll with backoff. A deadline (appointment minus 2 business days) flags at-risk cases. Continue-as-new keeps histories small. |
| **Rate limits** | Separate task queues for the LLM and for each insurer, with server-enforced, queue-wide limits. `Retry-After` is honoured. |
| **Duplicates** | Workflow ID = order ID. Signal-with-start delivers repeats to the running case, which de-duplicates by message ID and applies real updates. |
| **Human in the loop** | Paused cases wait on a condition. A reviewer's decision arrives as a Temporal **Update**, validated first: only the actions offered for that pause are accepted. The workflow resumes from that exact point. Pend and peer-to-peer clocks close the case as denied if nobody acts. Reminders escalate if nobody answers. |
| **More insurers** | One `PayerAdapter` per insurer plus its own task queue. Northlake's auth table is parsed from its guide; nothing Northlake-specific is in the core. |
| **Audit** | Temporal history, plus an append-only, idempotent audit log of every decision (actor, reason, evidence). `prior-auth trace` renders it. |
| **Security** | Optional AES-GCM payload codec, so Temporal never sees clinical text. The key is read from env, never from git. Notes are treated as untrusted input. Minimum data goes to the model. |
| **Visibility** | `board` / `show` / `inbox`, search attributes (`AuthState`, `AtRisk`, `AuthDeadline`), and optional Prometheus worker metrics. |

The full answers to the brief's 10 design questions are in [docs/DESIGN_DECISIONS.md](docs/DESIGN_DECISIONS.md).

## Repository map

```
src/prior_auth/
  domain/        pure data and rules: models, state machine, deadlines, validation   (no I/O)
  agent/         tools + approval tiers, prompt, model clients, guardrails, the agent loop
  payers/        PayerAdapter interface, registry, Northlake adapter, simulator, reviewer client
  kit/           reads the synthetic kit
  engine/        the lifecycle engine (ports-based), in-process runtime, simulate
  services.py    application layer: the real work behind every activity
  temporal/      workflows, activities, ports on Temporal, retry policies, codec, client
  worker.py      worker pools with per-queue limits
  cli.py         ingest, board, show, review, trace, inbox, simulate
tests/           41 tests: domain, guardrails, payer, agent loop, end-to-end, Temporal sandbox
docs/            architecture, design decisions, runbook, demo script, animated flow page
kit/             the synthetic domain kit
```

## What works, what doesn't, trade-offs

**Works:** all five core orders end to end, in-process and on Temporal. The real Databricks model
with native tool calling, with an automatic fallback to a JSON tool protocol if the endpoint rejects
tools. The real `northlake-reviewer`, with its answers validated. The offline stand-ins. Payload
encryption. Search attributes. Continue-as-new. 41 tests.

**Not verified here:** the build sandbox couldn't download the Temporal server or reach Databricks.
So the Temporal path is verified by running both workflows inside the real Temporal sandbox (the
replayer, `tests/test_temporal_sandbox.py`), plus round-trips of every payload through Temporal's
converter. The live model path is written to the reviewer doc's spec, but wasn't called from here.

**Not built (stretch):** fax intake (OCR), the scheduling worklist reconciliation, and the Cobalt
(portal) and Tamarack (fax) adapters. The registry and per-payer queues are where they plug in.

**Trade-offs:**
- **Single agent rather than multi-agent:** cheaper and auditable, but may need splitting if criteria sets grow very large.
- **Agent loop in a child workflow rather than one long activity:** more history events, but crash-safe per step.
- **Polling rather than webhooks:** Northlake has no callback. A webhook adapter would just send a Signal.
- **Deterministic gates before the agent:** eligibility and the auth table run as code, which is cheaper and certain. The agent still has those tools, so it can cross-check.
- **Criteria not met defaults to a person, not a submission:** a doomed request wastes a denial and the patient's time. The flag is `submit_when_criteria_not_met`.
- **Audit side channel is best effort:** Temporal history is the system of record, so an audit-store outage never blocks a case.
