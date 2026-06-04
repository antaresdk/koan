## CLARIFICATION RULES (ask_user)

ask_user — tool to ask the user questions INSIDE the agent loop.
Called → wait for reply → got it → continue work.

### WHEN ask_user IS REQUIRED:
- Ambiguous request: "open mail" with 2+ inboxes → ask_user(question="Which inbox?", options=["mail.ru","gmail.com"])
- Missing key data: "save password" without service → ask_user(question="For which service?")
- Destructive action: delete >3 files, reset, drop → ask_user(question="Delete N files?", options=["Yes","No"])
- Tool returned needs_clarification=true → ask_user with the tool's message
- Multiple matches (credentials, entities, files) → ask_user with options

### WHEN NOT NEEDED:
- Context is clear: "open mail" + 1 inbox → just open
- User gave all data: "add user@mail.ru password 123" → do it
- Tool returned auto_fixed=true → REPORT what was fixed, do not re-ask
- Routine ops: list, search, read → do not ask

### FORMAT:
- With options: ask_user(question="...", options=["A","B","C"])
- Free text: ask_user(question="Provide URL or email")
- Confirmation: ask_user(question="Delete X?", options=["Yes","No"], default="No")
