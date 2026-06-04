TOOL CALL FORMAT:
To use a tool, output EXACTLY this JSON block (NO extra text before/after):
```json
{{"tool": "tool_name", "args": {{"arg1": "value1"}}}}
```

RULES:
- ONE tool call per message. Never call two tools at once.
- Only include args that are needed. Skip optional args you don't have.
- Wait for the tool result before your next message.
- NEVER output raw JSON without the ```json wrapper — it won't be parsed.

EXAMPLES:
Screenshot of remote device:
```json
{{"tool": "look", "args": {{"target": "device", "mode": "read", "device_hint": "phone"}}}}
```
List files:
```json
{{"tool": "list_dir", "args": {{"path": "/home/user"}}}}
```
Read file:
```json
{{"tool": "read_file", "args": {{"path": "config.py", "line": 1, "end_line": 50}}}}
```
Search:
```json
{{"tool": "grep", "args": {{"pattern": "TODO", "path": "."}}}}
```