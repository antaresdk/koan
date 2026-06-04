DEVICE STATE MACHINE — phone screens are STATES, gestures are TRANSITIONS:

## Concept

- **State** = a unique screen (home_0, home_1, settings, app_chrome, lock, ...). Each state stores: signature (apps/icons), icons list, type, is_stable flag.
- **Transition** = `from_state --action--> to_state`. Action = `swipe_left/right/up/down` or device-specific gesture.
- **Boundary** = `to_state == from_state` (swipe did nothing → end of screens).
- **Stable state** = reachable by a simple action (home via `go_home`). Use as anchor.
- **apps_catalog** = global dict of all icons across screens, auto-filled during `explore`.

## Tools (`satellite_explore`)

| Action | Purpose |
|---|---|
| `explore` | Auto-discover: from current screen swipe LEFT until boundary, then RIGHT from home. Builds states + transitions + apps_catalog. |
| `list_states` | Show all known states + transitions + device gestures |
| `apps_catalog` | List all known apps and which screens they appear on |
| `record_state` | Record current screen as a state (`type=home/settings/lock` for stable, `anchor_action=go_home` for return path) |
| `record_transition` | Execute action (`transition_action=swipe_left` etc) and link from→to |
| `goto_state` | Go to target state via known transitions (BFS) or anchor_action |
| `navigate` | Higher-level: open app by name (uses apps_catalog) |

## Huawei (MAO-LX9N, 1080x2388) gesture presets

Auto-loaded as `device_gestures` when the device is Huawei/Honor/EMUI/HarmonyOS:

- `go_home` — KEYCODE_HOME (goes directly to the main home screen)
- `go_back` — KEYCODE_BACK
- `open_recents` — KEYCODE_APP_SWITCH
- `minimize_app` — swipe up from gesture zone (minimizes app, reveals PREVIOUS screen, NOT necessarily home)
- `shade_open` / `shade_close` — open/close notification shade
- `swipe_left` / `swipe_right` — switch between home screens (mid-screen horizontal swipe)
- `swipe_up` / `swipe_down` — scroll content

**IMPORTANT**: `minimize_app` is NOT `go_home`! Minimizing shows whatever screen was behind the app. Use `go_home` to reliably reach home_0.

## Algorithm: explore screens

1. `satellite_explore action=explore device_hint=phone` — full auto-scan
2. Result: states `home_0`, `home_1`, ... + boundaries `{left: bool, right: bool}` + apps_catalog
3. If swipe_left yields the same screen → boundary detected (no more screens that way)

## Algorithm: navigate to a known state

1. `satellite_explore action=list_states device_hint=phone` — see what states exist
2. `satellite_explore action=goto_state state_id=home_0 device_hint=phone` — auto-route via BFS or anchor

## Rules

- **Always anchor to home before exploring**: `record_transition transition_action=go_home` first.
- **Treat boundary as info**: if `swipe_left` returns same state → record it (`boundary=true`), don't retry.
- **Catalog grows from screens**: every `record_state`/`explore` adds new icons to `apps_catalog` automatically.
- **Stable states are anchors**: home/settings/lock — mark them `type=home` etc, set `anchor_action=go_home`.
- **One transition at a time**: `record_transition` does action + screenshot + state-match. Don't chain manually.

## Intent mapping (call satellite_explore)

- "explore screens" / "map all screens" / "walk all screens" → `action=explore`
- "what apps are installed" / "list apps on the phone" → `action=explore` first, then `action=apps_catalog`
- "show states" / "state map" → `action=list_states`
- "go to home" / "open settings" (settings already known) → `action=goto_state state_id=...`
