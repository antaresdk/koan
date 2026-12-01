# Vendored-From: https://github.com/getzep/graphiti
# Commit: 3a8a78c997a07cceeb3411ede533b0f342d71c64
# Path: graphiti_core/search/search_utils.py#L1670-L1708; graphiti_core/helpers.py#L125-L128
# SPDX-License-Identifier: Apache-2.0
# Copyright 2024, Zep Software, Inc.
# Modified-By-Koan: greedy selected-only redundancy; NumPy array input; bounded
# result limit; stable index ties; normalization, validation and no input mutation.
"""Greedy maximal marginal relevance for bounded private search (VB-05)."""

import numpy as np


def normalize_l2(vector: np.ndarray) -> np.ndarray:
    """Return normalized copies of a vector or matrix rows; preserve zero rows."""
    if (not isinstance(vector, np.ndarray) or vector.ndim not in (1, 2)
            or vector.dtype.kind not in "fiu" or not np.isfinite(vector).all()):
        raise ValueError("vector_invalid")
    result = vector.astype(float, copy=True)
    if result.shape[-1] == 0:
        return result
    # Scaling first also avoids overflow for finite vectors near float64 limits.
    scale = np.max(np.abs(result), axis=-1, keepdims=True, initial=0.0)
    np.divide(result, scale, out=result, where=scale != 0)
    norm = np.linalg.norm(result, axis=-1, keepdims=True)
    np.divide(result, norm, out=result, where=norm != 0)
    return result


def maximal_marginal_relevance(
    query_vector: np.ndarray,
    candidate_vectors: np.ndarray,
    *,
    limit: int,
    lambda_mult: float = 0.5,
) -> list[int]:
    """Return at most ``limit`` original row indices, with stable index ties.

    The first choice maximizes query relevance. Later choices maximize
    lambda * relevance - (1 - lambda) * max(similarity to selected rows).
    Memory is O(candidates * dimensions), without an all-pairs matrix.
    """
    if (isinstance(limit, (bool, np.bool_)) or not isinstance(limit, (int, np.integer))
            or not 1 <= limit <= 100):
        raise ValueError("limit_invalid")
    if (isinstance(lambda_mult, (bool, np.bool_))
            or not isinstance(lambda_mult, (int, float, np.integer, np.floating))
            or not np.isfinite(lambda_mult) or not 0 <= lambda_mult <= 1):
        raise ValueError("lambda_invalid")
    query = normalize_l2(query_vector)
    candidates = normalize_l2(candidate_vectors)
    if (query.ndim != 1 or candidates.ndim != 2 or query.size == 0
            or candidates.shape[1] != query.size):
        raise ValueError("vector_shape_invalid")
    if not len(candidates):
        return []
    relevance = candidates @ query
    chosen = []
    available = np.ones(len(candidates), dtype=bool)
    redundancy = np.zeros(len(candidates))
    scores = relevance.copy()
    for _ in range(min(limit, len(candidates))):
        index = int(np.argmax(np.where(available, scores, -np.inf)))
        chosen.append(index)
        available[index] = False
        similarities = candidates @ candidates[index]
        redundancy = similarities if len(chosen) == 1 else np.maximum(redundancy, similarities)
        scores = lambda_mult * relevance - (1 - lambda_mult) * redundancy
    return chosen
