"""Worker process. Runs one or more worker pools (task queues) with their own limits.

    prior-auth worker                      # every pool in one process (local dev, demo)
    prior-auth worker --queues llm         # scale the model pool on its own
    prior-auth worker --queues payers      # one pool per registered insurer

Workers are stateless: run as many copies as you like, on any machines. Temporal hands each
task to one of them, and a task held by a worker that dies is retried on another.
"""

import asyncio
import logging
import signal

from temporalio.worker import Worker

from prior_auth.config import Settings
from prior_auth.services import Services
from prior_auth.temporal import policies
from prior_auth.temporal.activities import PriorAuthActivities
from prior_auth.temporal.client import connect
from prior_auth.temporal.workflows import AgentReviewWorkflow, PriorAuthWorkflow, workflow_runner

log = logging.getLogger("prior_auth.worker")
POOLS = ("workflows", "llm", "tools", "payers")


def build_workers(client, settings: Settings, services: Services, pools: set[str]) -> list[Worker]:
    acts = PriorAuthActivities(services).by_queue()
    workers: list[Worker] = []
    if "workflows" in pools:
        workers.append(Worker(client, task_queue=policies.WORKFLOW_QUEUE,
                              workflows=[PriorAuthWorkflow, AgentReviewWorkflow],
                              workflow_runner=workflow_runner(),
                              activities=acts["workflow"]))  # audit/notify run as local activities
    if "llm" in pools:
        workers.append(Worker(client, task_queue=policies.LLM_QUEUE, activities=acts["llm"],
                              max_concurrent_activities=4,
                              # enforced by the server across ALL llm workers: protects the shared key
                              max_task_queue_activities_per_second=settings.llm_max_per_second))
    if "tools" in pools:
        workers.append(Worker(client, task_queue=policies.TOOLS_QUEUE, activities=acts["tools"],
                              max_concurrent_activities=20))
    if "payers" in pools:
        for payer_id in services.payers.payer_ids:
            workers.append(Worker(client, task_queue=policies.payer_queue(payer_id), activities=acts["payer"],
                                  max_concurrent_activities=5,
                                  max_task_queue_activities_per_second=settings.payer_max_per_second))
    return workers


async def run(settings: Settings, pools: set[str]) -> None:
    services = Services.build(settings)
    client = await connect(settings, with_metrics=True)
    workers = build_workers(client, settings, services, pools)
    log.info("model=%s reviewer=%s day=%ss pools=%s queues=%s", settings.llm_provider, settings.reviewer_provider,
             settings.day_seconds, sorted(pools), [w.task_queue for w in workers])

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    tasks = [asyncio.create_task(w.run()) for w in workers]
    await stop.wait()
    log.info("shutting down: finishing in-flight tasks")
    await asyncio.gather(*(w.shutdown() for w in workers), return_exceptions=True)
    await asyncio.gather(*tasks, return_exceptions=True)
