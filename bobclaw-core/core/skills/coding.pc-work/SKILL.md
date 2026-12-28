---
id: coding.pc-work
version: 1
summary: Work in the owner's folders on this Windows PC cleanly
faces:
- assistant
- planner
- builder
required_tools: []
---
1. Find before reading: pc_list for a folder, pc_search for text or file names (glob narrows it). Do not use pc_run just to search.
2. Read only what you need: pc_read with offset/limit by line.
3. Change with pc_edit (old -> new, unique). Use pc_write only for new files.
4. Run checks with pc_run in the repo folder and read the result.
5. Report the files changed and the checks run. Never touch credentials, browser profiles or Bob's own keys.
