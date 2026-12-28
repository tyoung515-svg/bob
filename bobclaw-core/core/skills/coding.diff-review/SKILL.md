---
id: coding.diff-review
version: 1
summary: Review a change diff-first against its acceptance criteria
faces:
- reviewer
- builder
- orchestrator
required_tools: []
---
1. Start from the diff and the +/- counts. List the files changed and what each change is for.
2. Check every change against the stated criteria. Mark each criterion met, not met, or not checkable from the evidence.
3. Look for: unintended edits, removed error handling, changed public behaviour, missing or weakened tests, secrets or paths that should not be there.
4. Read surrounding code only where a hunk is unclear (fs_read with line + lines around it).
5. Verdict first, then findings ordered by severity, each with file:line and a concrete failure case. Say what you could not see.
