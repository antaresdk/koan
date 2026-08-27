"""intent_matcher.py — RG-6: NL-запрос → CapabilityCandidate.

Lightweight matcher: токен-overlap + substring scoring по `goal_aliases`.
Embeddings можно подключить через optional encoder (DI), иначе fallback
на токенный matcher (no extra deps).

API:
  match(em, query, *, top_n=5, encoder=None) → list[CapabilityCandidate]
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Sequence

from capability_library import list_capabilities


# Encoder: str → list[float] (embedding). Optional DI.
EncoderFn = Callable[[str], Sequence[float]]


@dataclass(frozen=True, slots=True)
class CapabilityCandidate:
    capability_id: str
    score: float
    matched_alias: str
    reason: str  # "alias_substring" | "alias_tokens" | "alias_embedding"


_TOKEN_RE = re.compile(r"[\w]+", re.UNICODE)
_STOP_TOKENS = {
    "a", "an", "the", "to", "in", "on", "at", "of", "for", "and",
    "в", "во", "на", "по", "из", "к", "ко", "с", "со", "у", "над",
    "под", "для", "и", "или", "что", "как",
    # Generic intent verbs should not dominate capability matching.
    "open", "send", "start", "launch", "run", "write",
    "открой", "открыть", "запусти", "запустить", "отправь", "отправить",
    "напиши", "написать", "сделай", "сделать",
}


def _tokenize(text: str) -> List[str]:
    return [t.lower() for t in _TOKEN_RE.findall(text or "") if t]


def _content_tokens(tokens: List[str]) -> List[str]:
    return [token for token in tokens if token not in _STOP_TOKENS]


def _token_score(query_tokens: List[str], alias_tokens: List[str]) -> float:
    """Jaccard-like с лёгким бонусом за длину покрытия."""
    query_content = _content_tokens(query_tokens)
    alias_content = _content_tokens(alias_tokens)
    if query_content and alias_content:
        query_tokens = query_content
        alias_tokens = alias_content
    if not query_tokens or not alias_tokens:
        return 0.0
    qs = set(query_tokens)
    as_ = set(alias_tokens)
    inter = qs & as_
    if not inter:
        return 0.0
    return len(inter) / max(len(as_), 1)


def _substring_score(query: str, alias: str) -> float:
    q = (query or "").lower().strip()
    a = (alias or "").lower().strip()
    if not q or not a:
        return 0.0
    if a in q:
        return 1.0
    if q in a:
        return 0.85
    return 0.0


def _cosine(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    n = min(len(vec_a), len(vec_b))
    dot = sum(float(vec_a[i]) * float(vec_b[i]) for i in range(n))
    norm_a = sum(float(x) ** 2 for x in vec_a) ** 0.5
    norm_b = sum(float(x) ** 2 for x in vec_b) ** 0.5
    if norm_a <= 0 or norm_b <= 0:
        return 0.0
    return dot / (norm_a * norm_b)


def match(em: Any,
          query: str,
          *,
          top_n: int = 5,
          encoder: Optional[EncoderFn] = None,
          min_score: float = 0.15) -> List[CapabilityCandidate]:
    """Сопоставляет query со всеми capabilities. Returns top-N кандидатов."""
    if not query or not str(query).strip():
        return []
    capabilities = list_capabilities(em)
    if not capabilities:
        return []

    query_str = str(query)
    query_tokens = _tokenize(query_str)
    query_vec: Optional[Sequence[float]] = None
    if encoder is not None:
        try:
            query_vec = encoder(query_str)
        except Exception:
            query_vec = None

    candidates: List[CapabilityCandidate] = []
    for cap in capabilities:
        data = cap.get("data") or {}
        cid = str(data.get("capability_id") or data.get("signature") or "")
        if not cid:
            continue
        aliases = [str(a) for a in (data.get("goal_aliases") or []) if str(a).strip()]
        if not aliases:
            continue

        best_score = 0.0
        best_alias = ""
        best_reason = ""
        for alias in aliases:
            sub_score = _substring_score(query_str, alias)
            tok_score = _token_score(query_tokens, _tokenize(alias))
            local = max(sub_score, tok_score)
            local_reason = "alias_substring" if sub_score >= tok_score else "alias_tokens"

            if encoder is not None and query_vec is not None:
                try:
                    alias_vec = encoder(alias)
                    emb_score = _cosine(query_vec, alias_vec)
                    if emb_score > local:
                        local = emb_score
                        local_reason = "alias_embedding"
                except Exception:
                    pass

            if local > best_score:
                best_score = local
                best_alias = alias
                best_reason = local_reason

        if best_score >= min_score:
            candidates.append(CapabilityCandidate(
                capability_id=cid, score=best_score,
                matched_alias=best_alias, reason=best_reason,
            ))

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates[:max(0, int(top_n))]


__all__ = ["CapabilityCandidate", "EncoderFn", "match"]
