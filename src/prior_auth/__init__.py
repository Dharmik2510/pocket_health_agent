"""Prior authorization agent.

Layers (outer depends on inner, never the reverse):

    domain/    pure data + rules: models, lifecycle state machine, deadlines, validation
    agent/     the LLM agent: tools, prompts, model clients, guardrails, the agent loop
    payers/    one adapter per insurer behind a common interface (Northlake today)
    kit/       loads the synthetic domain kit (orders, notes, rosters)
    engine/    the lifecycle engine, written against "ports" so it runs on Temporal or in-process
    services   application layer: the real work behind every activity
    temporal/  Temporal adapters: workflows, activities, retry policies, codec, client
    cli        operator commands: ingest, board, review, trace, simulate
"""

__version__ = "0.1.0"
