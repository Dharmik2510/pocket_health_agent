# Architecture

## 1. Pattern

**The workflow is the supervisor, one bounded agent does the work, and deterministic guardrails
check it (maker-checker).**

| | LLM supervisor + sub-agents | Workflow as supervisor (chosen) |
|---|---|---|
| Who owns the lifecycle | A prompt | Code: `engine/lifecycle.py` + `domain/states.py` |
| Can steps be skipped? | Yes, if the model routes oddly | No. Illegal transitions raise `IllegalTransition` |
| Model calls per order | 2-4x (supervisor + each specialist) | One step-capped agent loop |
| Audit | Reconstruct from prompts | Every transition and step is in history and the audit log |
| Agent autonomy | Yes | Yes: it picks its own tool calls inside each review |

Specialists (coverage, criteria, drafting) are *tools* of one agent, not separate agents.

## 2. System

```mermaid
flowchart LR
    subgraph client ["Sources and users"]
        ehrFeed["EHR order feed"]
        opsConsole["Ops CLI / console"]
    end
    subgraph service ["Our services"]
        ingest["ingest (signal-with-start)"]
        temporal["Temporal (history, timers, queues)"]
        wfWorker["Workflow workers<br/>PriorAuthWorkflow + AgentReviewWorkflow"]
        llmWorker["LLM workers<br/>prior-auth-llm"]
        toolWorker["Tool workers<br/>prior-auth-tools"]
        payerWorker["Payer workers<br/>prior-auth-payer-northlake"]
    end
    subgraph datastore ["State"]
        audit["Audit log (append-only)"]
        sim["Northlake simulator (SQLite)"]
        kit["Kit: notes, guide, roster"]
    end
    subgraph external ["External"]
        dbx["Databricks: buildnight-sonnet"]
        reviewer["Databricks: northlake-reviewer"]
    end
    ehrFeed --> ingest --> temporal
    opsConsole -->|"Update review / Query status"| temporal
    temporal --> wfWorker
    temporal --> llmWorker
    temporal --> toolWorker
    temporal --> payerWorker
    wfWorker --> audit
    llmWorker -.-> dbx
    toolWorker --> kit
    payerWorker --> sim
    sim -.-> reviewer
```

