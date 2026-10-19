"""Runtime adapters (fake, openai, anthropic, claude_agent_sdk, codex) and the cost tracker.

This is the only package allowed to import a vendor SDK (SPEC §2 rule 7). The contract every adapter
implements is in :mod:`literate.runtime.base`.
"""
