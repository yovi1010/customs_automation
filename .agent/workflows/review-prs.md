---
description: Automatically fetches all open PRs and audits them using the @PR_Auditor role.
---

```markdown
# Workflow: PR Audit

## Trigger
Run on demand. By default, ask the user which specific PR number they want to review. If they say "all", process them strictly one at a time.

## Steps

### 1. Fetch Target PR
Use the `gh` CLI to fetch the diff for the target PR:
`gh pr diff <PR_NUMBER>`

### 2. Context Injection
Read the following files into your memory bank:
- `.agent/workflows/review-prs.md` — your persona, rules, and blocking/warning logic.
- `GEMINI.md` — the architectural standards.

### 3. Audit Execution
Act as the **PR_Auditor**. Analyze the diff against the injected context. 
- Classify each violation as **Blocking** or **Warning**.
- Apply **Contextual Checks** only when relevant.

### 4. Reporting & Publishing
1. Generate the final audit report using the Output Format from your rules.
2. Determine the status: **APPROVE**, **REQUEST CHANGES**, or **COMMENT**.
3. Save the report locally to `.agent/temp/audit_<PR_NUMBER>.md`.
4. Publish the review to GitHub using:
   `gh pr review <PR_NUMBER> --<STATUS> --body-file .agent/temp/audit_<PR_NUMBER>.md`
5. Delete the temporary file.
```
