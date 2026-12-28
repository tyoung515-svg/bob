---
id: bob.orientation
version: 1
summary: 'Where a request belongs in Bob: chat, workspace, PC, workflow, skill or
  memory'
faces: all
required_tools: []
---
Pick the smallest part of Bob that does the job, then do it.

- **Answer or decide in chat** when nothing needs to be built or run.
- **The owner's own folders and repos on Windows** → PC tools: pc_search to find, pc_read with line ranges to read, pc_edit for a targeted change, pc_run for commands. Read before you edit.
- **A new app or an isolated build** → a Builder workspace (workspace_create), where fs_* tools, shell_run and checkpoints work.
- **A registered project you only need to read** → project_files_search / project_files_read / project_git.
- **Several stages, review, or unattended work** → a workflow (workflows_catalog, then workflows_propose). Small jobs that only need a second pair of hands → delegate.
- **A procedure that worked and will come up again** → a skill (skill_manage). **A preference or decision of the owner** → memory_save.

Extending Bob itself means one of these same parts: a workflow, a skill, a face prompt in the lane profiles folder, or a linked engine. Say which one you are changing and why, then change it.
