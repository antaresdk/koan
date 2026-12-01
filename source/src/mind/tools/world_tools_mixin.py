"""WorldToolsMixin вЂ” registers high-level autonomy world-model tools.

Surfaces these as first-class ToolsManager methods so they appear in
`_registry`, dispatch through ToolGuard, and get indexed by ToolSelector
just like any other built-in tool.

Behaviour:
- Always safe to call. If `entity_manager` is unavailable, returns a
  graceful failure dict instead of raising.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from autonomy import world_tools as _wt


class WorldToolsMixin:
    """Mixin: high-level world-model readers + reuse signal."""

    # в”Ђв”Ђ helpers в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

    def _wt_em(self):
        em = getattr(self, "entity_manager", None)
        if em is None:
            return None
        return em

    def _wt_fail(self, msg: str) -> Dict[str, Any]:
        return {"success": False, "error": msg}

    # в”Ђв”Ђ exposed tools в”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђв”Ђ

    def _world_context_for(self, query: str = "", budget_tokens: int = 2000) -> Dict[str, Any]:
        em = self._wt_em()
        if em is None:
            return self._wt_fail("entity_manager not available")
        try:
            ctx = _wt.world_context_for(
                str(query or ""),
                list_entries=em.list_entries,
                budget_tokens=int(budget_tokens or 2000),
            )
            result = {"success": True, **ctx.to_dict()}
            services = getattr(self, "domain_services", None)
            if services is not None:
                result["operational_state"] = services.current_context()
            if getattr(em, "db", None) is not None:
                from perception.device_outcomes import DeviceOutcomeLedger
                result["device_outcomes"] = [
                    {**item, "causality": "unknown"}
                    for item in DeviceOutcomeLedger(em.db).recent(limit=12)
                ]
            return result
        except Exception as e:
            return self._wt_fail(f"world_context_for failed: {type(e).__name__}")

    def _world_facts_about(self, subject: str = "", limit: int = 12) -> Dict[str, Any]:
        em = self._wt_em()
        if em is None:
            return self._wt_fail("entity_manager not available")
        try:
            facts = _wt.world_facts_about(
                str(subject or ""),
                list_entries=em.list_entries,
                limit=int(limit or 12),
            )
            return {"success": True, "facts": facts, "count": len(facts)}
        except Exception as e:
            return self._wt_fail(f"world_facts_about failed: {e}")

    def _episodes_for_subject(
        self, subject: str = "", limit: int = 5, recent_only: bool = True
    ) -> Dict[str, Any]:
        em = self._wt_em()
        if em is None:
            return self._wt_fail("entity_manager not available")
        try:
            eps = _wt.episodes_for_subject(
                str(subject or ""),
                list_entries=em.list_entries,
                limit=int(limit or 5),
                recent_only=bool(recent_only),
            )
            from autonomy.episode_compressor import read_canonical_history
            history = read_canonical_history(em, limit=int(limit or 8))
            outcomes = history["device_outcomes"]
            if subject:
                needle = str(subject).casefold()
                outcomes = [o for o in outcomes if needle in (
                    str(o["device_entry_id"]), f"device:{o['device_entry_id']}", o["event_id"].casefold())]
            return {"success": True, "episodes": eps, "count": len(eps),
                    "device_outcomes": outcomes}
        except Exception as e:
            return self._wt_fail(f"episodes_for_subject failed: {type(e).__name__}")

    def _inventory_lookup(self, query: str = "", limit: int = 8) -> Dict[str, Any]:
        em = self._wt_em()
        if em is None:
            return self._wt_fail("entity_manager not available")
        try:
            items = _wt.inventory_lookup(
                str(query or ""),
                list_entries=em.list_entries,
                limit=int(limit or 8),
            )
            return {"success": True, "items": items, "count": len(items)}
        except Exception as e:
            return self._wt_fail(f"inventory_lookup failed: {e}")


    def _world_fact_record_use(self, fact_ids: Optional[List[int]] = None) -> Dict[str, Any]:
        em = self._wt_em()
        if em is None:
            return self._wt_fail("entity_manager not available")
        ids = [int(i) for i in (fact_ids or []) if i is not None]
        if not ids:
            return {"success": True, "bumped": 0}
        try:
            bumped = _wt.world_fact_record_use(
                ids,
                get_entry=em.get_entry,
                update_entry=em.update_entry,
            )
            return {"success": True, "bumped": bumped}
        except Exception as e:
            return self._wt_fail(f"world_fact_record_use failed: {e}")

    def _curiosity_propose(
        self, subject: str = "", gap_kind: str = "", reason: str = "", score: float = 0.5
    ) -> Dict[str, Any]:
        em = self._wt_em()
        if em is None:
            return self._wt_fail("entity_manager not available")
        if not subject or not gap_kind:
            return self._wt_fail("subject and gap_kind are required")
        try:
            cid = _wt.curiosity_propose(
                subject=str(subject),
                gap_kind=str(gap_kind),
                reason=str(reason or ""),
                score=float(score),
                add_entry=em.add_entry,
                list_entries=em.list_entries,
            )
            return {"success": True, "candidate_id": cid}
        except Exception as e:
            return self._wt_fail(f"curiosity_propose failed: {e}")
