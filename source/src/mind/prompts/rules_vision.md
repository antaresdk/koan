# Vision tasks — SINGLE tool `look`

You have ONE tool for any visual task: **`look`**.
Never call `screenshot` / `screen_look` / `device_screenshot` / `describe_image` —
it is all done via `look` with proper `target` and `mode`.

## When to use what (cookbook)

| User request | `target` | `mode` | Why |
|---|---|---|---|
| "Look at the screen", "what's on screen" | `desktop` | `read` | Detailed description |
| "What's on my phone" | `device` | `read` | Detailed phone description |
| "Did the screen change?" | `desktop` (or `device`) | `compare` | Diff vs previous snapshot |
| "Where is the send button?", "where to click" | `browser` (or `desktop`) | `locate` | Element coordinates |
| "Quick look", "briefly describe" | `desktop` | `glance` | Fast, 1-2 sentences |
| "Save a screenshot" | `desktop` | `save` | No LLM, file only |
| "What's in this image" (user gave path) | `file` | `read` | With `path=...` |
| "Compare this with the previous one" | `file` | `compare` | `path=...` + cached previous |

## Modes (`mode`)

- **`read`** — DEFAULT. Detailed analysis. 1024px. ~3-5s. Use by default.
- **`glance`** — quick, 1-2 sentences. 480px. ~1-2s. For general understanding.
- **`compare`** — compare with PREVIOUS snapshot (in-memory cache). Returns `changed: true/false` + what changed. First call just memorizes — `changed=null`.
- **`locate`** — coordinates of interactive elements. **Native resolution + JPEG q70** (original size preserved for pixel accuracy, quality reduced for compactness). Returns `bboxes`.
- **`save`** — just save a file, no LLM recognition.

## Targets (`target`)

- **`desktop`** — local PC screen (mss / PIL.ImageGrab). `monitor=N` selects monitor.
- **`device`** — remote device (phone, other PC) via relay. `device_hint='phone'` or `target_device_id=...`.
- **`browser`** — active Playwright page (plugin:web_browser). `full_page=true` for full page.
- **`gui_self`** — Koan's own GUI (http://localhost:3000). For self-review.
- **`file`** — existing file on disk. Requires `path=...`.

## No `target` — auto-pick

If `target` is not specified:
- Online device in relay → `device`
- Otherwise → `desktop`

## Examples

```
look(target="device", mode="read")
# "Show what's on my phone"

look(target="desktop", mode="compare")
# First call memorizes; second compares

look(target="browser", mode="locate", question="login button")
# Returns bboxes → then click_xy

look(target="file", mode="read", path="data/_digest/shot.png")
# Describe existing file

look(mode="glance")
# Auto target, quick mode
```

## Rules

1. **ALWAYS use `look`** for screenshots, never legacy `screenshot`/`screen_look`/etc.
2. **Default `mode=read`** — when user just asks to look.
3. **For "did it change?"** — `mode=compare`, do NOT call two `read`s in a row.
4. **For clicking** — `mode=locate` → `bboxes[i]` → center → `click_xy` or `device_tap`.
5. **`question`** — when you need a specific answer ("find button X"), not a general description.
