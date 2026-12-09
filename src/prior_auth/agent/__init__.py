"""The LLM agent: tools, prompts, model clients, guardrails and the runtime-agnostic loop.

Only ``loop``, ``tools``, ``prompts`` and ``parsing`` are imported by workflow code; they are
pure Python with no I/O. ``llm`` and ``guardrails`` run inside activities.
"""
