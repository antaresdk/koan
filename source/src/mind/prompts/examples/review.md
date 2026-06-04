FEW-SHOT EXAMPLE — REVIEW

Input summary:
- Reflection proposes a concrete cache improvement and the code surface exists.

Return JSON only:
{
  "verdict": "approved",
  "reason": "The proposal is specific, testable, and maps to an existing code path.",
  "task_title": "Add cache for repeated provider lookups",
  "task_description": "Implement a bounded cache around repeated provider resolution and add regression tests for cache hits and invalidation."
}