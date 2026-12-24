---
name: issue-triage
description: Triage the open GitHub issues of your repositories against the current code (done, partial, not started, obsolete, duplicate), find similar issues before filing one, estimate work, or run the loop that opens pull requests for simple issues.
license: MIT
---

# issue-triage

Run `issue-triage --help`, then `issue-triage <module> --help`: that is the reference.

| Need | Command |
|---|---|
| Check the installation | `issue-triage doctor --json` |
| Triage everything configured (read only) | `issue-triage run` |
| Triage some issues | `issue-triage triage --repo owner/name 12 15` |
| Look for an existing issue before filing one | `issue-triage similar "title"` |
| See what would be closed | `issue-triage close` |
| Fix simple issues, one pull request each | `issue-triage loop --dry` first |
| Review the loop's pull requests | `issue-triage review --dry` first |

GitHub writes need `ISSUE_TRIAGE_ALLOW_PUSH`, `_PR`, `_COMMENT`, `_LABEL`, `_CLOSE`, `_MERGE` set to 1: never set them
yourself, the owner does. Verdicts are model opinions: read the evidence before closing anything.
