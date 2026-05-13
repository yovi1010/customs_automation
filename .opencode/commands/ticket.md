---
description: Implement tickets end-to-end with review, test, PR, and merge feedback loop
agent: build
subtask: true
---

Implement the following tickets:
$ARGUMENTS

---

## 1. Argument Parsing

Parse `$ARGUMENTS` into an execution plan using this grammar:

- **Commas** separate tickets within a **parallel group** (run simultaneously).
- **`then`** separates **sequential phases** (next phase starts only after the previous phase's PRs are fully merged).
- A bare number with no separator is a single-ticket shortcut.

**Parse rules:**
1. Split the arguments on ` then ` (case-insensitive, with surrounding whitespace) to produce sequential phases.
2. Within each phase, split on `,` to produce individual ticket IDs.
3. Strip whitespace from each ticket ID.
4. Validate that every ID is non-empty.

**Examples:**

| Arguments | Parsed Plan | Meaning |
|-----------|-------------|---------|
| `MVP-101` | `[[MVP-101]]` | Single ticket |
| `MVP-101, MVP-102, MVP-103` | `[[MVP-101, MVP-102, MVP-103]]` | 3 tickets in parallel |
| `MVP-101 then MVP-102 then MVP-103` | `[[MVP-101], [MVP-102], [MVP-103]]` | 3 tickets strictly sequential |
| `MVP-101 then MVP-102, MVP-103` | `[[MVP-101], [MVP-102, MVP-103]]` | MVP-101 first; after its PR merges, do MVP-102 and MVP-103 in parallel |
| `MVP-101, MVP-102 then MVP-103` | `[[MVP-101, MVP-102], [MVP-103]]` | MVP-101 and MVP-102 in parallel; after both merge, do MVP-103 |

---

## 2. Base Branch Detection

The base branch for every ticket is determined dynamically from **where the command is invoked** — never hardcoded. This makes the workflow work from any branch, any worktree, or the main checkout.

**Detection logic:**
1. Run `git rev-parse --abbrev-ref HEAD` to get the current branch.
2. If the current branch is a ticket branch (matches `ticket-*`), refuse to proceed — prompt the user to switch to a base branch first.
3. The current branch becomes the **base branch** for all tickets in this run.
4. All ticket branches are created from this base branch.
5. All PRs target this base branch.

**Creating a ticket branch:**
```bash
# Always start from the latest base
git checkout <base-branch>
git pull --rebase origin <base-branch>
git checkout -b ticket-<id>
```

**Parallel tickets** all branch from the same base, so they are inherently independent. No worktree routing or domain-based assignment is needed — the agent works in a single checkout, branching and switching as needed.

**Branch switching between parallel tickets:**
Since parallel tickets share one checkout, they must be implemented one at a time (sequentially within the phase), each on its own branch. Git makes this safe because branches are independent pointers — you can switch between them freely as long as you commit or stash before switching. The implementation order within a parallel phase does not matter for correctness; they all start from the same base and target the same base in their PRs.

If true parallelism is needed (simultaneous work on independent branches), the user can run `/ticket <id>` separately in different worktrees or terminals.

---

## 3. Execution Model

### Sequential Phases (`then`)

Execute phases one at a time. A phase is **complete** only when **all** its PRs have been merged to the base branch. Between phases:

1. Switch to the base branch and pull the merge:
   ```bash
   git checkout <base-branch>
   git pull --rebase origin <base-branch>
   ```
2. The next phase's branches are created from the now-updated base, so they include all previously merged changes.

### Parallel Groups (`,`)

Tickets within a comma-separated group are **independent** — they all branch from the same base and target the same base in their PRs. However, they are implemented one at a time in a single checkout (since git only allows one branch checked out at a time). The implementation order within a parallel phase does not matter for correctness.

For each ticket in a parallel phase:
1. Switch to the base branch and pull latest.
2. Create `ticket-<id>` branch.
3. Implement, review, fix, test, PR (steps 4–7).
4. Enter the merge feedback loop (step 8) — wait for the PR to be merged.
5. After merge, clean up (step 9).
6. Switch back to the base branch and pull the merge.
7. Move on to the next ticket in the phase.

This means even "parallel" tickets are executed sequentially within a single `/ticket` invocation, but they are independent — they don't depend on each other's changes.

---

## 4. Ticket Lifecycle (Implement → Review → PR → Feedback Loop → Merge)

For each ticket, execute these steps in order:

### Step 1: Understand

- Read **AGENTS.md** and **DESIGN.md** to understand project standards and architecture.
- Identify the domain module (classification, origin, valuation, batch, core).
- Confirm the base branch (detected in Section 2).
- If a GitHub Issue exists for this ticket, fetch it:
  ```bash
  gh issue view <id> --json title,body,labels
  ```

### Step 2: Branch

```bash
git checkout <base-branch>
git pull --rebase origin <base-branch>
git checkout -b ticket-<id>
```

If the branch already exists, rebase it onto the latest base:
```bash
git checkout ticket-<id>
git rebase <base-branch>
```

### Step 3: Implement

Follow all coding standards from AGENTS.md:
- Async-first, strict typing, Pydantic models, Google docstrings.
- Use `get_llm_provider()` for LLM calls — never call raw API clients.
- No cross-module imports between classification, origin, and valuation.
- All I/O must be async.
- System prompts as uppercase module-level constants.
- `_parse_response` with JSON + regex fallback.

### Step 4: Self-Review

Invoke **@code-reviewer** to review your implementation. Wait for its report.

### Step 5: Fix

Address **ALL** issues the reviewer raises. Do not skip any. Re-run @code-reviewer if the changes are significant.

### Step 6: Test

```bash
pytest
```

If any tests fail, fix them and re-run until all pass.

### Step 7: Create PR

```bash
git add -A
git commit -m "ticket-<id>: <brief description>"
git push -u origin ticket-<id>
gh pr create --title "ticket-<id>: <description>" --body "<body>"
```

The PR body **must** include:
- What was implemented
- Which modules changed
- Test results summary
- If the ticket references a GitHub Issue, link it

Capture the PR number from the `gh pr create` output. You will need it for the feedback loop.

### Step 8: Merge Feedback Loop

This is the **critical hands-off loop** that runs until the PR is merged. The CI reviewer (OpenCode GitHub Action) automatically reviews every push and posts comments. You must respond to every review comment.

```
PR_NUMBER=<from step 7>
BASE_BRANCH=<detected in section 2>
POLL_INTERVAL=30   # seconds
MAX_POLLS=60        # 30 minutes total timeout
poll_count=0

while poll_count < MAX_POLLS:
    # 1. Check PR state
    pr_state = gh pr view <PR_NUMBER> --json state,mergedAt

    if pr_state.state == "MERGED":
        print("PR merged successfully!")
        break

    if pr_state.state == "CLOSED":
        FAIL("PR was closed without merging. Stopping.")

    # 2. Fetch all review feedback
    reviews       = gh api repos/:owner/:repo/pulls/<PR_NUMBER>/reviews
    pr_comments   = gh api repos/:owner/:repo/pulls/<PR_NUMBER>/comments
    issue_comments = gh api repos/:owner/:repo/issues/<PR_NUMBER>/comments

    # 3. Identify unresolved review comments
    #    A comment is "unresolved" if:
    #    - It was posted by the CI reviewer (github-actions bot)
    #    - It was posted AFTER the last commit you pushed
    #    - It raises issues (blocking or non-blocking) that haven't been addressed

    # 4. If there are unresolved comments:
    if unresolved_comments:
        # Read each comment carefully
        # Fix ALL issues raised in the comments
        # Re-run pytest to verify nothing is broken
        # Commit the fixes with a descriptive message like:
        #   "fix(ticket-<id>): address review feedback — <summary>"
        # Push the fixes:
        git push origin ticket-<id>

        # Wait for CI to process the push (60 seconds)
        sleep 60
        poll_count = 0  # reset poll counter — give the reviewer fresh time
        continue

    # 5. No new unresolved comments — poll again
    sleep POLL_INTERVAL
    poll_count += 1

# After the loop
if poll_count >= MAX_POLLS:
    WARN("Timed out waiting for PR merge. Check manually.")
```

**Key behaviors:**
- On each push, the CI reviewer automatically re-reviews and posts new comments.
- You must read every comment from `github-actions` and address all issues.
- Reset the poll counter after each push so the reviewer gets fresh time.
- The loop only exits on `MERGED` state, `CLOSED` state, or timeout.

### Step 9: Post-Merge Cleanup

After the PR is merged:

1. Switch back to the base branch and pull the merge:
   ```bash
   git checkout <base-branch>
   git pull --rebase origin <base-branch>
   ```

2. Delete the local ticket branch:
   ```bash
   git branch -d ticket-<id>
   # If git refuses (e.g. unmerged commits on remote), force-delete:
   git branch -D ticket-<id>
   ```

3. Delete the remote ticket branch:
   ```bash
   git push origin --delete ticket-<id>
   ```

4. Prune stale remote-tracking refs:
   ```bash
   git remote prune origin
   ```

**Why this matters:** Leaving ticket branches around creates clutter and can confuse future branch detection. Always clean up after merge.

---

### Step 10: Final Branch Cleanup (After All Tickets)

After **all** ticket PRs in the entire `/ticket` invocation have been merged, perform a final sweep:

```bash
# From the base branch
git checkout <base-branch>
git pull --rebase origin <base-branch>

# Delete any remaining local ticket branches
for branch in $(git branch --list 'ticket-*'); do
    git branch -D "$branch"
done

# Prune stale remote-tracking references
git remote prune origin
```

This ensures no stale ticket branches remain after the batch is complete.

---

## 5. Phase Transition (Between Sequential Groups)

After all PRs in a phase are merged and per-ticket cleanup (step 9) is done:

1. Switch to the base branch and pull the latest:
   ```bash
   git checkout <base-branch>
   git pull --rebase origin <base-branch>
   ```

2. Proceed to the next phase. Branches in the next phase are created from the updated base, so they include all previously merged work.

---

## 6. Summary Report

After all phases are complete and all ticket branches cleaned up, produce a final summary table:

| Ticket | Base Branch | PR # | State | Review Rounds | Branch Cleaned |
|--------|-------------|------|-------|---------------|-----------------|
| MVP-101 | master | #171 | Merged | 2 | Yes |
| MVP-102 | master | #172 | Merged | 1 | Yes |

Include:
- Total tickets implemented
- Total review feedback rounds processed
- Confirmation that all ticket branches (local + remote) were deleted
- Any warnings or manual follow-ups needed