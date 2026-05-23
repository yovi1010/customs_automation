#!/usr/bin/env python
"""Build model-ready UX review bundles from screenshot capture runs."""

from __future__ import annotations

import argparse
import json
import shutil
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field


ROOT_DIR = Path(__file__).resolve().parent.parent
CAPTURE_ROOT = ROOT_DIR / "verification" / "ux_captures"
BUNDLE_ROOT = ROOT_DIR / "verification" / "ux_review_bundles"


DESIGN_SUMMARY = {
    "design_philosophy": [
        "Data-first minimalism with low visual noise.",
        "8px spacing rhythm and strong alignment discipline.",
        "Cognitive efficiency through clear grouping and containment.",
    ],
    "visual_system": {
        "nav": "#1E293B",
        "canvas": "#F8FAFC",
        "surface": "#FFFFFF",
        "border": "#E2E8F0",
        "action_blue": "#2563EB",
    },
    "ui_rules": [
        "Chat: user bubble right-aligned blue, assistant bubble left-aligned white.",
        "AG Grid: 48px row height, slate header, action blue selection.",
        "Bootstrap 5 plus app-specific CSS; preserve the existing FastHTML patterns.",
    ],
}


FLOW_CONTEXT = {
    "chat-classification-origin-valuation": {
        "goal": "Classify a product, reuse the result for origin, then assess customs value and duty logic.",
        "user_type": "Customs or compliance operator",
        "primary_risks": [
            "Tab switching and carryover reuse may be confusing.",
            "Right-panel information hierarchy can become too dense.",
            "Mobile layout may create long-scroll fatigue.",
        ],
        "focus_areas": [
            "Hierarchy in the chat-to-result split view",
            "Clarity of carryover prompts between modules",
            "Trust, caveats, and compliance messaging",
            "Mobile readability and interaction cost",
        ],
    },
    "batch-ocr-review": {
        "goal": "Upload invoice and supporting docs, verify OCR, then review extracted batch items for declaration readiness.",
        "user_type": "Broker or trade operations reviewer",
        "primary_risks": [
            "OCR verification split-view may be visually heavy.",
            "Document-only and text-only modes may hide important context.",
            "Review table and detail panel can overflow on mobile.",
        ],
        "focus_areas": [
            "Upload-to-review workflow continuity",
            "OCR verification clarity and editability",
            "Review table scanability",
            "Detail panel density and overflow behavior",
        ],
    },
}


class ArtifactRecord(BaseModel):
    """One capture artifact entry from summary.json."""

    flow: str
    viewport: str
    step: str
    path: str
    kind: Literal["page", "scroll"]
    selector: str | None = None


class CaptureSummary(BaseModel):
    """Summary file produced by the screenshot capture tool."""

    base_url: str
    artifact_count: int
    artifacts: list[ArtifactRecord]


class BundleArtifact(BaseModel):
    """Artifact selected for a model review bundle."""

    source_step: str
    source_kind: Literal["page", "scroll"]
    selector: str | None = None
    original_path: str
    bundled_path: str
    rationale: str


class BundlePacket(BaseModel):
    """Serialized packet for one viewport+flow model review."""

    capture_run: str
    flow: str
    viewport: str
    goal: str
    user_type: str
    primary_risks: list[str]
    focus_areas: list[str]
    design_summary: dict[str, object]
    artifacts: list[BundleArtifact] = Field(default_factory=list)


@dataclass(frozen=True)
class SelectedArtifact:
    """Internal artifact selection with output naming."""

    record: ArtifactRecord
    output_name: str
    rationale: str


def slugify(value: str) -> str:
    """Return a filesystem-safe slug."""

    import re

    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "bundle"


def find_latest_capture_run(capture_root: Path) -> Path:
    """Return the latest timestamped capture run directory.

    Args:
        capture_root: Root capture folder.

    Returns:
        Latest capture directory.

    Raises:
        FileNotFoundError: If no capture runs exist.
    """

    candidates = [path for path in capture_root.iterdir() if path.is_dir()]
    if not candidates:
        raise FileNotFoundError(f"No capture runs found in {capture_root}")
    return sorted(candidates, key=lambda path: path.name)[-1]


def load_capture_summary(capture_dir: Path) -> CaptureSummary:
    """Load a capture summary from disk."""

    summary_path = capture_dir / "summary.json"
    return CaptureSummary.model_validate_json(summary_path.read_text(encoding="utf-8"))


