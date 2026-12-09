# Five-minute demo script

Setup beforehand: `make temporal`, `prior-auth worker`, and the Temporal UI open at
http://localhost:8233. `DAY_SECONDS=10`.

1. **The point (30s).** "Temporal is the supervisor, one agent does the judgment, code checks
   every claim. Five orders, five different endings." Show `docs/flow.html` or the README table.

2. **Ingest (30s).** `prior-auth ingest`: six messages, five cases. MSG-5391 is delivered to the
   running ORD-2026-1001 case, not started twice. Then `prior-auth board --watch` in a second pane.

3. **Watch them diverge (1 min).**
   - 1003 goes straight to **not_required** (table lookup, no model call).
   - 1007 goes to **needs_human / no_coverage**: it never reaches the insurer.
   - 1001 goes agent → verify → submit → waiting on Northlake → **authorized**.

4. **The agent's reasoning (1 min).** `prior-auth trace ORD-2026-1001`: the tool calls it chose,
   each criterion met or not, the quote behind it, the guardrail check, the submission. In the
   Temporal UI, open the `-agent-1` child: one activity per model call and per tool call.

5. **Human in the loop (1 min).** ORD-2026-1008 is paused: pack-years are missing.
   ```bash
   prior-auth show ORD-2026-1008
   prior-auth review ORD-2026-1008 --action mark_not_required --reviewer x   # rejected: not offered for this pause
   prior-auth review ORD-2026-1008 --action resume --reviewer dharmik \
     --addendum "Telephone addendum from SYN-PROV-108's office: smoking history 40 pack-years. Quit in 2019."
   ```
   It resumes, the agent cites `addendum-1`, and the case is **authorized**.

6. **Durability (30s).** Ctrl-C the worker while a case is in `agent_review`, start it again, and show
   in the UI that it continues at the next step with no repeated model call.

7. **Trade-offs (30s).** Single agent rather than multi-agent. Criteria not met goes to a person rather
   than a doomed submission. Deterministic gates run before the agent. Polling (no webhooks at Northlake).

Fallback if the network or key fails: `prior-auth simulate --offline` runs the whole story in
about a second, with the same engine.
