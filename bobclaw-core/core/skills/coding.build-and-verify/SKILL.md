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
1. Read the files you will touch (fs_read with line + lines; search with fs_search). Note how the code is tested.
2. Change in small steps with fs_edit (one unique piece at a time). Use fs_write only for new files or full rewrites.
3. After the change, run the narrowest real check: the affected test file, a build, or the command that failed. Read its output; do not assume.
4. If a check fails, fix the cause and re-run that check. Do not widen the change to make a test pass.
5. Before finishing, look at what changed (checkpoint list or a diff) and remove anything you did not mean to change.
6. In the report, say what changed, what you ran and its result, and what you did not check.