def parse_segment_index(step: str) -> int:
    """Extract numeric segment index from an artifact step."""

    if "segment-" not in step:
        return 0
    tail = step.rsplit("segment-", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return 0


def base_step_name(step: str) -> str:
    """Return the step name without selector suffix."""

    if ":" not in step:
        return step
    return step.split(":", 1)[0]


def choose_scroll_records(records: list[ArtifactRecord]) -> list[ArtifactRecord]:
    """Select representative scroll captures from a possibly long list.

    Args:
        records: Scroll records for one selector within one base step.

    Returns:
        Reduced ordered record list.
    """

    if len(records) <= 3:
        return records
    sorted_records = sorted(records, key=lambda record: parse_segment_index(record.step))
    midpoint = sorted_records[len(sorted_records) // 2]
    tail = sorted_records[-1]
    chosen = [sorted_records[0], midpoint, tail]
    deduped: list[ArtifactRecord] = []
    seen: set[str] = set()
    for record in chosen:
        if record.path not in seen:
            deduped.append(record)
            seen.add(record.path)
    return deduped


def choose_artifacts_for_bundle(records: list[ArtifactRecord]) -> list[SelectedArtifact]:
    """Choose a compact but representative artifact list for a model.

    Args:
        records: Artifacts for one flow and viewport.

    Returns:
        Ordered selected artifacts.
    """

    page_records = [record for record in records if record.kind == "page"]
    scroll_records = [record for record in records if record.kind == "scroll"]
    selected: list[SelectedArtifact] = []

    for page_index, page_record in enumerate(page_records, start=1):
        output_name = f"{page_index:02d}_{slugify(page_record.step)}.png"
        selected.append(
            SelectedArtifact(
                record=page_record,
                output_name=output_name,
                rationale="Primary full-page state for this step.",
            )
        )

        page_step = base_step_name(page_record.step)
        grouped_scrolls: dict[str, list[ArtifactRecord]] = defaultdict(list)
        for scroll_record in scroll_records:
            if base_step_name(scroll_record.step) != page_step:
                continue
            selector_key = scroll_record.selector or "scroll"
            grouped_scrolls[selector_key].append(scroll_record)

        selector_order = sorted(grouped_scrolls.keys())
        selector_index = 1
        for selector_key in selector_order:
            chosen_records = choose_scroll_records(grouped_scrolls[selector_key])
            for scroll_pick in chosen_records:
                segment_no = parse_segment_index(scroll_pick.step)
                output_name = (
                    f"{page_index:02d}_{slugify(page_step)}"
                    f"__scroll-{selector_index:02d}-segment-{segment_no:02d}.png"
                )
                selected.append(
                    SelectedArtifact(
                        record=scroll_pick,
                        output_name=output_name,
                        rationale=(
                            "Representative inner-scroll capture for overflowed content "
                            f"from `{selector_key}`."
                        ),
                    )
                )
            selector_index += 1

    return selected


def build_packet(
    capture_run: str,
    flow: str,
    viewport: str,
    selected: list[SelectedArtifact],
) -> BundlePacket:
    """Build typed bundle metadata."""

    context = FLOW_CONTEXT.get(
        flow,
        {
            "goal": "Review this workflow as a user journey.",
            "user_type": "Operations user",
            "primary_risks": ["Unknown"],
            "focus_areas": ["General UX clarity"],
        },
    )
    packet = BundlePacket(
        capture_run=capture_run,
        flow=flow,
        viewport=viewport,
        goal=context["goal"],
        user_type=context["user_type"],
        primary_risks=list(context["primary_risks"]),
        focus_areas=list(context["focus_areas"]),
        design_summary=DESIGN_SUMMARY,
    )
    for artifact in selected:
        packet.artifacts.append(
            BundleArtifact(
                source_step=artifact.record.step,
                source_kind=artifact.record.kind,
                selector=artifact.record.selector,
                original_path=artifact.record.path,
                bundled_path=artifact.output_name,
                rationale=artifact.rationale,
            )
        )
    return packet


def write_packet_files(bundle_dir: Path, packet: BundlePacket) -> None:
    """Write prompt and metadata files for one packet."""

    (bundle_dir / "packet.json").write_text(
        json.dumps(packet.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )
    (bundle_dir / "prompt.md").write_text(build_prompt_markdown(packet), encoding="utf-8")
    (bundle_dir / "attachments.txt").write_text(
        "\n".join(artifact.bundled_path for artifact in packet.artifacts) + "\n",
        encoding="utf-8",
    )


def build_prompt_markdown(packet: BundlePacket) -> str:
    """Create a ready-to-paste model prompt."""

    lines = [
        "# UX Review Prompt",
        "",
        "Use this packet to review a customs workflow UI as a complete user journey.",
        "",
        "## Paste To Model",
        "",
        "```text",
        "You are reviewing a customs workflow UI for clarity, trust, speed, and auditability.",
        "",
        "Context:",
        f"- Flow: {packet.flow}",
        f"- Viewport: {packet.viewport}",
        f"- User type: {packet.user_type}",
        f"- Goal: {packet.goal}",
        "- Users are customs/compliance operators working with classification, origin, valuation, and document review flows.",
        "",
        "Design system constraints:",
    ]
    for item in packet.design_summary["design_philosophy"]:
        lines.append(f"- {item}")
    lines.extend(
        [
            f"- Colors: nav {packet.design_summary['visual_system']['nav']}, canvas {packet.design_summary['visual_system']['canvas']}, surface {packet.design_summary['visual_system']['surface']}, action blue {packet.design_summary['visual_system']['action_blue']}.",
            "- Preserve the existing FastHTML/Bootstrap patterns rather than redesigning from scratch.",
            "",
            "Review priorities:",
        ]
    )
    for item in packet.focus_areas:
        lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "Known risks to inspect closely:",
        ]
    )
    for item in packet.primary_risks:
        lines.append(f"- {item}")
    lines.extend(
        [
            "",
            "Instructions:",
            "- Review the attached screenshots in order as one user journey, not as isolated screens.",
            "- Prioritize actionable issues over praise.",
            "- Call out problems in hierarchy, CTA clarity, loading/waiting states, mobile usability, OCR verification usability, scroll/overflow behavior, and trust/compliance cues.",
            "- Note any inconsistencies with the design system.",
            "",
            "For each issue, provide:",
            "- severity: critical / high / medium / low",
            "- screenshot or step",
            "- what the user is likely confused by",
            "- why it matters",
            "- precise fix",
            "",
            "After the issues, give:",
            "- top 5 improvements by impact",
            "- quick wins under 1 day of work",
            "```",
            "",
            "## Attachments",
            "",
        ]
    )
    for artifact in packet.artifacts:
        lines.append(f"- `{artifact.bundled_path}`")
    return "\n".join(lines) + "\n"


def build_bundle_index(packets: list[BundlePacket]) -> str:
    """Build top-level bundle README content."""

    lines = [
        "# UX Review Bundles",
        "",
        "Each subfolder contains a compact model-ready review packet for one flow and viewport.",
        "",
        "| Flow | Viewport | Packet | Prompt | Attachment Count |",
        "| --- | --- | --- | --- | --- |",
    ]
    for packet in packets:
        flow_slug = slugify(packet.flow)
        viewport_slug = slugify(packet.viewport)
        packet_dir = f"{viewport_slug}/{flow_slug}"
        lines.append(
            f"| {packet.flow} | {packet.viewport} | "
            f"`{packet_dir}/packet.json` | `{packet_dir}/prompt.md` | {len(packet.artifacts)} |"
        )
    return "\n".join(lines) + "\n"


def bundle_capture_run(capture_dir: Path, output_root: Path) -> Path:
    """Create review bundles for one capture run.

    Args:
        capture_dir: Source capture run directory.
        output_root: Root folder for bundles.

    Returns:
        Created bundle run directory.
    """

    summary = load_capture_summary(capture_dir)
    bundle_run_dir = output_root / capture_dir.name
    bundle_run_dir.mkdir(parents=True, exist_ok=True)

    grouped: dict[tuple[str, str], list[ArtifactRecord]] = defaultdict(list)
    for artifact in summary.artifacts:
        grouped[(artifact.viewport, artifact.flow)].append(artifact)

    packets: list[BundlePacket] = []
    for (viewport, flow), records in sorted(grouped.items()):
        selected = choose_artifacts_for_bundle(records)
        bundle_dir = bundle_run_dir / viewport / flow
        bundle_dir.mkdir(parents=True, exist_ok=True)
        for selection in selected:
            source_path = capture_dir / Path(selection.record.path)
            target_path = bundle_dir / selection.output_name
            shutil.copy2(source_path, target_path)
        packet = build_packet(capture_run=capture_dir.name, flow=flow, viewport=viewport, selected=selected)
        write_packet_files(bundle_dir, packet)
        packets.append(packet)

    (bundle_run_dir / "README.md").write_text(build_bundle_index(packets), encoding="utf-8")
    (bundle_run_dir / "bundle_summary.json").write_text(
        json.dumps(
            {
                "capture_run": capture_dir.name,
                "packet_count": len(packets),
                "packets": [packet.model_dump(mode="json") for packet in packets],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return bundle_run_dir


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--capture-dir",
        type=Path,
        default=None,
        help="Specific capture run directory. Defaults to the latest run under verification/ux_captures.",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=BUNDLE_ROOT,
        help="Root directory for generated review bundles.",
    )
    return parser.parse_args()


def main() -> None:
    """CLI entrypoint."""

    args = parse_args()
    capture_dir = args.capture_dir or find_latest_capture_run(CAPTURE_ROOT)
    bundle_dir = bundle_capture_run(capture_dir, args.output_root)
    print(bundle_dir)


if __name__ == "__main__":
    main()
