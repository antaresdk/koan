"""
UniversalIndex — Этап B3: Hash-based incremental RAG index over KoanDescriptors.

Wraps EmbeddingProvider + VectorIndex from vector_store.py with:
  - SHA-256 content hashes (skip re-embedding unchanged content)
  - Multi-source indexing: entities, tools, plugins, entity types
  - Descriptor-based text via KoanDescriptor.index_text
  - smart_reindex(): O(N) hash comparison, O(changed) embedding calls
  - Reverse lookup: vector_meta (type_id, entry_id) → descriptor ref

Ref format:
  - "entity:reflections:42"   → type_id="reflections",      entry_id=42
  - "tool:read_file"          → type_id="__tool",            entry_id=crc32("read_file")
  - "plugin:web_search"       → type_id="__plugin",          entry_id=crc32("web_search")
  - "type:skills"             → type_id="__type",            entry_id=crc32("skills")

Usage:
    from universal_index import UniversalIndex
    from vector_store import EmbeddingProvider, VectorIndex
    from descriptor import DescriptorBuilder

    uidx = UniversalIndex(db, embedding_provider, vector_index)
    desc = DescriptorBuilder().from_entity(entry, type_def)
    changed = uidx.index(desc)               # True if actually embedded
    results = uidx.search("python async")     # semantic search
    stats = uidx.smart_reindex(descriptors)   # incremental reindex
"""
from __future__ import annotations

import hashlib
import time
import zlib
from typing import Any, Callable, Dict, List, Optional


# ════════════════════════════════════════════
#  Constants
# ════════════════════════════════════════════

# Minimum text length to bother embedding
MIN_TEXT_LENGTH = 5

# Maximum batch size for embedding API calls
MAX_EMBED_BATCH = 32

# Default search parameters
DEFAULT_TOP_K = 10
DEFAULT_MIN_SCORE = 0.25

# Synthetic type_id prefixes for non-entity descriptors
_SYNTHETIC_PREFIX = "__"


# ════════════════════════════════════════════
#  Helpers
# ════════════════════════════════════════════

