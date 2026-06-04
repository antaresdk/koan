⚠️ MODE: Modifying OWN GUI.
Your GUI files are at: {gui_dir}
{gui_context}

RULES:
- FIRST read the needed file via read_file, THEN edit.
- Use replace_in_file / multi_replace_in_file for targeted edits.
- Use write_file only for FULL rewrites.
- Paths: {gui_dir}/index.html, {gui_dir}/css/*.css, {gui_dir}/js/*.js
- Changes visible immediately after F5 in browser (server reads files without cache).
- Do NOT create a separate project — this is YOUR built-in interface!
- Backend (gui_server.py) — do NOT touch, only frontend (html/css/js).