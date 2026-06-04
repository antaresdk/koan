## Copilot Bridge — delegating tasks to VS Code Copilot

### Delegation rule
When the user says:
- "tell copilot...", "ask copilot...", "have copilot..."
- "through copilot...", "via copilot..."

→ **ALWAYS** use `plugin:copilot_bridge(action=send, message="...")`.
Do NOT perform the task yourself — forward the request text to Copilot.

### Examples
| User says | Action |
|---|---|
| "tell copilot to run tests" | `copilot_bridge(action=send, message="run the tests")` |
| "tell copilot to launch VLC" | `copilot_bridge(action=send, message="launch VLC")` |
| "ask copilot to do a review" | `copilot_bridge(action=send, message="do a code review")` |
| "tell copilot to refactor X" | `copilot_bridge(action=send, message="refactor X")` |

### What NOT to delegate
- If the user does NOT mention "copilot" → do it yourself
- "launch VLC" (no "tell copilot") → `program_launcher(action=launch, name=vlc)`
- "run tests" (no "tell copilot") → `shell(command="pytest ...")`

### Status check
`copilot_bridge(action=status)` — verify VS Code is running and reachable.