def _content_hash(text: str) -> str:
    """SHA-256 of text, truncated to 16 hex chars (64 bits — sufficient for dedup)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _ref_to_vec_key(ref: str) -> tuple[str, int]:
    """Convert a descriptor ref to (type_id, entry_id) for vector_meta storage.

    Entity refs are mapped directly:
        "entity:reflections:42" → ("reflections", 42)

    Non-entity refs use synthetic type_id and CRC32-based entry_id:
        "tool:read_file"    → ("__tool",   crc32("read_file") & 0x7FFFFFFF)
        "plugin:web_search" → ("__plugin", crc32("web_search") & 0x7FFFFFFF)
        "type:skills"       → ("__type",   crc32("skills") & 0x7FFFFFFF)
    """
    parts = ref.split(":", 2)
    if len(parts) == 3 and parts[0] == "entity":
        try:
            return parts[1], int(parts[2])
        except (ValueError, IndexError):
            pass
    # Non-entity or fallback
    if len(parts) >= 2:
        kind = parts[0]
        name = ":".join(parts[1:])
        return f"__{kind}", zlib.crc32(name.encode()) & 0x7FFFFFFF
    return "__unknown", zlib.crc32(ref.encode()) & 0x7FFFFFFF


def _vec_key_to_ref(type_id: str, entry_id: int, db=None) -> str:
    """Best-effort reverse: (type_id, entry_id) → descriptor ref.

    For entities (type_id without __ prefix): reconstruct directly.
    For synthetic keys (__tool, __plugin, __type): look up in index_hashes via db.
    """
    if not type_id.startswith(_SYNTHETIC_PREFIX):
        return f"entity:{type_id}:{entry_id}"
    # Reverse lookup through index_hashes
    if db is not None:
        info = db.hash_reverse_lookup(type_id, entry_id)
        if info:
            return info["ref"]
    # Fallback: return synthetic ref (won't match original but still unique)
    return f"{type_id.lstrip('_')}:?:{entry_id}"


# ════════════════════════════════════════════
#  UniversalIndex
# ════════════════════════════════════════════

class UniversalIndex:
    """Hash-based incremental RAG index over KoanDescriptors.

    Wraps EmbeddingProvider + VectorIndex with content-hash tracking
    to skip re-embedding unchanged content. Supports entities, tools,
    plugins, and entity types — any source with a KoanDescriptor.

    Thread-safe: delegates locking to VectorIndex and KoanDatabase.
    """

    def __init__(self, db, embedding_provider, vector_index):
        """
        Args:
            db:                KoanDatabase instance (for index_hashes table)
            embedding_provider: EmbeddingProvider from vector_store
            vector_index:      VectorIndex from vector_store (or None if unavailable)
        """
        self._db = db
        self._embedder = embedding_provider
        self._index = vector_index
        self._ready = vector_index is not None

    @property
    def ready(self) -> bool:
        return self._ready

    # ── Single Descriptor ──

    def index(self, descriptor) -> bool:
        """Index a single KoanDescriptor. Returns True if embedding was updated.

        Compares SHA-256 of index_text with stored hash.
        Skips embedding if content unchanged (hash match).
        """
        if not self._ready:
            return False

        text = descriptor.index_text
        if not text or len(text) < MIN_TEXT_LENGTH:
            return False

        chash = _content_hash(text)

        # Check stored hash — skip if unchanged
        stored = self._db.hash_get(descriptor.kind, descriptor.ref)
        if stored == chash:
            return False

        # Embed
        embeddings = self._embedder.embed([text])
        if not embeddings or not embeddings[0]:
            return False

        # Store in vector index
        type_id, entry_id = _ref_to_vec_key(descriptor.ref)
        self._index.add(
            type_id=type_id,
            entry_id=entry_id,
            embedding=embeddings[0],
            title=descriptor.short[:200],
            text_preview=text[:300],
        )

        # Update hash (with reverse-lookup keys)
        self._db.hash_set(
            descriptor.kind, descriptor.ref, chash,
            idx_type_id=type_id, idx_entry_id=entry_id,
        )
        return True

    # ── Batch Indexing ──

    def index_batch(self, descriptors: list, *,
                    progress_fn: Optional[Callable[[int, int], None]] = None) -> Dict[str, int]:
        """Index multiple descriptors with batched embedding.

        Groups descriptors by need-to-embed (hash changed), embeds in batches.

        Args:
            descriptors: List of KoanDescriptor objects
            progress_fn: Optional callback(current, total)

        Returns:
            {"indexed": N, "skipped": N, "failed": N}
        """
        if not self._ready:
            return {"indexed": 0, "skipped": 0, "failed": len(descriptors)}

        total = len(descriptors)
        indexed = 0
        skipped = 0
        failed = 0

        # Phase 1: filter — which descriptors need re-embedding?
        to_embed: list[tuple] = []  # (descriptor, text, content_hash)
        for i, desc in enumerate(descriptors):
            text = desc.index_text
            if not text or len(text) < MIN_TEXT_LENGTH:
                skipped += 1
                if progress_fn:
                    progress_fn(i + 1, total)
                continue

            chash = _content_hash(text)
            stored = self._db.hash_get(desc.kind, desc.ref)
            if stored == chash:
                skipped += 1
                if progress_fn:
                    progress_fn(i + 1, total)
                continue

            to_embed.append((desc, text, chash))

        # Phase 2: batch embed
        batch_descs = []
        batch_texts = []
        batch_hashes = []
        processed = total - len(to_embed)

        for desc, text, chash in to_embed:
            batch_descs.append(desc)
            batch_texts.append(text)
            batch_hashes.append(chash)

            if len(batch_texts) >= MAX_EMBED_BATCH:
                n = self._flush_batch(batch_descs, batch_texts, batch_hashes)
                indexed += n
                failed += len(batch_descs) - n
                processed += len(batch_descs)
                if progress_fn:
                    progress_fn(processed, total)
                batch_descs = []
                batch_texts = []
                batch_hashes = []

        # Final batch
        if batch_texts:
            n = self._flush_batch(batch_descs, batch_texts, batch_hashes)
            indexed += n
            failed += len(batch_descs) - n

        if progress_fn:
            progress_fn(total, total)

        return {"indexed": indexed, "skipped": skipped, "failed": failed}

    def _flush_batch(self, descs: list, texts: list, hashes: list) -> int:
        """Embed a batch and store results. Returns count of successfully indexed."""
        embeddings = self._embedder.embed(texts)
        if not embeddings:
            return 0

        count = 0
        for i, emb in enumerate(embeddings):
            if emb and i < len(descs):
                desc = descs[i]
                type_id, entry_id = _ref_to_vec_key(desc.ref)
                self._index.add(
                    type_id=type_id,
                    entry_id=entry_id,
                    embedding=emb,
                    title=desc.short[:200],
                    text_preview=texts[i][:300],
                )
                self._db.hash_set(
                    desc.kind, desc.ref, hashes[i],
                    idx_type_id=type_id, idx_entry_id=entry_id,
                )
                count += 1
        return count

    # ── Remove ──

    def remove(self, ref: str) -> bool:
        """Remove a descriptor from the index by ref. Returns True if removed."""
        if not self._ready:
            return False

        type_id, entry_id = _ref_to_vec_key(ref)
        self._index.remove(type_id, entry_id)

        # Determine kind from ref
        kind = ref.split(":", 1)[0] if ":" in ref else "unknown"
        return self._db.hash_remove(kind, ref)

    # ── Search ──

    def search(self, query: str, *,
               top_k: int = DEFAULT_TOP_K,
               min_score: float = DEFAULT_MIN_SCORE,
               kind_filter: str = "") -> List[Dict[str, Any]]:
        """Semantic search across all indexed descriptors.

        Args:
            query: Search text
            top_k: Maximum results
            min_score: Minimum cosine similarity (0–1)
            kind_filter: Filter by descriptor kind ("entity", "tool", "plugin", "type")

        Returns:
            List of {"ref", "kind", "score", "title", "text_preview"} dicts,
            sorted by descending score.
        """
        if not self._ready or not query or not query.strip():
            return []

        embeddings = self._embedder.embed([query.strip()])
        if not embeddings or not embeddings[0]:
            return []

        # Map kind_filter to type_filter for VectorIndex
        type_filter = None
        if kind_filter:
            if kind_filter == "entity":
                type_filter = None  # entities use real type_ids, can't filter to one
            else:
                type_filter = f"__{kind_filter}"

        raw = self._index.search(
            query_embedding=embeddings[0],
            top_k=top_k,
            min_score=min_score,
            type_filter=type_filter,
        )

        results = []
        for r in raw:
            rtype = r.get("type", "")
            entry_id = r.get("entry_id", 0)
            ref = _vec_key_to_ref(rtype, entry_id, db=self._db)

            # Derive kind from ref
            kind = ref.split(":", 1)[0] if ":" in ref else "unknown"

            # Apply kind_filter for entities (couldn't filter at VectorIndex level)
            if kind_filter == "entity" and kind != "entity":
                continue
            if kind_filter and kind_filter != "entity" and kind != kind_filter:
                continue

            results.append({
                "ref": ref,
                "kind": kind,
                "score": r.get("score", 0),
                "title": r.get("title", ""),
                "text_preview": r.get("text_preview", ""),
            })

        return results

    # ── Smart Reindex ──

    def smart_reindex(self, descriptors: list, *,
                      prune_stale: bool = True,
                      progress_fn: Optional[Callable[[int, int], None]] = None,
                      ) -> Dict[str, Any]:
        """Incremental reindex: only embed changed/new, optionally prune stale.

        1. Hash-compare each descriptor → skip unchanged
        2. Embed only new/changed in batches
        3. If prune_stale: remove index entries whose refs are no longer in descriptors

        Args:
            descriptors: Complete list of current KoanDescriptors (all sources)
            prune_stale: Remove entries that are no longer in the descriptor set
            progress_fn: Optional callback(current, total)

        Returns:
            {"indexed": N, "skipped": N, "failed": N, "pruned": N, "total": N,
             "elapsed_ms": N}
        """
        t0 = time.monotonic()

        # Phase 1+2: index_batch handles hash comparison and batched embedding
        result = self.index_batch(descriptors, progress_fn=progress_fn)

        # Phase 3: prune stale entries
        pruned = 0
        if prune_stale and self._ready:
            current_refs: set[str] = set()
            for desc in descriptors:
                current_refs.add(desc.ref)

            stored = self._db.hash_list()
            for entry in stored:
                ref = entry["ref"]
                if ref not in current_refs:
                    self.remove(ref)
                    pruned += 1

        elapsed = int((time.monotonic() - t0) * 1000)

        return {
            "indexed": result["indexed"],
            "skipped": result["skipped"],
            "failed": result["failed"],
            "pruned": pruned,
            "total": len(descriptors),
            "elapsed_ms": elapsed,
        }

    # ── Stats ──

    def stats(self) -> Dict[str, Any]:
        """Index statistics."""
        if not self._ready:
            return {"ready": False}

        hashes = self._db.hash_list()

        # Count by kind
        by_kind: Dict[str, int] = {}
        for h in hashes:
            k = h["kind"]
            by_kind[k] = by_kind.get(k, 0) + 1

        return {
            "ready": True,
            "total_indexed": len(hashes),
            "by_kind": by_kind,
            "vector_count": self._index.count() if self._index else 0,
        }

    # ── Clear ──

    def clear(self, kind: str = "") -> int:
        """Clear index entries. Filter by kind if specified.

        Args:
            kind: "entity", "tool", "plugin", "type", or "" for all.

        Returns:
            Number of entries removed.
        """
        if not self._ready:
            return 0

        if kind:
            # Remove only entries of this kind
            entries = self._db.hash_list(kind)
            for entry in entries:
                type_id, entry_id = _ref_to_vec_key(entry["ref"])
                self._index.remove(type_id, entry_id)
            return self._db.hash_clear(kind)
        else:
            self._index.clear()
            return self._db.hash_clear()
