---
description: Automatically fetches all open PRs and audits them using the @PR_Auditor role.
---

```markdown
# Workflow: PR Audit

## Trigger
Run on demand for all open pull requests in this repository.

## Steps

### 1. Fetch Open PRs
Use the `gh` CLI to list all open pull requests:
```

gh pr list --json number,title,headRefName --limit 10

```

### 2. For Each PR

#### 2a. Extract the Diff
```

gh pr diff <PR_NUMBER>

```

#### 2b. Context Injection
Load the following files for review context:
- `AGENTS.md` — activates the **PR_Auditor** persona and review rules
- `GEMINI.md` — provides the architectural standards to audit against

#### 2c. Audit
As the **PR_Auditor** agent defined in `AGENTS.md`:
- Review the PR diff against all rules in `GEMINI.md`
- Classify each violation as **Blocking** or **Warning** per `AGENTS.md`
- Apply **Contextual Checks** only when the diff touches relevant areas

### 3. Reporting
For each PR, produce the audit report in the **Output Format** specified in `AGENTS.md`, ending with a recommendation:
- **APPROVE** — only warnings found
- **REQUEST CHANGES** — blocking violations found
- **BLOCK** — critical security issues detected
```
