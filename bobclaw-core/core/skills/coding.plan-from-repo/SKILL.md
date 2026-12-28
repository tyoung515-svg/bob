---
id: coding.plan-from-repo
version: 1
summary: Plan code work from the real repository, not memory
faces:
- planner
- assistant
required_tools: []
---
1. Look at the repo first: project_git (branch, recent commits, dirty files), project_files_search for the relevant code, project_files_read for the key files.
2. Write the plan at file level: which files change, what each change is, and how it will be checked.
3. Name risks and what is unknown. Keep it to what the task needs.
4. If the work has several independent parts, say which can run in parallel and which agent or workflow fits each.
