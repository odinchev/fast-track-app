"""Versioned prompts (SPEC §6.1, §6.2).

Every system prompt: stable instructions first, `contracts.UNTRUSTED_DATA_RULES` included,
refs (E1, P2, C3, Q1) instead of ids, consent labels instead of names. Customer text only
appears inside `wrap_untrusted` blocks that carry one nonce per process (D-37).
"""

from __future__ import annotations

from functools import lru_cache

from src.contracts import new_nonce, wrap_untrusted

# Bump on any wording change: it is part of every llm_cache key (SPEC §6.2).
PROMPT_VERSION = "2026-12-15.1"


@lru_cache(maxsize=1)
def process_nonce() -> str:
    """One nonce per process, so cached prompt prefixes stay identical (D-37)."""
    return new_nonce()


def block(text: str, ref: str, nonce: str, **attrs: str) -> str:
    """One untrusted block. The text is passed through unchanged so quotes still verify."""
    return wrap_untrusted(text, nonce=nonce, attrs={"ref": ref, **attrs})
