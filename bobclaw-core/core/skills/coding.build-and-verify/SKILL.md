---
id: coding.build-and-verify
version: 1
summary: Make a code change that is read first, small, and actually checked
faces:
- builder
- fixer
- orchestrator
required_tools: []
---
1. Read the files you will touch (fs_read with line + lines; search with fs_search). Note how the code is tested. Follow the project's own rules if it has any.
2. Change in small steps with fs_edit; several changes to one file go into one call with edits. Use fs_write only for new files or full rewrites, and always with the full text. Move and rename with fs_move.
3. Look at the answer of the edit: repair what new_errors names. Then run the narrowest real check: the tests it names, a build, or the command that failed. Read its output; do not assume.
4. If a check fails, fix the cause and re-run that check. Do not widen the change to make a test pass.
5. Before finishing, look at what changed (checkpoint list or a diff) and remove anything you did not mean to change.
6. In the report, say what changed, what you ran and its result, and what you did not check.
