"""Read-only worktree protection checklist for safe branch cleanup.

Usage:
    python tools/worktree_protection_check.py
    python tools/worktree_protection_check.py --repo C:\\path\\to\\worktree --base master
    python tools/worktree_protection_check.py --json
"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


@dataclass(frozen=True)
class GitCommandResult:
    """Captured output from a read-only Git command.

    Args:
        returncode: Process return code from Git.
        stdout: Captured standard output.
        stderr: Captured standard error.
    """

    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class StatusSummary:
    """Parsed Git porcelain status details.

    Args:
        tracked_changes: Tracked file status lines reported by Git.
        untracked_files: Untracked file paths reported by Git.
        ignored_files: Ignored file paths reported by Git.
    """

    tracked_changes: tuple[str, ...]
    untracked_files: tuple[str, ...]
    ignored_files: tuple[str, ...] = ()

    @property
    def is_dirty(self) -> bool:
        """Return whether the worktree has tracked or untracked changes.

        Returns:
            True when the worktree needs human attention before cleanup.
        """

        return bool(self.tracked_changes or self.untracked_files)


@dataclass(frozen=True)
class WorktreeProtectionReport:
    """Complete worktree protection snapshot.

    Args:
        worktree_path: Absolute repository worktree path.
        branch: Current branch name, or a detached-head marker.
        base_ref: Base branch or ref used for containment checks.
        status: Parsed dirty and untracked status.
        upstream: Configured upstream branch, if one exists.
        ahead_base: Commits in HEAD that are not in the base ref.
        behind_base: Commits in the base ref that are not in HEAD.
        contained_in_base: Whether HEAD is already contained in the base ref.
        warnings: Non-fatal collection warnings, usually from missing refs.
    """

    worktree_path: Path
    branch: str
    base_ref: str
    status: StatusSummary
    upstream: str | None
    ahead_base: int | None
    behind_base: int | None
    contained_in_base: bool | None
    warnings: tuple[str, ...] = ()

    @property
    def needs_attention(self) -> bool:
        """Return whether cleanup would need a human review first.

        Returns:
            True when the worktree is dirty, has unique commits, has unknown
            containment, or emitted collection warnings.
        """

        has_unique_commits = self.ahead_base is None or self.ahead_base > 0
        not_contained = self.contained_in_base is not True
        return self.status.is_dirty or has_unique_commits or not_contained or bool(self.warnings)


def parse_porcelain_status(output: str) -> StatusSummary:
    """Parse ``git status --porcelain=v1`` output.

    Args:
        output: Raw porcelain status output.

    Returns:
        Parsed tracked, untracked, and ignored files.
    """

    tracked_changes: list[str] = []
    untracked_files: list[str] = []
    ignored_files: list[str] = []

    for raw_line in output.splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        status_code = line[:2]
        path = line[3:] if len(line) > 3 else ""

        if status_code == "??":
            untracked_files.append(path)
        elif status_code == "!!":
            ignored_files.append(path)
        else:
            tracked_changes.append(line)

    return StatusSummary(
        tracked_changes=tuple(tracked_changes),
        untracked_files=tuple(untracked_files),
        ignored_files=tuple(ignored_files),
    )


def parse_ahead_behind(output: str) -> tuple[int, int]:
    """Parse ``git rev-list --left-right --count base...HEAD`` output.

    Args:
        output: Raw rev-list count output.

    Returns:
        A tuple of ``(ahead_base, behind_base)``.

    Raises:
        ValueError: If the output is not the expected two integer fields.
    """

    parts = output.strip().split()
    if len(parts) != 2:
        raise ValueError(f"Expected two rev-list counts, got: {output!r}")

    behind_base, ahead_base = (int(parts[0]), int(parts[1]))
    return ahead_base, behind_base


def collect_report(repo_path: Path, base_ref: str = "master") -> WorktreeProtectionReport:
    """Collect a read-only worktree protection report.

    Args:
        repo_path: Path inside the Git worktree to inspect.
        base_ref: Base branch or ref to compare against.

    Returns:
        A complete worktree protection snapshot.

    Raises:
        RuntimeError: If the path is not a Git worktree or core Git commands fail.
    """

    worktree_path = Path(_require_git(repo_path, ["rev-parse", "--show-toplevel"]).strip()).resolve()
    branch = _current_branch(worktree_path)
    status = parse_porcelain_status(_require_git(worktree_path, ["status", "--porcelain=v1", "--untracked-files=all"]))
    upstream = _optional_git(worktree_path, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])

    warnings: list[str] = []
    ahead_base: int | None = None
    behind_base: int | None = None
    ahead_behind_result = _run_git(worktree_path, ["rev-list", "--left-right", "--count", f"{base_ref}...HEAD"])
    if ahead_behind_result.returncode == 0:
        try:
            ahead_base, behind_base = parse_ahead_behind(ahead_behind_result.stdout)
        except ValueError as exc:
            warnings.append(str(exc))
    else:
        warnings.append(_format_git_warning("Could not compare against base ref", ahead_behind_result))

    contained_result = _run_git(worktree_path, ["merge-base", "--is-ancestor", "HEAD", base_ref])
    contained_in_base: bool | None
    if contained_result.returncode == 0:
        contained_in_base = True
    elif contained_result.returncode == 1:
        contained_in_base = False
    else:
        contained_in_base = None
        warnings.append(_format_git_warning("Could not determine base containment", contained_result))

    return WorktreeProtectionReport(
        worktree_path=worktree_path,
        branch=branch,
        base_ref=base_ref,
        status=status,
        upstream=upstream,
        ahead_base=ahead_base,
        behind_base=behind_base,
        contained_in_base=contained_in_base,
        warnings=tuple(warnings),
    )


def render_markdown(report: WorktreeProtectionReport) -> str:
    """Render a human checklist from a worktree protection report.

    Args:
        report: Worktree protection snapshot to render.

    Returns:
        Markdown checklist text.
    """

    dirty_label = "dirty" if report.status.is_dirty else "clean"
    upstream_label = report.upstream or "none"
    ahead_behind_label = _format_ahead_behind(report)
    contained_label = _format_optional_bool(report.contained_in_base)
    summary_label = "NEEDS ATTENTION" if report.needs_attention else "CLEAR"

    lines = [
        "# Worktree Protection Checklist",
        "",
        f"Summary: `{summary_label}`",
        "",
        f"- [ ] Worktree path: `{report.worktree_path}`",
        f"- [ ] Branch: `{report.branch}`",
        f"- [ ] Dirty status: `{dirty_label}`",
        f"- [ ] Upstream: `{upstream_label}`",
        f"- [ ] Ahead/behind `{report.base_ref}`: `{ahead_behind_label}`",
        f"- [ ] Branch already contained in `{report.base_ref}`: `{contained_label}`",
        f"- [ ] Untracked files: `{len(report.status.untracked_files)}`",
    ]

    if report.status.tracked_changes:
        lines.extend(["", "Tracked changes:"])
        lines.extend(f"- `{change}`" for change in report.status.tracked_changes)

    if report.status.untracked_files:
        lines.extend(["", "Untracked files:"])
        lines.extend(f"- `{path}`" for path in report.status.untracked_files)

    if report.warnings:
        lines.extend(["", "Warnings:"])
        lines.extend(f"- {warning}" for warning in report.warnings)

    lines.extend(
        [
            "",
            "Cleanup gate:",
            "- Safe to delete only when dirty status is `clean`, untracked files are `0`, and containment is `yes`.",
            "- This tool is read-only; it never stashes, checks out, resets, deletes, prunes, or pushes.",
        ]
    )

    return "\n".join(lines) + "\n"


def report_to_json(report: WorktreeProtectionReport) -> dict[str, object]:
    """Convert a report to a JSON-serializable dictionary.

    Args:
        report: Worktree protection snapshot to serialize.

    Returns:
        JSON-ready report data.
    """

    return {
        "worktree_path": str(report.worktree_path),
        "branch": report.branch,
        "base_ref": report.base_ref,
        "dirty": report.status.is_dirty,
        "tracked_changes": list(report.status.tracked_changes),
        "untracked_files": list(report.status.untracked_files),
        "ignored_files": list(report.status.ignored_files),
        "upstream": report.upstream,
        "ahead_base": report.ahead_base,
        "behind_base": report.behind_base,
        "contained_in_base": report.contained_in_base,
        "needs_attention": report.needs_attention,
        "warnings": list(report.warnings),
    }


def main(argv: Sequence[str] | None = None) -> int:
    """Run the worktree protection checklist CLI.

    Args:
        argv: Optional command-line arguments for tests.

    Returns:
        Process exit code.
    """

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo",
        default=".",
        help="Path inside the worktree to inspect. Defaults to the current directory.",
    )
    parser.add_argument(
        "--base",
        default="master",
        help="Base branch or ref used for ahead/behind and containment checks.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON instead of the Markdown checklist.",
    )
    parser.add_argument(
        "--fail-on-risk",
        action="store_true",
        help="Return exit code 1 when the report needs human attention.",
    )
    args = parser.parse_args(argv)

    report = collect_report(Path(args.repo), args.base)
    if args.json:
        print(json.dumps(report_to_json(report), indent=2, sort_keys=True))
    else:
        print(render_markdown(report), end="")

    if args.fail_on_risk and report.needs_attention:
        return 1
    return 0


def _run_git(repo_path: Path, args: Sequence[str]) -> GitCommandResult:
    result = subprocess.run(
        ["git", "-C", str(repo_path), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    return GitCommandResult(
        returncode=result.returncode,
        stdout=result.stdout.strip(),
        stderr=result.stderr.strip(),
    )


def _require_git(repo_path: Path, args: Sequence[str]) -> str:
    result = _run_git(repo_path, args)
    if result.returncode != 0:
        message = _format_git_warning("Git command failed", result)
        raise RuntimeError(message)
    return result.stdout


def _optional_git(repo_path: Path, args: Sequence[str]) -> str | None:
    result = _run_git(repo_path, args)
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def _current_branch(repo_path: Path) -> str:
    branch = _optional_git(repo_path, ["branch", "--show-current"])
    if branch:
        return branch
    short_sha = _require_git(repo_path, ["rev-parse", "--short", "HEAD"])
    return f"DETACHED@{short_sha}"


def _format_ahead_behind(report: WorktreeProtectionReport) -> str:
    if report.ahead_base is None or report.behind_base is None:
        return "unknown"
    return f"{report.ahead_base} ahead, {report.behind_base} behind"


def _format_optional_bool(value: bool | None) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "unknown"


def _format_git_warning(prefix: str, result: GitCommandResult) -> str:
    details = result.stderr or result.stdout or f"exit code {result.returncode}"
    return f"{prefix}: {details}"


if __name__ == "__main__":
    raise SystemExit(main())
