# Answers to the brief's design questions

Each answer points at the code that implements it.

### 1. The feed can send the same order more than once. How do you avoid working it twice?

There are three layers:
- **Workflow ID = order ID** (`prior-auth-ORD-…`). `ingest` uses *signal-with-start*, which
  atomically starts the workflow or signals the running one. Two workflows for one order can't exist.
- **Message de-duplication**: the workflow records `seen_message_ids`, so a redelivered message is
  ignored (`CaseEngine.on_feed_message`).
- **Real updates are applied, not reworked**: `order.updated` MSG-5391 only moves ORD-2026-1001's
  appointment time, so the deadline is recomputed and nothing restarts (`_apply_updates`). A
  clinical change before submission re-runs intake. After submission, it pauses for a person.

Downstream, submits carry an idempotency key (`<case>-sub<n>`), and audit events are idempotent on `event_id`.

### 2. What does the lifecycle look like as a state machine?

`domain/states.py` and the diagram in [ARCHITECTURE.md](ARCHITECTURE.md#3-lifecycle). There are 13
states and 4 terminal ones. Every transition goes through `_goto`, which validates the edge,
records it, audits it and publishes search attributes. A loop guard escalates any case that exceeds
120 transitions.

### 3. Which decisions belong to the agent, and which must stay deterministic?

| Deterministic (code) | Agent (LLM) |
|---|---|
| Order validation (CPT/ICD-10 formats, required fields) | Reading the note and spotting gaps or contradictions |
| Eligibility on the date of service | Matching evidence to each medical-necessity criterion |
| Is the CPT on the insurer's auth table | Choosing the route, with reasons and confidence |
| Deadline math (appointment minus 2 business days) | Writing the cited justification |
| Citation verification, number checks | Interpreting a pend or denial and choosing the next action |
| Allowed transitions, what may be submitted, retries, clocks | |
| Confidence threshold to auto-submit (`CONFIDENCE_THRESHOLD`) | |

### 4. What tools does the agent have, and which can it call without approval?

`agent/tools.py`:
- **Read-only, no approval:** `get_order`, `check_coverage`, `lookup_auth_requirement`,
  `get_payer_guide`, `get_clinical_documents`, `get_payer_response`.
- **Control:** `submit_assessment` (its structured answer) and `ask_human` (always allowed).
- **Not exposed:** submitting to the insurer. The agent proposes; the workflow submits after the
  guardrails pass. A person can force a submission (`submit_anyway`), but guardrails still apply.
  If a model invents a side-effect tool call, it's refused and logged (`tests/test_agent_loop.py`).

### 5. Where does the agent's loop run, and what if a worker dies mid-reasoning or a retry repeats a tool call?

In `AgentReviewWorkflow` (a child workflow). Each model call is an `llm_complete` activity and each
tool call is a `run_agent_tool` activity, so each result is recorded in history. If a worker dies
mid-loop, another worker replays: completed steps return their recorded results (no repeated model
calls), and the loop continues at the next step. Read-only tools are safe to repeat by
construction. The only side effect, submission, is outside the agent and idempotent. The loop is
deterministic given its inputs, and the sandbox test proves Temporal accepts it.

### 6. How do you stop the agent from stating clinical facts that aren't in the chart?

- **Prompt:** quotes must be copied word for word; missing facts are `unknown` and lead to `missing_evidence`.
- **Schema:** every justification statement carries citations `{source_id, quote}`.
- **Guardrails** (`agent/guardrails.py`, deterministic):
  - each quote must appear verbatim in that document (normalised for line wraps)
  - each number in a statement must appear in its quotes or in the criterion text
  - each "met" criterion needs valid evidence
- **Failure handling:** a failed check means a redraft with the problems as feedback (max 2), then a person.
- **Insurer feedback:** `UNSUPPORTED_STATEMENT` from the reviewer routes back to the agent to remove those statements.
- **Addenda:** human-added evidence becomes a citable document (`addendum-1`), so it's traceable too.

### 7. How do you wait days for the insurer and still protect the appointment date?

- **Polling:** durable timers with backoff (0.25 to 1 simulated day). Timers cost nothing while
  waiting and survive restarts.
- **Deadline:** appointment minus 2 business days, computed at start and recomputed on updates.
- **At risk:** within `at_risk_days` of the deadline the case is flagged (search attribute
  `AtRisk`, notification).
- **Past the deadline:** the case pauses for a person (reschedule or call the insurer; never scan without auth).
- **Insurer clocks:** these are honoured too. An unanswered pend closes as denied after 5 days, and the
  peer-to-peer window lasts 5 business days.
- **Long waits:** continue-as-new keeps the history small.

### 8. How do you handle rate limits and partial failures mid-workflow?

- **Rate limits:** per-queue limits enforced by the Temporal server across all workers (the LLM
  shares one key; Northlake allows 30/min). The simulator returns 429 with `Retry-After`, which
  becomes the activity's `next_retry_delay`.
- **Retries:** per-step retry policies (`temporal/policies.py`): the LLM gets few attempts with
  backoff (don't burn the shared budget), insurers get up to an hour.
- **Non-retryable errors:** a bad request or an expired key fail fast.
- **Partial failures:** every step is a checkpoint. A step that exhausts its retries raises
  `StepFailed`, and the case goes to a person (`system_error`) instead of failing the workflow.
  RESUME retries from that same state.

### 9. How do you know when something is broken, and how does an operator investigate?

- **Board:** `prior-auth board --watch` shows every case's state, days to deadline, risk, and what it's waiting for.
- **Detail:** `show` gives one case, the allowed actions and the transitions. `trace` gives what the
  agent read, which tools it called and what it decided. `inbox` shows notifications.
  `dump-state` prints the full internal state.
- **Temporal UI:** each case's event history, the agent child workflow, every activity's inputs,
  outputs, attempts and errors, plus search queries such as `AtRisk = true`.
- **Alerts:** time-in-state over SLA, payer 429/5xx rate, LLM failures and token use,
  `needs_human` backlog, deadline breaches, workflow task failures (non-determinism after a deploy).
- **Metrics:** Prometheus worker metrics (`PROMETHEUS_BIND`). JSON logs carry workflow IDs.

See [RUNBOOK.md](RUNBOOK.md).

### 10. How and when does a human enter the loop, and how does the workflow resume?

- **When:** invalid order, no coverage, missing evidence, criteria not met, low confidence,
  guardrail failures after redrafts, an inconsistent reviewer answer, a pend that needs information
  not in the chart, a contestable denial, a passed deadline, an order changed after submission, or a
  system error.
- **How it pauses:** the workflow records a `ReviewTask` (reason, allowed actions, where RESUME
  goes, due date), notifies operators, and waits on a condition.
- **How the decision arrives:** a Temporal **Update** (`review`). Its validator rejects anything
  not allowed right now (wrong state, an action not offered, a missing auth number, no draft to submit),
  so bad input never enters history.
- **How it resumes:** the workflow continues from that exact point. Any addendum becomes citable
  evidence, and the note goes to the agent.
- **If nobody acts:** reminders, then escalation. Insurer clocks close pends and peer-to-peer
  windows as denied.
