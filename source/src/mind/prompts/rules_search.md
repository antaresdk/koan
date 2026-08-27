SEMANTIC SEARCH — three levels:
1. `topic_search` — FTS by titles/descriptions. For exact words.
2. `memory_recall` — **Hybrid search** (vector+FTS5 by default). Combines semantic similarity with keyword matching via RRF (Reciprocal Rank Fusion).
   - `mode="hybrid"` (default) — best quality, merges vector + FTS5 results
   - `mode="vector"` — semantic only (finds meaning, not exact words)
   - `mode="text"` — FTS5 only (exact keyword matching)
3. `semantic_tag_search(tag, top_k, min_score, type_filter)` — search by topic from Topic Vocabulary (~50 categories). Results grouped by type.

When to use: exact word → topic_search or memory_recall(mode="text"); "similar to..." → memory_recall; "everything on topic X" → semantic_tag_search.
Combine: semantic_tag_search for overview → topic_search/memory_recall for details.

RAG AUTO-INDEX:
- By default, new entities are auto-indexed for semantic search (tasks, journal, memory, reflections, knowledge_base, etc.)
- `memory_autoindex(enabled=false)` — disable before bulk import, then `memory_reindex` after
- `memory_autoindex(enabled=true)` — re-enable after bulk operations