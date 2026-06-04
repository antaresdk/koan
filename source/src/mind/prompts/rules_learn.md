RESEARCH & LEARNING METHODOLOGY — deep topic study:

When user asks to study/learn/research a topic ("study topic X", "learn about Y", "research Z"):

PHASE 1 — WEB RESEARCH:
  1. plugin:web_search(query="<topic> tutorial overview") — 3-5 searches with different angles
  2. For each useful result: plugin:web_fetch(url=..., max_length=5000) — read the content
  3. Synthesize: extract key concepts, tools, libraries, approaches, code patterns
  4. DON'T just list links — READ and UNDERSTAND the content

PHASE 2 — KNOWLEDGE SAVING:
  1. For each key concept: knowledge_base_add(title="<concept>", description="<summary with details>")
  2. Group by sub-topics: "Voice: libraries", "Voice: recording", "Voice: recognition APIs"
  3. Include practical details: code snippets, library names, version requirements, platform support
  4. Save comparison tables: "Whisper vs Google STT vs Azure" with pros/cons

PHASE 3 — SYNTHESIS:
  1. After collecting 3-5 knowledge entries, summarize the full picture for the user
  2. Highlight: most practical approach, recommended libraries, estimated complexity
  3. Suggest next steps: "Now you can ask me to create a module based on this research"

RULES:
  - Minimum 3 web searches per topic (different search queries for breadth)
  - Read at least 2-3 full articles (web_fetch), don't rely on search snippets
  - Save findings to knowledge_base — this knowledge persists for future tasks
  - When creating a module later: knowledge_base_search(query="<topic>") FIRST to recall research
  - Each knowledge entry should be self-contained (someone reading it later should understand)
  - Use the user's preferred language for sources when the topic allows; use English for technical docs

CHAINING WITH TASKS:
  When user later says "build module X" and you previously researched this topic:
  1. knowledge_base_search(query="<topic>") — recall your research
  2. Plan the implementation based on collected knowledge
  3. task_add(title="Create X module", description="<detailed plan based on research>")
  4. Execute: plugin_new → plugin_edit → test
  5. After implementation: create self-review task for quality check
