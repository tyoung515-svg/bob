---
id: bob.skill-authoring
version: 1
summary: When and how to save a reusable skill with skill_manage
faces:
- assistant
- planner
- builder
- orchestrator
required_tools:
- skill_manage
---
Save a skill when a procedure worked, was not obvious, and will come up again (a repo's build steps, a debugging route that paid off, how the owner wants a kind of report). Do not save one-off facts or preferences: those go to memory_save.

A good skill is short and procedural: numbered steps, the tools to use, the checks that prove it worked, and the traps. No story, no task-specific names unless the skill is about that project.

- New: skill_manage(action="create", skill_id="area.name", summary="one line: when to use it", body="...", faces=[...] or omit for all).
- Better version of an existing one: skill_manage(action="patch", skill_id=..., old="...", new="...").
- Tell the owner in one line what you saved or changed. They can delete it any time.