| Task queue | Runs | Limits |
|---|---|---|
| `prior-auth-workflows` | `PriorAuthWorkflow`, `AgentReviewWorkflow`, audit + notify (local activities) | n/a |
| `prior-auth-llm` | `llm_complete` | `LLM_MAX_PER_SECOND` (server-enforced across all workers), 4 concurrent per worker |
| `prior-auth-tools` | validate, auth rules, documents, agent tools, guardrails | 20 concurrent |
| `prior-auth-payer-<id>` | coverage, submit, poll for that insurer | `PAYER_MAX_PER_SECOND` (0.5 = Northlake's 30/min) |

## 3. Lifecycle

```mermaid
stateDiagram-v2
    direction LR
    state "needs_human (paused)" as NeedsHuman
    [*] --> received
    received --> checking_coverage: valid
    checking_coverage --> checking_auth_rules: covered
    checking_auth_rules --> not_required: table says no
    checking_auth_rules --> agent_review: required
    agent_review --> verifying: ready_to_submit
    agent_review --> not_required: agent, if table unsure
    verifying --> submitting: all citations verified
    verifying --> agent_review: redraft (max 2)
    submitting --> awaiting_decision: tracking ID
    awaiting_decision --> authorized: APPROVED
    awaiting_decision --> payer_response_review: PENDED or DENIED
    payer_response_review --> verifying: resubmit with info
    payer_response_review --> denied: accept denial
    received --> NeedsHuman: invalid order
    checking_coverage --> NeedsHuman: no coverage
    agent_review --> NeedsHuman: missing evidence / criteria not met / low confidence
    awaiting_decision --> NeedsHuman: deadline passed / inconsistent reviewer
    payer_response_review --> NeedsHuman: pend needs info / peer-to-peer
    NeedsHuman --> agent_review: resume (with addendum)
    NeedsHuman --> verifying: submit anyway
    NeedsHuman --> escalated: escalate / no response
    NeedsHuman --> denied: close / pend clock ran out
    NeedsHuman --> authorized: manual auth (peer-to-peer won)
    authorized --> [*]
    not_required --> [*]
    denied --> [*]
    escalated --> [*]
```

Source of truth: `domain/states.py` (`ALLOWED`). Every working state can also reach
`needs_human`, and an amended order can restart intake before submission.

## 4. The agent loop, durably

```mermaid
sequenceDiagram
    participant Workflow as PriorAuthWorkflow
    participant Agent as AgentReviewWorkflow
    participant LLM as llm_complete (activity)
    participant Tool as run_agent_tool (activity)
    participant Guard as verify_assessment (activity)
    participant Payer as submit/poll (activity)
    Workflow->>Agent: AgentTask (order, documents, mode)
    Agent->>LLM: step 1 (system prompt + task + tools)
    LLM-->>Agent: tool_calls get_order, check_coverage
    Agent->>Tool: get_order
    Agent->>Tool: check_coverage
    Agent->>LLM: step 2 (with results)
    LLM-->>Agent: tool_calls get_payer_guide, get_clinical_documents
    Agent->>Tool: ...
    Agent->>LLM: step n
    LLM-->>Agent: submit_assessment(route, criteria, cited justification)
    Agent-->>Workflow: AgentResult
    Workflow->>Guard: verify every quote and number
    Guard-->>Workflow: ok
    Workflow->>Payer: submit (idempotency key)
    Workflow->>Payer: poll with backoff (durable timers)
```

If a worker dies after step 2, another worker replays the history. Steps 1-2 return their
recorded results, so there are no repeated model calls and no repeated cost, and execution continues at step 3.

## 5. Code structure (ports and adapters)

```
domain/  (pure)  <-  agent/loop, engine/lifecycle (pure, deterministic)
                          |  depend only on Ports
          +---------------+-----------------+
    temporal/runtime.py (TemporalPorts)   engine/local_runtime.py (LocalPorts)
          |  activities                        |  direct calls
          +---------------> services.py <------+
                          |  adapters
            payers/ (one adapter per insurer)   agent/llm.py (Databricks | offline)   kit/
```

* **One engine, two runtimes.** The same lifecycle and agent loop run on Temporal and
  in-process. Tests and `simulate` exercise the real logic without a server.
* **Sandboxing.** The engine, agent loop and ports run *inside* Temporal's sandbox, which checks
  them for wall clocks, randomness and I/O. Pure data modules are passed through, so there is one
  copy shared with the converter. `tests/test_temporal_sandbox.py` runs both workflows in the
  sandbox and is proven to fail if the engine calls `datetime.now()`.
* **Patterns used:** state machine, ports and adapters, strategy/registry (insurers), factory
  (`Services.build`, `PayerRegistry.from_settings`), maker-checker (agent + guardrails),
  idempotent consumer (message IDs, idempotency keys, audit event IDs), circuit-breaking via
  rate-limited queues, and continue-as-new for long-lived entities.

## 6. Production deployment

| Concern | Choice |
|---|---|
| Temporal | Temporal Cloud, multi-region namespace with failover; mTLS or API keys |
| Workers | Stateless containers, at least 2 per pool across zones; autoscale on schedule-to-start latency |
| Deploys | Worker versioning / `workflow.patched` so in-flight cases (which live for days) never break |
| Secrets | Secrets manager to env; `PAYLOAD_ENCRYPTION_KEY` in KMS; a codec server for authorized UI viewing |
| Audit | Write-once object storage, or a ledger table; Temporal history export for long retention |
| Observability | Prometheus metrics (`PROMETHEUS_BIND`), JSON logs (`LOG_JSON=true`), alerts below |
| Scale | 50k/month is about 1.7k/day, about 10k open workflows at once, about 0.2 model calls/s on average. Easy for Temporal; external rate limits are the real constraint, and they are enforced per queue |
