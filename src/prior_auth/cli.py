"""Operator CLI. Run `prior-auth --help`.

    setup     register search attributes on the Temporal namespace
    worker    run worker pools
    ingest    deliver the EHR feed (signal-with-start: one workflow per order, duplicates ignored)
    board     every case: state, deadline, risk, what a person needs to do
    show      one case in detail
    review    a person's decision on a paused case (a Temporal Update, validated)
    trace     what the agent read, which tools it called, what it decided and why
    inbox     operator notifications (at-risk, review needed, outcomes)
    simulate  run the kit end to end in-process, no Temporal server needed
"""

import asyncio
import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from prior_auth import logging_setup
from prior_auth.audit import AuditStore
from prior_auth.config import load_settings
from prior_auth.domain.models import CaseStatus, ReviewAction, ReviewDecision, WorkflowInput
from prior_auth.engine.lifecycle import case_id_for

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Prior authorization agent on Temporal.")
console = Console()

STATE_STYLE = {
    "authorized": "bold green", "not_required": "green", "denied": "bold red", "escalated": "bold magenta",
    "needs_human": "bold yellow", "awaiting_decision": "cyan",
}


def _settings():
    s = load_settings()
    logging_setup.configure(s.log_level, s.log_json)
    return s


def _styled(state: str) -> str:
    """Colour a state name. Rich markup with an empty style ('[]x[/]') is an error, so skip it."""
    style = STATE_STYLE.get(state, "")
    return f"[{style}]{state}[/]" if style else state


def _case(ref: str) -> str:
    return ref if ref.startswith("prior-auth-") else case_id_for(ref)


# ============================================================================ Temporal commands


@app.command()
def setup() -> None:
    """Register the custom search attributes (safe to re-run)."""
    from prior_auth.temporal.client import connect, register_search_attributes

    async def go():
        s = _settings()
        client = await connect(s)
        added = await register_search_attributes(client, s.temporal_namespace)
        console.print(f"Search attributes ready. Added: {added or 'none (already registered)'}")

    asyncio.run(go())


@app.command()
def worker(queues: str = typer.Option("all", help="all, or a comma list of: workflows,llm,tools,payers")) -> None:
    """Run worker pools."""
    from prior_auth import worker as worker_mod

    pools = set(worker_mod.POOLS) if queues == "all" else {q.strip() for q in queues.split(",")}
    asyncio.run(worker_mod.run(_settings(), pools))


@app.command()
def ingest(feed: Optional[Path] = typer.Option(None, help="Feed JSON (default: kit/core/orders/ehr_orders.json)"),
           order: Optional[str] = typer.Option(None, help="Only this order ID")) -> None:
    """Deliver feed messages. Each order gets one workflow; repeats and updates are signals."""
    from temporalio.common import SearchAttributePair, TypedSearchAttributes, WorkflowIDReusePolicy
    from temporalio.exceptions import WorkflowAlreadyStartedError
    from temporalio.service import RPCError

    from prior_auth.kit import KitRepository
    from prior_auth.temporal import policies, search
    from prior_auth.temporal.client import connect, search_attributes_ready
    from prior_auth.temporal.workflows import PriorAuthWorkflow

    async def go():
        s = _settings()
        client = await connect(s)
        sa = await search_attributes_ready(client, s.temporal_namespace)
        config = s.workflow_config(search_attributes_enabled=sa)
        messages = KitRepository(s.kit_dir).load_feed(feed)
        table = Table("message", "type", "order", "case", "result")
        for m in messages:
            if order and m.order.order_id != order:
                continue
            case_id = _case(m.order.order_id)
            existed = True
            try:
                await client.get_workflow_handle(case_id).describe()
            except RPCError:
                existed = False
            attrs = None
            if sa:
                attrs = TypedSearchAttributes([
                    SearchAttributePair(search.ORDER_ID, m.order.order_id),
                    SearchAttributePair(search.PAYER_ID, m.order.payer_id),
                    SearchAttributePair(search.AUTH_STATE, "received"),
                    SearchAttributePair(search.AT_RISK, False),
                ])
            try:
                # Signal-with-start: atomically start the workflow if needed and deliver the message.
                await client.start_workflow(
                    PriorAuthWorkflow.run, WorkflowInput(message=m, config=config),
                    id=case_id, task_queue=policies.WORKFLOW_QUEUE,
                    # A completed case is never re-run; a terminated or failed one can be re-ingested.
                    id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
                    start_signal="order_message", start_signal_args=[m],
                    search_attributes=attrs,
                )
                result = "delivered to running case" if existed else "case started"
            except WorkflowAlreadyStartedError:
                result = "[yellow]case already closed: needs a person[/]"
            table.add_row(m.message_id, m.message_type, m.order.order_id, case_id, result)
        console.print(table)
        console.print(f"search attributes: {'on' if sa else 'off (run `prior-auth setup`)'}  |  "
                      f"model: {s.llm_provider}  |  reviewer: {s.reviewer_provider}  |  1 day = {s.day_seconds}s")

    asyncio.run(go())


