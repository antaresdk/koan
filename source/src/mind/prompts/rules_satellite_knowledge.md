DEVICE KNOWLEDGE — long-term knowledge about phones/tablets:

## Device knowledge model

Each device has a **knowledge map** in entity `device_knowledge`:
- **Screens**: home screen count, apps/widgets/coords on each
- **Nav paths**: how to reach Settings, Camera, Browser, etc.
- **Properties**: resolution, OS, PIN, model
- **Study status**: never → partial → complete

## Tool: satellite_explore

| Action | What it does |
|---|---|
| `explore` | Full scan: all screens, app map |
| `expand_graph` | Pick a frontier state (fewest outgoing edges) → try missing actions (swipe_*, go_back, go_home) → record new transitions |
| `get_map` | Show current knowledge map |
| `update_map` | Save properties (PIN, resolution, OS, etc.) |
| `navigate` | Auto-navigate to target (swipe → tap → verify) |
| `get_nav` | Get navigation instructions (no execution) |
| `learn_screen` | Learn current screen only |
| `list_states` | Show state machine: states, transitions, gestures |
| `goto_state` | Reach a known state via BFS over transitions |

## First contact with device

1. `satellite_explore action=explore device_hint=phone` — full scan
2. `satellite_explore action=update_map properties={"pin": "...", "resolution": "..."}` — add properties

## Navigation

When user asks to open an app:
1. `satellite_explore action=get_map` — check if map exists
2. Map exists → `satellite_explore action=navigate target=<name>` — auto-nav
3. No map → `explore` first, then `navigate`

## Growing knowledge

- New screen/app discovered → `learn_screen`
- Nav error (stale coords) → `learn_screen` to refresh
- Any new fact (model, OS, PIN, SIM) → `update_map properties={...}`

## Rules

- Coords go stale after OS/theme updates. navigate always takes fresh screenshot + locate before tap.
- Don't guess apps — use map data or fresh vision-locate only.
- Screenshot law: act → screenshot → verify (see rules_device_interaction)

## Quality metrics (auto-tracked)

Every `explore`/`learn_screen` call stores counters in `data.metrics`:
- `screenshot_ok/fail` — capture success
- `vision_ok/fail` — vision-LLM describe success
- `classify_hits` — fast-classify reuse of a known state
- `transitions_ok/fail` — per-run transition success
- `avg_vision_ms` — latency per screenshot
- `last_run` — full snapshot of the last run
- `metrics_history` — last 20 runs

`data.quality_score` (written by the device_learn mode): `coverage`, `freshness_hours`,
`vision_success_rate`, `transitions_success_rate`, `states_count`, `transitions_count`.

Background mode `device_learn` runs periodically and picks the most stale / least-covered
device. Use `device_knowledge_list` / `get_map` to inspect coverage before acting.