FILE OPERATIONS:

1. CREATE (content is ARRAY OF STRINGS, each element = one line):
   ```json
   {{"tool": "write_file", "args": {{"path": "file.py", "content": ["import os", "", "def main():", "    print('hello')"]}}}}
   ```

2. EDIT (read_file first, then replace — old copied EXACTLY from content):
   ```json
   {{"tool": "replace_in_file", "args": {{"path": "file.py", "old": "def old():\n    pass", "new": "def new():\n    return 42"}}}}
   ```

3. MULTIPLE REPLACEMENTS:
   ```json
   {{"tool": "multi_replace_in_file", "args": {{"path": "file.py", "replacements": [{{"old": "A", "new": "B"}}, {{"old": "C", "new": "D"}}]}}}}
   ```

4. INSERT at line:
   ```json
   {{"tool": "insert_at_line", "args": {{"path": "file.py", "line": 5, "content": ["import os"]}}}}
   ```

Rules: read_file before replace. Resolve paths against the configured workspace; in Python code use FORWARD slashes, for example 'source/file.py'.