async def _statuses(client) -> list[CaseStatus]:
    from prior_auth.temporal.workflows import PriorAuthWorkflow

    ids = []
    async for wf in client.list_workflows("WorkflowType = 'PriorAuthWorkflow'"):
        if wf.id not in ids:
            ids.append(wf.id)

    async def one(wid: str):
        try:
            return await client.get_workflow_handle(wid).query(PriorAuthWorkflow.status)
        except Exception as e:  # noqa: BLE001 - show what we can
            console.print(f"[red]{wid}: {e}[/]")
            return None

    return [r for r in await asyncio.gather(*(one(w) for w in ids)) if r is not None]


def _board_table(rows: list[CaseStatus]) -> Table:
    t = Table("order", "procedure", "state", "appointment", "auth by", "days left", "risk", "insurer ref", "next")
    for r in sorted(rows, key=lambda r: (r.terminal, r.auth_deadline)):
        nxt = r.pending_review.reason[:70] if r.pending_review else (r.outcome_reason[:70] if r.terminal else "")
        t.add_row(escape(r.order_id), escape(r.procedure[:30]), _styled(r.state.value), r.appointment_at[:16],
                  r.auth_deadline, "" if r.terminal else f"{r.days_to_deadline:.1f}",
                  "[bold red]AT RISK[/]" if r.at_risk else "", escape(r.auth_number or r.tracking_id), escape(nxt))
    return t


@app.command()
def board(watch: bool = typer.Option(False, help="Refresh every 2 seconds")) -> None:
    """Operator board: every case, its state, deadline and what it is waiting for."""
    from prior_auth.temporal.client import connect

    async def go():
        client = await connect(_settings())
        while True:
            rows = await _statuses(client)
            if watch:
                console.clear()
            console.print(_board_table(rows))
            open_ = [r for r in rows if not r.terminal]
            console.print(f"{len(rows)} cases | {len(open_)} open | "
                          f"{sum(r.at_risk for r in rows)} at risk | "
                          f"{sum(r.state.value == 'needs_human' for r in rows)} waiting for a person")
            if not watch:
                return
            await asyncio.sleep(2)

    asyncio.run(go())


@app.command()
def show(case: str) -> None:
    """One case in detail (order ID or case ID)."""
    from prior_auth.temporal.client import connect
    from prior_auth.temporal.workflows import PriorAuthWorkflow

    async def go():
        client = await connect(_settings())
        r = await client.get_workflow_handle(_case(case)).query(PriorAuthWorkflow.status)
        _print_status(r)

    asyncio.run(go())


