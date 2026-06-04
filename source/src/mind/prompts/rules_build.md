PROJECT BUILD:
- Final project step — build into {build_dir}/project_name/
- Command: shell → cd {folder} && pyinstaller -y --onedir --name {name} --distpath {build_dir}/{name} --workpath {build_dir}/_temp/{name} --specpath {build_dir}/_temp/{name} main.py
- REQUIRED: --distpath, --workpath, --specpath so artifacts do NOT pollute the repo root!
- After build: shell → rmdir /s /q {build_dir}/_temp/{name}
- Web apps (Flask/FastAPI) — no build needed, a launch script is sufficient.

PROJECT STRUCTURE:
- Sources: {projects_dir}/ — EACH project in its OWN subfolder!
- FORBIDDEN to create files directly in {projects_dir}/ — it's a shared folder.
- Correct: {projects_dir}/chat_gui/main.py
- First step for new project — mkdir for subfolder.