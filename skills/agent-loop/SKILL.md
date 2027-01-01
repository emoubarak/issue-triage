---
name: agent-loop
description: Triage the open GitHub issues of your repositories against the current code (done, partial, not started, obsolete, duplicate), find similar issues before filing one, estimate work, or run the loop that opens pull requests for simple issues.
license: MIT
---

# agent-loop

Run `agent-loop --help`, then `agent-loop <module> --help`: that is the reference.

| Need | Command |
|---|---|
| Check the installation | `agent-loop doctor --json` |
| Triage everything configured (read only) | `agent-loop run` |
| Triage some issues | `agent-loop triage --repo owner/name 12 15` |
| Look for an existing issue before filing one | `agent-loop similar "title"` |
| See what would be closed | `agent-loop close` |
| Fix simple issues, one pull request each | `agent-loop loop --dry` first |
| Review the loop's pull requests | `agent-loop review --dry` first |

GitHub writes need `AGENT_LOOP_ALLOW_PUSH`, `_PR`, `_COMMENT`, `_LABEL`, `_CLOSE`, `_MERGE` set to 1: never set them
yourself, the owner does. Verdicts are model opinions: read the evidence before closing anything.