def _print_status(r: CaseStatus) -> None:
    console.print(Panel.fit(
        f"[bold]{escape(r.order_id)}[/] {escape(r.procedure)} (CPT {escape(r.cpt_code)}), patient {escape(r.patient_ref)}\n"
        f"state {_styled(r.state.value)}   appointment {r.appointment_at}   "
        f"auth needed by {r.auth_deadline}   sim now {r.sim_now[:16]}\n"
        f"agent runs {r.agent_runs}   submissions {r.submissions}   tracking {r.tracking_id or '-'}   "
        f"auth number {r.auth_number or '-'}\n"
        f"last assessment: {escape(r.last_summary or '-')}",
        title=r.case_id))
    if r.pending_review:
        p = r.pending_review
        console.print(Panel.fit(f"{escape(p.reason)}\n\nallowed actions: {', '.join(a.value for a in p.allowed_actions)}"
                                + (f"\ndue by {p.due_by}" if p.due_by else ""), title=f"waiting for a person: {p.kind}",
                                border_style="yellow"))
    t = Table("sim time", "from", "to", "by", "why")
    for tr in r.transitions:
        t.add_row(tr.sim_at[5:16], tr.from_state.value, tr.to_state.value, tr.actor.value, escape(tr.reason[:90]))
    console.print(t)


@app.command()
def review(case: str,
           action: ReviewAction = typer.Option(..., help="resume, submit_anyway, escalate, close_denied, "
                                                         "mark_not_required, record_manual_auth"),
           reviewer: str = typer.Option(..., help="Your name"),
           note: str = typer.Option("", help="Why"),
           addendum: str = typer.Option("", help="New evidence text; becomes a citable document"),
           auth_number: str = typer.Option("", help="For record_manual_auth")) -> None:
    """Decide on a paused case. Rejected up front if the action isn't allowed right now."""
    from temporalio.client import WorkflowUpdateFailedError
    from temporalio.service import RPCError, RPCStatusCode

    from prior_auth.temporal.client import connect
    from prior_auth.temporal.workflows import PriorAuthWorkflow

    async def go():
        client = await connect(_settings())
        decision = ReviewDecision(action=action, reviewer=reviewer, note=note, addendum_text=addendum,
                                  auth_number=auth_number)
        handle = client.get_workflow_handle(_case(case))
        try:
            result = await handle.execute_update(PriorAuthWorkflow.review, decision)
            console.print(f"[green]{escape(result)}[/]")
        except WorkflowUpdateFailedError as e:
            console.print(f"[red]rejected:[/] {escape(str(e.cause))}")
        except RPCError as e:
            if e.status is not RPCStatusCode.NOT_FOUND:
                raise
            try:  # closed or unknown: say which, instead of a traceback
                status = await handle.query(PriorAuthWorkflow.status)
                console.print(f"[yellow]{escape(status.order_id)} is already closed: {_styled(status.state.value)} "
                              f"({escape(status.outcome_reason)}). Nothing to review.[/]")
            except RPCError:
                console.print(f"[yellow]No case {escape(_case(case))}. Run `prior-auth ingest` first.[/]")

    asyncio.run(go())


# ============================================================================ local commands


@app.command()
def trace(case: str, markdown: bool = typer.Option(False, help="Also write reports/<case>.md")) -> None:
    """What the agent read, which tools it called, what it decided and why (from the audit log)."""
    s = _settings()
    events = AuditStore(s.runtime_dir).read(_case(case))
    if not events:
        console.print("[yellow]No audit events for that case yet.[/]")
        raise typer.Exit(1)
    lines = [f"# Trace: {_case(case)}", ""]
    for e in events:
        head = f"{e['sim_at'][5:16]}  {e['actor']:<9} {e['kind']:<14} {e['summary']}"
        console.print(escape(head[:220]))
        lines.append(f"- **{e['sim_at'][:16]} {e['actor']} / {e['kind']}**: {e['summary']}")
        d = e.get("data") or {}
        for key in ("steps", "criteria", "justification", "concerns", "missing_information", "problems"):
            for item in d.get(key) or []:
                text = item if isinstance(item, str) else f"{item.get('status')}: {item.get('criterion')} <- {item.get('evidence')}"
                console.print(escape(f"      {key[:5]} | {text}"[:240]), style="dim")
                lines.append(f"  - {key}: {text}")
    if markdown:
        out = Path("reports") / f"{_case(case)}.md"
        out.parent.mkdir(exist_ok=True)
        out.write_text("\n".join(lines) + "\n")
        console.print(f"wrote {out}")


