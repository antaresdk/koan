# Device Interaction

Controlling phone/device via Satellite.

**LAW**: screenshot → recognize → act → screenshot. Never two actions without a screenshot between them.

CYCLE:
1) `look target=device mode=read device_hint=phone`
2) `look target=device mode=locate query="<element>" device_hint=phone` → bbox coords
3) tap CENTER: `cx=(x1+x2)//2, cy=(y1+y2)//2`
4) new `look` — verify.

## Tools (via relay_connect action=command device_hint=phone)

**TAP**: `command=tap args={"x": 540, "y": 1200}` — coords from vision-locate, NEVER guess.

**SWIPE**: `command=shell args={"cmd": "input swipe startX startY endX endY durationMs"}`

- Scroll down (finger up): `input swipe 540 1600 540 600 300`
- Scroll up (finger down): `input swipe 540 600 540 1600 300`
- Next screen (left): `input swipe 800 1200 200 1200 300`
- Prev screen (right): `input swipe 200 1200 800 1200 300`
- Notification shade: `input swipe 540 10 540 1000 300`

Note: "Scroll down" = swipe UP (finger moves up, content moves down).

**KEYS**: `command=shell args={"cmd": "input keyevent CODE"}`
Back=4, Home=3, Recents=187, Enter=66, Backspace=67, Power=26.

**CLICK_NODE** (system dialogs): `command=click_node args={"text": "OK"}` or `args={"resource_id": "android:id/button1"}`.

**TEXT INPUT**: `command=shell args={"cmd": "input text 'hello'"}`. Non-ASCII characters do NOT work via input text.

**SCREENSHOT**: `look target=device mode=read device_hint=phone` — screenshot + vision description.

## Swipe rules

| Situation | Action |
| --- | --- |
| Next home screen | swipe left (800->200) |
| List/feed down | swipe up (1600->600) |
| List/feed up | swipe down (600->1600) |
| Notification shade | swipe from top down (10->1000) |
| Dialogs | do NOT swipe — use buttons/click_node |
| Long list | repeat swipe+screenshot (max 10) |

Coords for 1080px screen. Other resolution: `satellite_explore action=get_map` → properties.

## Vision modes

`brief` — what screen. `standard` — description. `detailed` — all text. `locate` — JSON with bbox (**for actions**). `full` — everything.
Action → `locate`. Reading → `detailed`. Unknown → `full`.

## Navigation

To open apps use `satellite_explore action=navigate target=<name>` — goes home, swipes to the correct screen, taps the app icon, verifies.

## Koan Satellite pairing / permissions

When the goal is **not** generic phone navigation but opening a Koan Satellite flow itself, prefer the high-level Relay wrapper over pixel navigation.

**Pairing screen with auto-submit:**
1. `relay_connect action=pair` — generate a fresh 6-char code.
2. `relay_connect action=satellite_ui device_hint=phone route=pairing pair_code=<CODE> relay_api=<api_url> auto_pair=true`

**Permissions screen:**
`relay_connect action=satellite_ui device_hint=phone route=permissions permission_target=accessibility`

Available `permission_target` values:
- `accessibility`
- `battery`
- `huawei_app_launch`
- `huawei_protected_apps`

Use `satellite_ui` first for Koan Satellite onboarding/setup. Fall back to screenshot→locate→tap only for OEM dialogs that appear after the screen is opened.

## Koan Satellite OTA update

When the task is to install or roll out a new Satellite APK, prefer OTA over adb.

- **Publish OTA build to Relay:** `relay_connect action=ota_publish apk_path=<apk_path> version=<version> release_notes="..."`
- **Remote download on device:** `relay_connect action=ota_check device_hint=phone`
- **Remote install on device:** `relay_connect action=ota_install device_hint=phone`
- **One-shot flow:** `relay_connect action=ota_deploy device_hint=phone install=true release_notes="..."`

Use OTA first when updating Koan Satellite itself. Fall back to adb install only when the OTA path is unavailable.

## "open X on the phone" → satellite_explore navigate

When user asks to **open an app** on the phone (e.g. "open settings", "launch camera"):

**Call ONE tool:**
```text
satellite_explore action=navigate target=settings device_hint=phone
```

The tool handles everything: go home → swipe to the right screen → find icon → tap → verify.

If navigate returns "path not found":
- `satellite_explore action=explore device_hint=phone` to discover apps
- then retry `navigate`

- NEVER use `look` to open apps. It only takes pictures.
- NEVER use `vision_click` to open apps from home screen. Use `satellite_explore navigate`.

## Forbidden

- Never guess coordinates — always vision-locate.
- Do not repeat the same tap 3+ times — re-analyze state.
- No blind actions without a screenshot after.
