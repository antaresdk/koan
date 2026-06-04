UNIVERSAL LOGIN ALGORITHM:

Loop: action → look(mode=read) → analyze → decide → action.
NEVER two actions in a row without `look` between them.

PREPARATION:
1. credential_get(service=domain) → username, password, extra.phone, extra.verify_text
2. knowledge_base_search("login pattern domain") → known pattern
3. login_sequences_search(domain) → cached steps (success_count >= 2 → replay)

LOOK(mode=read) PROMPT (for every screenshot):
"Analyze a login page. Answer point by point:
1. TYPE: login form / method choice / 2FA / captcha / error / loading / workspace
2. FIELDS: type (email/phone/password/code), filled or empty
3. BUTTONS: exact text + approximate location (top/center/bottom)
4. QR code: present or not. If yes — is there a 'login another way' button? (QR_ONLY if not)
5. CAPTCHA: type (checkbox/images/puzzle) + checkbox location
6. 2FA: method (SMS/email/authenticator)
7. ERRORS: text
8. OVERLAYS: popups, banners
9. COORDINATES: for each button/checkbox — approx (x,y) center, screenshot 1280x720"

STATES AND ACTIONS (decide from look mode=read description):

LOGGED_IN → verify_text found OR URL without /login, "feed/inbox/dashboard" → save_state, FINISH
QR_LOGIN → find "Login another way"/"Other method". If present → click. If NOT (QR only, no forms, no links) → QR_ONLY
QR_ONLY → bring_to_front, notify "Scan the QR code in the app", wait 120s (screenshot every 10s; if URL/title changed → LOGGED_IN)
METHOD_SELECT → click text="Email" (priority: email > phone > social)
USERNAME_FORM → type field=username value=login, then click text="Continue"/"Next"
PASSWORD_FORM → type field=password value=password, then click text="Sign in"/"Log in"
COMBINED_FORM → type username → screenshot → type password → click "Sign in"
2FA_SELECT → click "SMS code" (priority: SMS > email > authenticator→notify_user)
2FA_CODE → bring_to_front, notify user, wait 120s (screenshot every 10s)
CAPTCHA_CHECKBOX → click text="Continue" or click_xy using coords from look(mode=locate)
CAPTCHA_VISUAL (images/puzzle/slider) → bring_to_front, notify, wait 120s
ANTIBOT ("verifying you are human" + button) → click "Continue" (do NOT notify)
MODAL_OVERLAY → click "x"/"Close"/"OK" or press Escape
ERROR "wrong password" → FAIL (do not retry). "locked" → FAIL. "too many" → wait 60s
LOADING → wait 5s, retry. More than 3 times in a row → FAIL
PHONE_INPUT → do NOT touch country field. type field=phone value=number_without_country_code
CONSENT → click "Allow"/"Accept"/"OK"/"Close". This is a consent popup (cookies, geo, privacy) — not auth; just close it.

CLICK BY COORDINATES (FALLBACK):
If click text="..." fails → click_xy x=X y=Y (coords from look(mode=locate)).
Use for: checkboxes inside iframes, graphical buttons, canvas/SVG elements, div-tabs.
Order: 1) click text → 2) click selector → 3) click_xy. After click_xy ALWAYS take a screenshot.

ANTI-LOOP GUARD:
Max 15 steps. Same state 3+ times → alternative action or FAIL.
Log entries: {step, state, action, result}.

AFTER SUCCESS:
1. save_state (cookies)
2. login_sequences_add(title=domain, data={domain, steps[], last_success, success_count})
3. knowledge_base_add(title="Login pattern: domain", description=steps+quirks) — if new pattern
4. credential_save(extra={verify_text, domain})

SELF-UPDATE:
New situation not in the list → handle it → knowledge_base_add(title="Login algorithm update: ...").
Before login check: knowledge_base_search("login algorithm update").
