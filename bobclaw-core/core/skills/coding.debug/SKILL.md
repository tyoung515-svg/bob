---
id: coding.debug
version: 1
summary: 'Debug: reproduce, narrow, fix the root cause, verify'
faces:
- builder
- fixer
- orchestrator
required_tools: []
---
1. Reproduce the failure and keep the exact error text or wrong output.
2. Narrow it: search for the message or symbol, read the code path, compare with what the input should do. Form one hypothesis at a time and test it.
3. Fix the root cause with the smallest change. Do not paper over it with a special case unless the owner wants a workaround.
4. Re-run the reproduction, then the nearby tests.
5. Report the cause in one sentence, the fix, and the evidence it is fixed.
