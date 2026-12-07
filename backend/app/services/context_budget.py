"""Token estimation, prompt/schema budget fitting, and HTTP 400 retry helpers for pipeline v2."""

from __future__ import annotations

import logging
import re
from typing import Any, Callable

logger = logging.getLogger(__name__)


def estimate_tokens(text: str | None) -> int:
    """Fast conservative char/4 token estimate."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def is_context_length_error(err: Exception) -> bool:
    """Return True if an exception looks like an HTTP 400 / context-window overflow error."""
    msg = str(err).lower()
    has_400_or_ctx = ("400" in msg) or ("context" in msg) or ("num_ctx" in msg)
    has_len_hint = any(
        kw in msg
        for kw in ("context", "maximum context", "max_model_len", "too many tokens", "token", "length", "num_ctx")
    )
    return has_400_or_ctx and has_len_hint


def _strip_schema_descriptions(schema_text: str) -> str:
    """Drop SQL comments, descriptions, and inline sample-value annotations from DDL blocks."""
    no_block = re.sub(r"/\*.*?\*/", "", schema_text, flags=re.DOTALL)
    lines = []
    for ln in no_block.splitlines():
        stripped = ln.strip()
        if stripped.startswith("--"):
            continue
        # Remove trailing inline -- comments
        ln_clean = re.sub(r"\s+--.*$", "", ln)
        if ln_clean.strip():
            lines.append(ln_clean)
    return "\n".join(lines)


def _split_table_blocks(schema_text: str) -> list[tuple[str, str]]:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", schema_text.strip()) if b.strip()]
    out: list[tuple[str, str]] = []
    for idx, block in enumerate(blocks):
        m = re.search(r"CREATE\s+TABLE\s+[\"`]?([a-zA-Z0-9_ ]+?)[\"`]?\s*\(", block, re.IGNORECASE)
        tname = m.group(1).strip().lower() if m else f"table_{idx}"
        out.append((tname, block))
    return out


def _score_relevance(text: str, query_text: str) -> int:
    q_tokens = set(re.findall(r"[a-zA-Z0-9_]+", (query_text or "").lower()))
    if not q_tokens:
        return 0
    t_tokens = set(re.findall(r"[a-zA-Z0-9_]+", text.lower()))
    return len(q_tokens & t_tokens)


def shrink_schema_text(schema_text: str, query_text: str, target_tokens: int) -> str:
    """Shrink schema DDL to fit within target_tokens: drop comments/samples first, then least relevant tables."""
    if estimate_tokens(schema_text) <= target_tokens:
        return schema_text

    cleaned = _strip_schema_descriptions(schema_text)
    if estimate_tokens(cleaned) <= target_tokens:
        return cleaned

    blocks = _split_table_blocks(cleaned)
    if len(blocks) > 1:
        # Rank most relevant tables first, preserving relative tie order
        ranked = sorted(
            enumerate(blocks),
            key=lambda item: (-_score_relevance(f"{item[1][0]} {item[1][1]}", query_text), item[0]),
        )
        kept: list[tuple[int, str]] = []
        used_tokens = 0
        for orig_idx, (_, blk) in ranked:
            blk_tokens = estimate_tokens(blk) + 1
            if not kept or (used_tokens + blk_tokens) <= target_tokens:
                kept.append((orig_idx, blk))
                used_tokens += blk_tokens
        kept.sort(key=lambda x: x[0])
        candidate = "\n\n".join(blk for _, blk in kept)
        if estimate_tokens(candidate) <= target_tokens:
            return candidate
        cleaned = candidate

    max_chars = max(128, target_tokens * 4)
    return cleaned[:max_chars]


def _truncate_section(prompt: str, header: str, next_headers: tuple[str, ...], max_chars: int) -> str:
    idx = prompt.find(header)
    if idx == -1:
        return prompt
    start = idx + len(header)
    end = len(prompt)
    for nh in next_headers:
        pos = prompt.find(nh, start)
        if pos != -1 and pos < end:
            end = pos
    body = prompt[start:end]
    if len(body) <= max_chars:
        return prompt
    suffix = "\n...[truncated]\n"
    keep = max(0, max_chars - len(suffix))
    return prompt[:start] + body[:keep].rstrip() + suffix + prompt[end:]


def fit_prompt_to_budget(
    prompt: str,
    system_prompt: str | None,
    num_ctx: int,
    max_tokens: int,
    query_text: str = "",
) -> tuple[str, str | None, bool]:
    """Ensure estimate_tokens(system_prompt) + estimate_tokens(prompt) + max_tokens <= num_ctx."""
    budget = max(128, int(num_ctx) - int(max_tokens or 0))
    sys_txt = system_prompt
    cur_prompt = prompt

    if estimate_tokens(sys_txt) + estimate_tokens(cur_prompt) <= budget:
        return cur_prompt, sys_txt, False

    # 1. Trim intermediate step results & conversation history before touching schema
    cur_prompt = _truncate_section(
        cur_prompt,
        "Context from previous steps:",
        ("\nCurrent Step:", "\nConversation History:", "\nQuestion"),
        max_chars=600,
    )
    cur_prompt = _truncate_section(
        cur_prompt,
        "Conversation History:\n",
        ("\n\nQuestion", "\n\nCurrent Question", "\n\nExecuted SQL", "\n\nFailed Query"),
        max_chars=400,
    )
    if estimate_tokens(sys_txt) + estimate_tokens(cur_prompt) <= budget:
        return cur_prompt, sys_txt, True

    # 2. Shrink Schema: section if present
    schema_marker = "Schema:\n"
    s_idx = cur_prompt.find(schema_marker)
    if s_idx != -1:
        s_start = s_idx + len(schema_marker)
        s_end = len(cur_prompt)
        for nh in ("\n\nConversation History:", "\n\nQuestion", "\n\nError Message:"):
            pos = cur_prompt.find(nh, s_start)
            if pos != -1 and pos < s_end:
                s_end = pos
        schema_body = cur_prompt[s_start:s_end]
        non_schema_tokens = estimate_tokens(sys_txt) + estimate_tokens(cur_prompt[:s_start] + cur_prompt[s_end:])
        schema_budget = max(64, budget - non_schema_tokens)
        shrunk = shrink_schema_text(schema_body, query_text=query_text, target_tokens=schema_budget)
        cur_prompt = cur_prompt[:s_start] + shrunk + cur_prompt[s_end:]

    if estimate_tokens(sys_txt) + estimate_tokens(cur_prompt) <= budget:
        return cur_prompt, sys_txt, True

    # 3. Hard cap remaining prompt (or system prompt if system prompt alone exceeds budget)
    sys_tokens = estimate_tokens(sys_txt)
    if sys_tokens >= budget and sys_txt:
        sys_cap = max(64, (budget // 2) * 4)
        sys_txt = sys_txt[:sys_cap]
        sys_tokens = estimate_tokens(sys_txt)

    rem_tokens = max(32, budget - sys_tokens)
    max_prompt_chars = rem_tokens * 4
    if len(cur_prompt) > max_prompt_chars:
        cur_prompt = cur_prompt[:max_prompt_chars]

    return cur_prompt, sys_txt, True


async def generate_with_context_budget(
    llm: Any,
    prompt: str,
    system_prompt: str | None = None,
    model: str | None = None,
    max_tokens: int = 400,
    num_ctx: int = 8192,
    query_text: str = "",
    on_trim: Callable[[], None] | None = None,
    **kwargs,
) -> str:
    """Enforce prompt + max_tokens <= num_ctx pre-flight and retry once on HTTP 400 context overflow."""
    fitted_prompt, fitted_sys, trimmed = fit_prompt_to_budget(
        prompt, system_prompt, num_ctx=num_ctx, max_tokens=max_tokens, query_text=query_text
    )
    if trimmed:
        logger.warning(
            "Pre-flight context trim applied (num_ctx=%d, max_tokens=%d, est_tokens=%d)",
            num_ctx,
            max_tokens,
            estimate_tokens(fitted_sys) + estimate_tokens(fitted_prompt),
        )
        if on_trim:
            on_trim()

    try:
        return await llm.generate(
            fitted_prompt,
            system_prompt=fitted_sys,
            model=model,
            max_tokens=max_tokens,
            **kwargs,
        )
    except Exception as err:
        if not is_context_length_error(err):
            raise
        smaller_ctx = max(512, (num_ctx + max_tokens) // 2)
        retry_prompt, retry_sys, _ = fit_prompt_to_budget(
            fitted_prompt, fitted_sys, num_ctx=smaller_ctx, max_tokens=max_tokens, query_text=query_text
        )
        logger.warning(
            "Context-length error caught (%s); retrying once with trimmed prompt (target_ctx=%d)",
            err,
            smaller_ctx,
        )
        if on_trim:
            on_trim()
        return await llm.generate(
            retry_prompt,
            system_prompt=retry_sys,
            model=model,
            max_tokens=max_tokens,
            **kwargs,
        )
