FEW-SHOT EXAMPLE — REFLECT

Input summary:
- User spent the last session tightening background tool selection and running focused pytest checks.
- Existing reflections already mention queue noise; avoid duplicates.

Return JSON only:
{
  "reflections": [
    {
      "title": "Reduce weak-model tool drift",
      "description": "Background modes still overexpose tools relative to the task. Compact mode-specific selection lowers parsing errors and keeps the prompt aligned with the actual tool schemas.",
      "category": "архитектура",
      "quality": "normal",
      "proposed_task": "Route background mode tools through tool_selector with compact per-mode limits."
    }
  ]
}