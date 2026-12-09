# Demo script (about 5 minutes)

## Before you start

- **Window 1:** `prior-auth worker` running. `.env` has the key and `DAY_SECONDS=30`.
- **Window 2:** run `prior-auth reset --yes`, then wait. Run `ingest` live during the demo.
- **Browser tabs:** Temporal UI (http://localhost:8233), `docs/temporal-workers.html`, the README table.
- **If the key or network fails:** run `prior-auth simulate --offline`. It's the same engine and tells the same story in about a second.

---

## 1. The problem (30s)

> "An imaging clinic needs the insurer's approval before an MRI or CT, at least two business
> days before the scan. Today it takes about five days by hand. So scans get moved, or done without
> approval and never paid. We built a system that takes every order to an answer: authorized,
> not required, denied, or handed to a person. Nothing gets stuck in between."

## 2. The design in one sentence (45s)

*Show `temporal-workers.html` and press Play on steps 1 to 5.*

> "Temporal is the supervisor, one AI agent does the judgment, and code checks every claim.
> Each order is a workflow: a case file that remembers every step. The workers on my laptop
> pull jobs from inboxes, one inbox per kind of work. Claude calls have a 1-per-second limit
> because the room shares one key. Northlake has its own inbox capped at 30 a minute.
> A slow insurer can never block the model."

> "We chose code as the supervisor rather than an LLM supervisor with sub-agents. That would
> mean more model calls on a shared key, and a model deciding the lifecycle can skip steps
> like the eligibility check or the deadline. Here the lifecycle is a state machine in code,
> and the agent still chooses its own tool calls inside each review."

## 3. Live run (2 min)

*Window 2:*

```bash
prior-auth ingest
```

> "Six feed messages, five orders. Look at MSG-5391: it's an update to order 1001. It went to the
> running case instead of starting a second one, because the workflow ID is the order ID."

```bash
prior-auth board --watch
```

Narrate as rows change:

- **1003:** "Not required. Northlake's table says a CT abdomen needs no approval. Code decided
  it, no model call."
- **1007:** "Paused for a person. Coverage ended November 30th, so it never reaches the insurer."
- **1001, 1005, 1008:** "These go to the agent."

*Temporal UI: open `prior-auth-ORD-2026-1001-agent-1` and show the timeline.*

> "Each model call is its own activity, and so is each tool the agent picks: order, coverage,
> guide, clinical note. Each result is saved in history before the next step."

*Window 2:*

```bash
prior-auth trace ORD-2026-1001
```

> "Here is what the agent read, which tools it called, each criterion met or not met, and the
> exact sentence from the clinical note behind it. Before anything goes to Northlake, code checks
> that every quote really is in the note and that every number came from it. If not, the agent
> redrafts. After two tries, a person decides."

## 4. Human in the loop (45s)

> "1008 is lung screening. The guide needs pack-years as a number. The note only says
> 'a pack a day for many years'. The agent didn't guess. It stopped and asked."

```bash
prior-auth show ORD-2026-1008
prior-auth review ORD-2026-1008 --action mark_not_required --reviewer me
```

> "Rejected. That action isn't offered for this kind of pause. The check runs before anything
> is written to history."

```bash
prior-auth review ORD-2026-1008 --action resume --reviewer me \
  --addendum "Telephone addendum from SYN-PROV-108's office: smoking history 40 pack-years. Quit in 2019."
```

> "The addendum becomes a document the agent can cite. The workflow resumes exactly where it
> paused, the agent re-checks, and it gets submitted."

Optionally, handle the other two pauses:

```bash
prior-auth review ORD-2026-1005 --action submit_anyway --reviewer me --note "Provider insists"
prior-auth review ORD-2026-1007 --action escalate --reviewer me --note "Front desk to call patient"
```

> "1005 is a brain MRI for tension headaches. The agent recommended not submitting, because the
> criteria aren't met. A person can still submit. Northlake denies it, and the agent finds no
> grounds to contest."

## 5. Durability (30s)

*Press Ctrl+C in window 1 while a case is waiting or the agent is running. Show the Workers page
in the UI. Then start `prior-auth worker` again.*

> "I just killed every worker. The cases are still there, because the memory lives in Temporal,
> not in my process. When the worker comes back, it replays history, skips what's done (no
> repeated Claude calls), and carries on. Submissions carry idempotency keys, so a retry can
> never submit twice."

## 6. Close (30s)

*Show the board with final states.*

> "Five orders, five endings: authorized, not required, denied, escalated, and authorized after
> a person filled the gap. To add an insurer, you write one adapter and give it its own inbox.
> No workflow changes. Trade-offs we made: one agent rather than many; polling, because Northlake
> has no callback; and when criteria aren't met it goes to a person by default, not a doomed
> submission. Thanks."

---

## Likely questions, short answers

| Question | Answer |
|---|---|
| Why not an LLM supervisor? | More calls on a shared, rate-limited key; harder to audit; it can skip required steps. Code owns the lifecycle, and the agent owns the judgment. |
| What if a worker dies mid-reasoning? | Each model and tool call is an activity in history. Replay skips finished calls and continues at the next step. |
| How do you stop made-up facts? | Every statement must cite a document with a word-for-word quote, and numbers must appear in the quote. Code checks it, not the model. |
| How do you wait days and protect the date? | Durable timers poll with backoff. The deadline is the appointment minus 2 business days. At-risk cases are flagged, and a passed deadline goes to a person. |
| Duplicates? | Workflow ID = order ID, signal-with-start, and de-duplication by message ID. Updates are applied, never reworked. |
| What's the agent allowed to do alone? | Read-only tools and "ask a person". It can't submit: it proposes, and the workflow submits after the checks pass. |
| Scale to 50k a month? | About 10k open workflows at once, which is easy for Temporal. External rate limits are the real limit, enforced per inbox. Add workers per queue. |
| Security? | Optional AES payload encryption, so Temporal never sees clinical text. The key comes from env, never git. Notes are treated as untrusted input. |
| What would you do next? | Fax intake with OCR, Cobalt and Tamarack adapters, a codec server for the UI, and worker versioning for safe deploys. |

**If the real model behaves differently** (for example, it pauses 1001 for low confidence): run
`prior-auth show <order>`, read the reason out loud, and resume it. That shows the human-in-the-loop
path working.