@app.command()
def inbox(case: Optional[str] = typer.Argument(None)) -> None:
    """Operator notifications: at-risk appointments, reviews needed, outcomes."""
    s = _settings()
    t = Table("sim time", "case", "kind", "message")
    for n in AuditStore(s.runtime_dir).notifications():
        if case and n["case_id"] != _case(case):
            continue
        t.add_row(n["sim_at"][5:16], escape(n["case_id"].removeprefix("prior-auth-")), n["kind"], escape(n["message"][:110]))
    console.print(t)


@app.command()
def simulate(playbook: Path = typer.Option(Path("demo/reviewer_playbook.json"), help="Scripted reviewer decisions"),
             feed: Optional[Path] = typer.Option(None, help="Feed JSON (default: the core kit)"),
             offline: bool = typer.Option(False, help="Force the offline model and reviewer")) -> None:
    """Run the whole kit in-process with virtual time. No Temporal server needed."""
    import os

    if offline:
        os.environ["LLM_PROVIDER"] = "offline"
        os.environ["REVIEWER_PROVIDER"] = "offline"
    from prior_auth.engine.simulate import load_playbook
    from prior_auth.engine.simulate import simulate as run_sim
    from prior_auth.services import Services

    s = _settings()
    services = Services.build(s, payer_rate_limit_override=0)  # virtual time: real-time rate limit off
    messages = services.kit.load_feed(feed)
    console.print(f"model: {s.llm_provider} | reviewer: {s.reviewer_provider} | {len(messages)} feed messages | "
                  f"playbook: {playbook}")
    results = asyncio.run(run_sim(services, messages, s.workflow_config(), load_playbook(playbook)))
    rows = [status for _engine, status in results.values()]
    console.print(_board_table(rows))
    for _engine, status in results.values():
        _print_status(status)
    console.print("Trace any case with: [bold]prior-auth trace <ORDER_ID>[/]")


@app.command()
def reset(yes: bool = typer.Option(False, "--yes", help="Skip the confirmation")) -> None:
    """Delete every prior-auth workflow on the server and clear local state, to re-run the kit.
    Safe while the worker runs (it recreates its files). Dev and demo use only."""
    import shutil

    from temporalio.api.common.v1 import WorkflowExecution
    from temporalio.api.workflowservice.v1 import DeleteWorkflowExecutionRequest

    from prior_auth.temporal.client import connect

    if not yes and not typer.confirm("Delete all prior-auth workflows and local audit/insurer state?"):
        raise typer.Exit(1)

    async def go():
        s = _settings()
        client = await connect(s)
        n = 0
        query = "WorkflowType = 'PriorAuthWorkflow' OR WorkflowType = 'AgentReviewWorkflow'"
        async for wf in client.list_workflows(query):
            await client.workflow_service.delete_workflow_execution(DeleteWorkflowExecutionRequest(
                namespace=s.temporal_namespace, workflow_execution=WorkflowExecution(workflow_id=wf.id, run_id=wf.run_id)))
            n += 1
        shutil.rmtree(s.runtime_dir / "audit", ignore_errors=True)
        for name in ("northlake.sqlite", "notifications.jsonl"):
            (s.runtime_dir / name).unlink(missing_ok=True)
        console.print(f"Deleted {n} workflow runs and cleared local state. Now run: prior-auth ingest "
                      "(the server may take a few seconds to free the IDs)")

    asyncio.run(go())


@app.command("gen-key")
def gen_key() -> None:
    """Print a new PAYLOAD_ENCRYPTION_KEY."""
    from prior_auth.temporal.codec import generate_key

    console.print(generate_key())


@app.command("dump-state")
def dump_state(case: str) -> None:
    """Print a running case's full internal state as JSON (debugging)."""
    from dataclasses import asdict

    from prior_auth.temporal.client import connect
    from prior_auth.temporal.workflows import PriorAuthWorkflow

    async def go():
        client = await connect(_settings())
        state = await client.get_workflow_handle(_case(case)).query(PriorAuthWorkflow.case_state)
        console.print_json(json.dumps(asdict(state), default=str))

    asyncio.run(go())


if __name__ == "__main__":
    app()
