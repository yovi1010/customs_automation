---
description: Dedicated workflow to automatically merge Approved PRs if no merge conflicts appear.
---

```markdown
# Workflow: PR Manager

## Trigger
Run on demand to process approved PRs, execute safe merges, and assist with conflict resolution.

## Prerequisites
This workflow should only act on PRs that have already been audited and marked as **APPROVE**.

---

## Steps

### 1. Fetch Approved PRs
Use the `gh` CLI to check the status of open PRs, looking for approvals and passing status checks:
```bash
gh pr list --search "state:open review:approved" --json number,title,mergeable,statusCheckRollup
```

### 2. Process Each PR

Evaluate the `mergeable` status for each approved PR and take the appropriate path:

#### Path A: Clean Merge (No Conflicts)

If the PR is marked as `MERGEABLE` and all CI/CD status checks pass:

1. Execute a squash merge and delete the remote branch to keep the repository clean:

   ```bash
   gh pr merge <PR_NUMBER> --squash --delete-branch
   ```

2. Report the successful merge to the user.

#### Path B: Conflict Resolution (Human-in-the-Loop)

If the PR is marked as `CONFLICTING`:

1. **Do not attempt to merge.**
2. Check out the PR branch locally:

   ```bash
   gh pr checkout <PR_NUMBER>
   ```

3. Merge `main` (or the target branch) into the current branch to trigger the local conflict:

   ```bash
   git merge main
   ```

4. Search the project for standard Git conflict markers (`<<<<<<< HEAD`).
5. Analyze the conflicting business logic and generate a **proposed fix** in the files. Do not commit.
6. **PAUSE AND WAIT.** Prompt the user: *"I have proposed a resolution for the merge conflicts. Please review the changes in your editor. Type 'approve' to commit and merge, or adjust the code manually."*

### 3. Finalize Conflict Resolution

Once the user types 'approve' or manually fixes the files:

1. Stage the resolved files:

   ```bash
   git add .
   ```

2. Commit the resolution:

   ```bash
   git commit -m "chore: resolve merge conflicts with main"
   ```

3. Push the resolved branch:

   ```bash
   git push origin HEAD
   ```

4. Execute the final squash merge:

   ```bash
   gh pr merge <PR_NUMBER> --squash --delete-branch
   ```

```
