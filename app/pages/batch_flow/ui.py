"""Shared UI primitives for the agentic 4-screen batch flow.

Mirrors the ``docs/prototypes/batch-80-20.html`` prototype using DESIGN.md
tokens: stepper, badges, banners, source cards, and the action footer.
All user-facing text comes through the ``flow.*`` locale namespace.
"""

from __future__ import annotations

from fasthtml.common import Div, Script, Span, Style

from app.i18n import t

FLOW_BUSY_ID = "flow-busy"

FLOW_STEP_ORDER: tuple[str, ...] = ("upload", "scan", "diffs", "draft")

FLOW_CSS = """
html:has(#flow-root),
html:has(#flow-root) body {
  min-height: 100vh !important;
  height: auto !important;
  display: flex !important;
  flex-direction: column !important;
}
#flow-root,
#flow-scan-panel,
#flow-diffs-body,
#flow-draft-body {
  width: 100%;
  max-width: none;
  min-height: 0;
  height: auto;
  display: flex;
  flex-direction: column;
  flex: 1 1 auto;
}
#flow-root { min-height: calc(100dvh - 56px); }
#flow-diffs-body {
  min-height: 12rem;
  overflow: visible;
}
#flow-root:has(#flow-diffs-body) {
  height: auto;
  min-height: calc(100dvh - 56px);
  overflow: visible;
}
#flow-root > #flow-diffs-footer {
  position: static;
  z-index: 1;
  background: transparent;
  flex: 0 0 auto;
  width: 100%;
  max-width: 1000px;
  margin: 0 auto;
  padding: 0 24px 24px;
  box-sizing: border-box;
}
main:has(#flow-root) {
  max-width: none !important;
  width: 100% !important;
  min-height: 100vh !important;
  min-height: 100dvh !important;
  height: auto !important;
  display: flex !important;
  flex-direction: column !important;
  flex: 1 1 auto !important;
  justify-content: flex-start !important;
}
main:has(#flow-root) > #main-content {
  flex: 1 1 auto !important;
  min-height: 0 !important;
  height: auto !important;
  display: flex !important;
  flex-direction: column !important;
}
.flow-stage { max-width: 1120px; margin: 0 auto; padding: 24px; font-size: 14px; }
#flow-root > .flow-stage,
#flow-scan-panel > .flow-stage,
#flow-diffs-body > .flow-stage,
#flow-draft-body > .flow-stage { flex: 1 1 auto; width: 100%; box-sizing: border-box; padding-bottom: 72px; }
#flow-diffs-body > .flow-stage { max-width: 1000px; padding-bottom: 32px; }
.flow-card, .flow-choice { scroll-margin-bottom: 24px; }
.flow-stage.is-wide { max-width: none !important; width: 100%; }
.flow-stage h1 { font-size: 24px; line-height: 1.2; font-weight: 700; color: #0F172A; margin: 0 0 8px; letter-spacing: -0.02em; }
.flow-stage h2 { font-size: 16px; font-weight: 600; color: #0F172A; margin: 0 0 8px; }
.flow-lead { margin: 0 0 24px; color: #334155; }
.flow-label { font-size: 12px; font-weight: 500; color: #64748B; text-transform: uppercase; letter-spacing: 0.04em; }
.flow-muted { color: #64748B; }
.flow-mono { font-family: "JetBrains Mono", "SF Mono", monospace; }
.flow-stepper { background: #FFFFFF; border-bottom: 1px solid #E2E8F0; padding: 16px 24px; display: flex; align-items: center; gap: 12px; }
.flow-step { display: flex; align-items: center; gap: 8px; color: #64748B; font-weight: 500; font-size: 13px; }
.flow-step-num { width: 22px; height: 22px; border-radius: 999px; display: flex; align-items: center; justify-content: center; line-height: 1; font-size: 11px; font-weight: 700; border: 1px solid #E2E8F0; }
.flow-step.is-active { color: #0F172A; }
.flow-step.is-active .flow-step-num { background: #2563EB; color: #fff; border-color: #2563EB; }
.flow-step.is-done { color: #166534; }
.flow-step.is-done .flow-step-num { background: #DCFCE7; border-color: #86EFAC; color: #166534; }
.flow-step.is-skip { color: #64748B; }
.flow-step.is-skip .flow-step-num { background: #F8FAFC; border-color: #E2E8F0; color: #64748B; }
.flow-step-line { flex: 1; max-width: 48px; height: 1px; background: #E2E8F0; }
.flow-meta-bar { background: #FFFFFF; border-bottom: 1px solid #E2E8F0; padding: 8px 24px; display: flex; align-items: center; gap: 16px; font-size: 12px; color: #64748B; }
.flow-nav-meta { color: #64748B; }
.flow-card { background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; box-shadow: 0 1px 2px 0 rgba(0,0,0,.05); }
.flow-pad { padding: 16px; }
.flow-grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.flow-grid-3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 16px; }
.flow-stack { display: flex; flex-direction: column; gap: 16px; }
.flow-btn { border: 0; border-radius: 6px; padding: 8px 14px; font-weight: 600; cursor: pointer; font: inherit; font-weight: 600; }
.flow-btn-primary { background: #2563EB; color: #fff; }
.flow-btn-primary:hover { background: #1D4ED8; }
.flow-btn-secondary { background: #FFFFFF; color: #0F172A; border: 1px solid #E2E8F0; padding: 7px 14px; }
.flow-btn-ghost { background: transparent; color: #2563EB; padding: 7px 14px; }
.flow-btn:disabled { opacity: .5; cursor: not-allowed; }
.flow-badge { display: inline-flex; align-items: center; border-radius: 999px; padding: 2px 8px; font-size: 12px; font-weight: 600; }
.flow-badge-ok { background: #DCFCE7; color: #166534; }
.flow-badge-warn { background: #FEF9C3; color: #854D0E; }
.flow-badge-err { background: #FEE2E2; color: #991B1B; }
.flow-badge-info { background: #EFF6FF; color: #2563EB; }
.flow-badge-muted { background: #F1F5F9; color: #64748B; }
.flow-banner {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  border-radius: 8px;
  padding: 12px 16px;
  margin-bottom: 16px;
  line-height: 1.5;
  text-align: left;
}
.flow-banner-text { min-width: 0; flex: 1; }
.flow-banner-icon {
  width: 20px;
  height: 20px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  font-size: 16px;
  line-height: 1;
  margin-top: 2px;
  background: transparent;
}
.flow-banner-ok { background: #DCFCE7; color: #166534; }
.flow-banner-warn { background: #FEF9C3; color: #854D0E; }
.flow-banner-err { background: #FEE2E2; color: #991B1B; }
.flow-banner-info { background: #EFF6FF; color: #1E40AF; }
.flow-banner-ok .flow-banner-icon { color: #166534; }
.flow-banner-warn .flow-banner-icon { color: #854D0E; }
.flow-banner-err .flow-banner-icon { color: #991B1B; }
.flow-banner-info .flow-banner-icon { color: #1E40AF; }
.flow-drop { position: relative; text-align: center; padding: 48px 24px; border: 1px dashed #CBD5E1; border-radius: 8px; background: #FFFFFF; cursor: pointer; }
.flow-drop.is-dragover { border-color: #2563EB; background: #EFF6FF; }
.flow-drop input[type=file] { display: block; position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0; z-index: 2; cursor: pointer; }
.flow-drop.is-compact { display: flex; align-items: center; justify-content: space-between; gap: 16px; text-align: left; padding: 12px 16px; }
.flow-drop.is-compact h2 { margin: 0; font-size: 14px; font-weight: 600; }
.flow-drop.is-compact .flow-btn { margin-top: 0; }
.flow-upload-stack { display: flex; flex-direction: column; gap: 16px; }
.flow-file-row { display: flex; align-items: center; gap: 12px; padding: 12px 16px; border-bottom: 1px solid #E2E8F0; margin: 0; }
.flow-file-row:last-child { border-bottom: 0; }
.flow-file-row.is-primary { background: #EFF6FF; }
.flow-radio { accent-color: #2563EB; width: 16px; height: 16px; }
.flow-log-line { display: grid; grid-template-columns: 64px 1fr auto; gap: 12px; padding: 10px 0; border-bottom: 1px solid #E2E8F0; }
.flow-log-line:last-child { border-bottom: 0; }
.flow-log-line.is-pending { opacity: .4; }
.flow-compare { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px; padding: 12px 16px; }
.flow-diff-option { border-top: 1px solid #E2E8F0; transition: background-color 120ms ease, box-shadow 120ms ease; }
.flow-diff-option:hover { background: #F8FAFC; }
.flow-diff-option:has(.flow-radio:checked) { background: transparent; }
.flow-diff-option .flow-choice { display:flex; width:100%; max-width:none; box-sizing:border-box; min-width:0; overflow-wrap:anywhere; border:1px solid transparent; border-radius:6px; padding:12px 16px; }
.flow-diff-option .flow-choice:has(:checked) { border-color:#2563EB; background:#EFF6FF; }
.flow-diff-option .flow-src-card { min-width:0; overflow-wrap:anywhere; }
.flow-src-card { border: 1px solid #E2E8F0; border-radius: 6px; padding: 10px 12px; background: #F8FAFC; }
.flow-src-card.is-suggested { border-color: #93C5FD; background: #EFF6FF; }
.flow-src-card .doc { display: inline-flex; border: 1px solid #E2E8F0; border-radius: 999px; padding: 2px 8px; background: #F1F5F9; font-size: 12px; font-weight: 500; color: #475569; text-transform: none; letter-spacing: 0; text-decoration: none; }
.flow-src-card .val { font-family: inherit; font-weight: 700; font-size: 16px; line-height: 1.35; color: #0F172A; margin: 8px 0 4px; font-variant-numeric: tabular-nums; }
.flow-src-card .quote { font-size: 12px; line-height: 1.5; font-style: italic; color: #64748B; }
.flow-choice { display: flex; gap: 12px; align-items: flex-start; padding: 16px; cursor: pointer; margin: 0; }
.flow-choice:hover { background: #F8FAFC; }
.flow-choice.is-picked,
.flow-choice:has(:checked) { background: #EFF6FF; }
#flow-diffs-body .flow-radio { appearance: none; width: 20px; height: 20px; flex: 0 0 20px; margin: 2px 0 0; border: 2px solid #94A3B8; border-radius: 999px; background: #FFFFFF; cursor: pointer; }
#flow-diffs-body .flow-radio:checked { border: 6px solid #2563EB; }
#flow-diffs-body .flow-radio:focus-visible { outline: 2px solid #2563EB; outline-offset: 2px; }
.flow-choice-content { min-width: 0; flex: 1; }
.flow-choice-value-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.flow-choice-value { color: #0F172A; font-size: 16px; line-height: 1.35; font-weight: 700; }
.flow-choice-value[data-technical="true"] { font-family: "JetBrains Mono", "SF Mono", monospace; font-variant-numeric: tabular-nums; }
.flow-suggestion-badge { display: inline-flex; align-items: center; border-radius: 999px; padding: 2px 8px; background: #EFF6FF; color: #1D4ED8; font-size: 12px; font-weight: 600; }
.flow-choice-sources { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
.flow-source-chip { display: inline-flex; align-items: center; min-height: 20px; border: 1px solid #E2E8F0; border-radius: 4px; padding: 2px 8px; background: #F1F5F9; color: #475569; font-size: 11px; font-weight: 500; line-height: 1.35; text-decoration: none; overflow-wrap:anywhere; }
.flow-src-card .doc { border-radius:4px; font-size:11px; }
.flow-src-card .doc a { color:inherit; text-decoration:none; }
.flow-manual-value { padding:12px 16px; }
.flow-manual-value > summary, .flow-evidence-quote > summary { display:inline-block; width:auto; font-size:13px; color:#2563EB; font-weight:500; cursor:pointer; list-style:none; }
.flow-manual-value > summary::after, .flow-evidence-quote > summary::after { content:none; }
.flow-manual-value > summary::-webkit-details-marker, .flow-evidence-quote > summary::-webkit-details-marker { display:none; }
.flow-review-table-wrap { overflow-x:auto; }
.flow-single-source-table { table-layout:fixed; font-size:13px; }
.flow-single-source-table th:nth-child(1) { width:24%; }
.flow-single-source-table th:nth-child(2) { width:28%; }
.flow-single-source-table th:nth-child(3) { width:32%; }
.flow-single-source-table th:nth-child(4) { width:16%; }
.flow-single-source-table td { overflow-wrap:anywhere; }
.flow-amount-warning { color:#92400e; font-size:12px; font-weight:400; margin-top:4px; }
.flow-amount-warning:empty { display:none; }
.flow-single-source-table tr:has(.flow-amount-warning:not(:empty)) { background:#fffbeb; box-shadow:inset 3px 0 #f59e0b; }
.flow-single-source-table .flow-review-value { font-weight:600; }
.flow-single-source-table .flow-manual-value { padding:0; }
.flow-inline-editor { display:none; gap:6px; align-items:center; flex-wrap:wrap; }
.flow-single-source-table tr.is-editing .flow-inline-editor { display:flex; }
.flow-single-source-table tr.is-editing .flow-inline-read,
.flow-single-source-table tr.is-editing .flow-inline-saved { display:none; }
.flow-single-source-table .flow-review-value .flow-inline-editor { flex-wrap:nowrap; }
.flow-single-source-table .flow-inline-editor input { min-width:0; width:100%; max-width:calc(100% - 24px); flex:1; height:34px; margin:0; padding:4px 8px; border-color:#2563EB; }
.flow-single-source-table form { margin:0; padding:0; }
.flow-inline-action { border:0; background:none; padding:0; color:#2563EB; font:inherit; font-size:13px; cursor:pointer; }
.flow-inline-saved { display:block; color:#166534; font-size:11px; }
.flow-manual-form { display:flex; align-items:flex-end; gap:8px; max-width:540px; margin-top:12px; }
.flow-manual-form > label { min-width:0; flex:1; margin:0; }
.flow-manual-form input { width:100%; min-width:0; margin:0; }
.flow-manual-form button { flex:none; width:auto; height:38px; margin:0; }
html:has(#flow-diffs-body), html:has(#flow-diffs-body) body { margin:0; overflow-x:clip; overflow-y:visible; }
main:has(#flow-diffs-body), main:has(#flow-diffs-body) > #main-content { overflow:visible !important; }
.flow-review-sources { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px; }
.flow-evidence-quote { margin:0; }
.flow-evidence-quote[open] { flex-basis:100%; }
.flow-evidence-quote > summary { color:#64748B; font-size:12px; }
a.flow-source-chip:hover { border-color: #93C5FD; color: #1D4ED8; background: #EFF6FF; }
.flow-choice-quote { margin: 8px 0 0; color: #64748B; font-size: 12px; line-height: 1.5; font-style: italic; }
.flow-choice-note { margin-top: 8px; color: #64748B; font-size: 12px; line-height: 1.5; }
.flow-conflict-h { display: flex; align-items: center; gap: 8px; padding: 16px; }
.flow-conflict-title { color: #0F172A; font-size: 16px; line-height: 1.25; font-weight: 600; }
.flow-conflict-count { border-radius: 999px; padding: 2px 8px; background: #F1F5F9; color: #475569; font-size: 12px; font-weight: 500; }
table.flow-data { width: 100%; border-collapse: collapse; }
table.flow-data th { text-align: left; font-size: 12px; font-weight: 600; color: #64748B; background: #F8FAFC; padding: 10px 12px; border-bottom: 1px solid #E2E8F0; }
table.flow-data td { padding: 12px; border-bottom: 1px solid #E2E8F0; vertical-align: top; text-align: left; }
table.flow-data th.flow-num, table.flow-data td.flow-num { text-align: right; }
table.flow-data td.flow-click { color: #2563EB; font-weight: 600; cursor: pointer; text-decoration: underline; text-underline-offset: 3px; }
table.flow-data td.flow-click:hover { background: #EFF6FF; }
.flow-kv .k { color: #64748B; display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.flow-source-card { background: #F8FAFC; border-left: 3px solid #2563EB; border-radius: 0 6px 6px 0; padding: 12px; margin-bottom: 8px; }
.flow-source-meta { font-size: 11px; text-transform: uppercase; letter-spacing: 0.04em; color: #64748B; font-weight: 600; margin-bottom: 4px; }
.flow-source-quote { font-size: 14px; color: #0F172A; font-weight: 500; line-height: 1.5; }
.flow-source-note { font-size: 12px; color: #64748B; margin-top: 4px; line-height: 1.5; }
.flow-taric-code { display: inline-flex; gap: 0.35em; font-family: "JetBrains Mono", "SF Mono", monospace; font-weight: 700; font-variant-numeric: tabular-nums; }
.flow-taric-code.is-lg { font-size: 20px; color: #0F172A; }
.flow-taric-code.is-muted { font-weight: 600; color: #64748B; font-size: 13px; }
.flow-candidate { padding: 10px 0; border-bottom: 1px solid #E2E8F0; }
.flow-candidate:last-of-type { border-bottom: 0; }
.flow-candidate-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.flow-candidate-reason { font-size: 12px; color: #64748B; margin-top: 4px; line-height: 1.5; }
.flow-ledger { margin: 12px 0 16px; font-variant-numeric: tabular-nums; }
.flow-ledger-row { display: grid; grid-template-columns: 1fr auto; gap: 16px; align-items: baseline; padding: 6px 0; }
.flow-ledger-row span:last-child { font-family: "JetBrains Mono", "SF Mono", monospace; text-align: right; color: #0F172A; }
.flow-ledger-row .op { color: #64748B; margin-right: 8px; font-weight: 500; }
.flow-ledger-row.is-total { border-top: 1px solid #E2E8F0; margin-top: 4px; padding-top: 10px; font-weight: 600; color: #0F172A; }
.flow-footer-bar { position: sticky; bottom: 0; flex: 0 0 auto; margin-top: auto; align-self: stretch; height: auto; min-height: 0; background: #FFFFFF; border-top: 1px solid #E2E8F0; padding: 8px 24px; display: flex; align-items: center; gap: 12px; z-index: 10; }
.flow-footer-bar .flow-btn { height: 40px; min-height: 40px; margin: 0 !important; box-sizing: border-box; display: inline-flex; align-items: center; justify-content: center; line-height: 1.2; white-space: nowrap; }
#flow-root > #flow-diffs-footer .flow-footer-bar {
  position: static;
  z-index: 1;
  justify-content: flex-end;
  border: 1px solid #E2E8F0;
  border-radius: 8px;
  box-shadow: 0 1px 2px 0 rgba(0,0,0,.05);
}
.flow-btn:disabled,
.flow-btn[disabled] { pointer-events: none; }
.flow-hint { font-size: 12px; color: #64748B; }
.flow-footer-progress { color: #334155; font-weight: 600; font-variant-numeric: tabular-nums; }
.flow-spacer { flex: 1; }
.flow-sheet { position: fixed; top: 0; right: 0; bottom: 0; width: 420px; background: #FFFFFF; border-left: 1px solid #E2E8F0; display: none; flex-direction: column; z-index: 1050; box-shadow: -4px 0 24px rgba(15, 23, 42, 0.08); }
.flow-sheet.is-open { display: flex; }
.flow-sheet-h { padding: 24px 24px 16px; border-bottom: 1px solid #E2E8F0; }
.flow-sheet-b { padding: 16px 24px; overflow: auto; flex: 1; }
.flow-sheet-f { padding: 16px 24px; border-top: 1px solid #E2E8F0; display: flex; gap: 8px; }
.flow-sheet-f .flow-btn { flex: 1; white-space: nowrap; }
input.flow-text, select.flow-text { width: 100%; border: 1px solid #E2E8F0; border-radius: 6px; padding: 8px 10px; font: inherit; }
input.flow-text:focus, select.flow-text:focus { outline: 2px solid #2563EB; outline-offset: 1px; }
#flow-draft-body { text-align: left; }
#flow-draft-body .flow-card.flow-pad {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  text-align: left;
}
#flow-draft-body .flow-kv,
#flow-draft-body .flow-kv-field {
  text-align: left;
  align-items: flex-start;
}
#flow-draft-body .flow-kv { display: flex; flex-direction: column; gap: 16px; width: 100%; }
#flow-draft-body .flow-kv-field { display: flex; flex-direction: column; gap: 4px; width: 100%; min-width: 0; }
#flow-draft-body .flow-kv-field .k { justify-content: flex-start; width: 100%; }
#flow-draft-body input.flow-text,
#flow-draft-body select.flow-text {
  appearance: none;
  -webkit-appearance: none;
  border: 1px solid transparent;
  background: transparent;
  box-shadow: none;
  padding: 4px 8px;
  width: 100%;
  max-width: 100%;
  box-sizing: border-box;
  text-align: left;
  color: #0F172A;
  text-overflow: ellipsis;
  white-space: nowrap;
  overflow: hidden;
}
#flow-draft-body input.flow-text:hover,
#flow-draft-body select.flow-text:hover {
  background: #F1F5F9;
  border-color: #E2E8F0;
}
#flow-draft-body input.flow-text:focus,
#flow-draft-body input.flow-text:focus-visible,
#flow-draft-body select.flow-text:focus,
#flow-draft-body select.flow-text:focus-visible {
  background: #FFFFFF;
  border-color: #2563EB;
  outline: 2px solid #2563EB !important;
  outline-offset: 0;
  text-overflow: clip;
}
#flow-draft-body table.flow-data td { vertical-align: middle; padding: 8px 12px; }
#flow-draft-body table.flow-data td.flow-num .flow-cell-plain { justify-content: flex-end; width: 100%; }
#flow-draft-body table.flow-data td.flow-num input.flow-text {
  text-align: right;
  flex: 1 1 auto;
  width: auto;
  min-width: 0;
  font-variant-numeric: tabular-nums;
}
#flow-draft-body .flow-duty-edit { justify-content: flex-end; }
#flow-draft-body .flow-duty-edit input.flow-text { width: 72px; text-align: right; flex: none; }
#flow-draft-body table.flow-data td { vertical-align: middle; padding: 8px 12px; }
#flow-draft-body table.flow-data td.flow-num .flow-cell-plain { justify-content: flex-end; width: 100%; }
#flow-draft-body table.flow-data td.flow-num input.flow-text {
  text-align: right;
  flex: 1 1 auto;
  width: auto;
  min-width: 0;
  font-variant-numeric: tabular-nums;
}
#flow-draft-body .flow-duty-edit { justify-content: flex-end; }
#flow-draft-body .flow-duty-edit input.flow-text { width: 72px; text-align: right; flex: none; }
.flow-kv { display: grid; grid-template-columns: 140px 1fr; gap: 8px 16px; align-items: center; }
.flow-kv-field { display: flex; flex-direction: column; gap: 4px; min-width: 0; width: 100%; }
.flow-cell-edit { display: flex; flex-direction: column; gap: 8px; min-width: 160px; }
.flow-duty-edit { display: flex; align-items: center; gap: 8px; min-width: 96px; }
.flow-duty-edit input.flow-text { width: 72px; padding: 8px; }
.flow-duty-suffix { color: #64748B; font-weight: 600; }
.flow-line-no { width: 56px; }
.flow-scan-wrap { max-width: 800px; margin: 0 auto; }
.flow-card-h { padding: 16px; border-bottom: 1px solid #E2E8F0; display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.flow-card-h .flow-doc-state { font-size: 12px; flex-shrink: 0; }
.flow-banner .flow-doc-state { justify-content: flex-start; }
.flow-footer-bar .flow-doc-state { font-size: 12px; }
.flow-card-h h3 { margin: 0; font-size: 14px; font-weight: 600; color: #0F172A; letter-spacing: -0.01em; }
.flow-doc-row { display: flex; align-items: center; gap: 12px; padding: 12px 16px; border-bottom: 1px solid #E2E8F0; min-height: 52px; }
.flow-doc-row:last-child { border-bottom: 0; }
.flow-doc-row:hover { background: #F8FAFC; }
.flow-doc-file { display: flex; align-items: center; gap: 10px; flex: 1; min-width: 0; cursor: pointer; border-radius: 6px; padding: 4px 0; background: transparent; border: 0; text-align: left; font: inherit; }
.flow-doc-file:focus-visible { outline: 2px solid #2563EB; outline-offset: 2px; }
.flow-doc-hint { font-size: 11px; color: #64748B; font-weight: 400; margin-top: 2px; }
.flow-doc-icon { width: 28px; height: 28px; border-radius: 6px; background: #FEF2F2; color: #B91C1C; display: flex; align-items: center; justify-content: center; flex-shrink: 0; font-size: 9px; font-weight: 700; letter-spacing: 0.04em; }
.flow-doc-name { font-weight: 500; color: #0F172A; line-height: 1.35; overflow-wrap: anywhere; }
.flow-doc-aside { display: flex; align-items: center; justify-content: flex-end; gap: 8px; flex-shrink: 0; }
.flow-doc-state { display: flex; align-items: center; gap: 8px; font-size: 12px; color: #64748B; white-space: nowrap; }
.flow-doc-state.is-processing { color: #2563EB; font-weight: 500; }
.flow-spinner { width: 14px; height: 14px; border: 2px solid #BFDBFE; border-top-color: #2563EB; border-radius: 50%; animation: flow-spin .7s linear infinite; display: inline-block; box-sizing: border-box; }
.flow-spinner-lg { width: 28px; height: 28px; border-width: 3px; }
.flow-spinner-xl { width: 56px; height: 56px; border-width: 5px; }
.htmx-indicator { display: none; }
.htmx-request.htmx-indicator, .htmx-request .htmx-indicator { display: flex; }
.flow-busy { position: fixed; inset: 0; z-index: 1040; background: rgba(248,250,252,.78); align-items: center; justify-content: center; pointer-events: all; }
#flow-draft-body[aria-busy=true]::before,
.flow-busy::before,
.flow-busy[aria-busy]::before,
.flow-busy[aria-busy=true]::before,
.flow-btn[aria-busy=true]::before {
  content: none !important;
  display: none !important;
  width: 0 !important;
  height: 0 !important;
  border: 0 !important;
}
.flow-busy-inner { display: flex; flex-direction: column; align-items: center; gap: 16px; }
.flow-busy-title { font-size: 16px; font-weight: 600; color: #0F172A; }
.flow-pending { min-height: 0; display: flex; flex-direction: column; align-items: center; justify-content: flex-start; padding: 48px 24px; text-align: center; }
.flow-pending .flow-busy-title { font-size: 18px; max-width: 420px; }
.flow-progress { height: 8px; background: #E2E8F0; border-radius: 999px; overflow: hidden; margin: 8px 0 24px; max-width: 360px; }
.flow-progress-fill { height: 100%; background: #2563EB; border-radius: 999px; }
.flow-skel { height: 12px; background: #E2E8F0; border-radius: 6px; animation: flow-skel 1.2s ease-in-out infinite; }
.flow-skel-lg { height: 28px; width: 160px; }
.flow-qty-field { display: flex; flex-direction: column; gap: 4px; }
.flow-cell-plain { display: flex; align-items: center; gap: 6px; min-width: 0; }
.flow-text.is-blocking,
#flow-draft-body input.flow-text.is-blocking {
  border: 1px solid #EF4444;
  background: #FEF2F2;
  box-shadow: none;
}
#flow-draft-body input.flow-text.is-blocking::placeholder { color: #991B1B; opacity: 0.8; }
#flow-draft-body input.flow-text.is-blocking:hover {
  background: #FEE2E2;
  border-color: #EF4444;
}
#flow-draft-body input.flow-text.is-blocking:focus,
#flow-draft-body input.flow-text.is-blocking:focus-visible {
  background: #FFFFFF;
  border-color: #2563EB;
  outline: 2px solid #2563EB !important;
  outline-offset: 0;
}
.flow-source-hint {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  border-radius: 999px;
  background: #E2E8F0;
  color: #64748B;
  font-size: 10px;
  font-weight: 700;
  font-style: italic;
  font-family: Georgia, "Times New Roman", serif;
  line-height: 1;
  cursor: help;
  flex-shrink: 0;
}
.flow-source-hint.is-warn { background: #FEF9C3; color: #854D0E; }
.flow-source-hint:hover, .flow-source-hint:focus-visible { background: #CBD5E1; color: #334155; }
.flow-source-hint.is-warn:hover, .flow-source-hint.is-warn:focus-visible { background: #FDE047; color: #854D0E; }
.flow-source-hint[data-tip]::after {
  content: attr(data-tip);
  position: absolute;
  left: 50%;
  bottom: calc(100% + 6px);
  transform: translateX(-50%);
  background: #0F172A;
  color: #FFFFFF;
  font-size: 11px;
  font-weight: 500;
  font-style: normal;
  font-family: inherit;
  line-height: 1.3;
  padding: 4px 8px;
  border-radius: 6px;
  white-space: nowrap;
  opacity: 0;
  pointer-events: none;
  z-index: 6;
}
.flow-source-hint[data-tip]:hover::after,
.flow-source-hint[data-tip]:focus-visible::after { opacity: 1; }
.flow-details { border: 0; }
.flow-details > summary { cursor: pointer; list-style: none; }
.flow-details > summary::-webkit-details-marker { display: none; }
.flow-sheet-acc { border-top: 1px solid #E2E8F0; padding: 12px 0; }
.flow-sheet-acc > summary { font-size: 12px; font-weight: 500; color: #64748B; text-transform: uppercase; letter-spacing: 0.04em; cursor: pointer; }
.flow-link { color: #2563EB; font-weight: 600; text-decoration: none; }
.flow-link:hover { text-decoration: underline; }
.visually-hidden { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }
#flow-root:has(.flow-modal-back) .flow-footer-bar { visibility: hidden; pointer-events: none; }
@keyframes flow-skel { 50% { opacity: .45; } }
.flow-check { width: 16px; height: 16px; border-radius: 50%; background: #DCFCE7; color: #166534; display: inline-flex; align-items: center; justify-content: center; font-size: 11px; font-weight: 700; }
.flow-scan-summary { display: flex; align-items: center; gap: 12px; padding: 12px 16px; border-top: 1px solid #E2E8F0; }
.flow-scan-summary.is-warn { background: #FEF9C3; color: #854D0E; }
.flow-scan-summary .msg { flex: 1; }
.flow-type-select {
  appearance: none !important;
  -webkit-appearance: none !important;
  min-width: 148px;
  max-width: 220px;
  border-radius: 8px;
  padding: 4px 22px 4px 8px !important;
  padding-inline-end: 22px !important;
  font-size: 12px;
  font-weight: 600;
  border: 1px solid #CBD5E1;
  background-color: #F1F5F9;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 12 12'%3E%3Cpath fill='none' stroke='%2364748B' stroke-width='1.6' stroke-linecap='round' stroke-linejoin='round' d='M2.5 4.5 6 8l3.5-3.5'/%3E%3C/svg%3E") !important;
  background-repeat: no-repeat !important;
  background-position: right 6px center !important;
  background-size: 10px !important;
  color: #64748B;
}
.flow-type-select::-ms-expand { display: none; }
.flow-type-select.is-info { background-color: #EFF6FF; color: #2563EB; }
.flow-type-select.is-warn { background-color: #FEF9C3; color: #854D0E; }
.flow-viewer { width: min(1440px, calc(100vw - 32px)); height: min(960px, calc(100vh - 32px)); height: min(960px, calc(100dvh - 32px)); background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; display: flex; flex-direction: column; box-shadow: 0 10px 15px -3px rgba(0,0,0,.1); }
.flow-modal-back.flow-preview-back { padding: 16px; }
.flow-viewer-h { padding: 16px 24px; border-bottom: 1px solid #E2E8F0; display: flex; align-items: center; gap: 12px; }
.flow-viewer-h h2 { margin: 0; font-size: 16px; min-width: 0; overflow-wrap: anywhere; }
.flow-viewer-tools { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.flow-viewer-zoom { font-variant-numeric: tabular-nums; color: #64748B; font-size: 12px; font-weight: 600; min-width: 40px; text-align: center; }
.flow-viewer-b { flex: 1; min-height: 0; overflow: auto; background: #F1F5F9; display: flex; justify-content: center; align-items: stretch; padding: 16px; }
.flow-preview-frame { display: block; flex: 1 0 100%; background: #fff; width: 100%; height: 100%; min-height: 0; border: 1px solid #E2E8F0; transform-origin: top center; }
@media (max-width: 640px) {
  .flow-modal-back.flow-preview-back { padding: 8px; }
  .flow-viewer { width: calc(100vw - 16px); height: calc(100vh - 16px); height: calc(100dvh - 16px); }
  .flow-viewer-h { padding: 12px; align-items: flex-start; flex-wrap: wrap; }
  .flow-viewer-h h2 { width: 100%; }
  .flow-viewer-tools { width: 100%; margin-left: 0; justify-content: flex-end; }
  .flow-viewer-b { padding: 8px; }
}
@keyframes flow-spin { to { transform: rotate(360deg); } }
.flow-tip {
  display: flex; align-items: flex-start; gap: 8px;
  margin: 0 0 16px; padding: 10px 12px; border-radius: 8px;
  background: #EFF6FF; color: #1E40AF; font-size: 13px; line-height: 1.45;
}
.flow-wait-status { padding: 16px 16px 12px; }
.flow-wait-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; margin-bottom: 12px; }
.flow-wait-now { display: flex; align-items: flex-start; gap: 10px; min-width: 0; }
.flow-wait-now strong { display: block; color: #0F172A; font-size: 14px; font-weight: 600; }
.flow-wait-now.is-done strong { color: #166534; }
.flow-micro {
  display: block; color: #64748B; font-size: 12px; margin-top: 4px;
  font-family: "JetBrains Mono", "SF Mono", ui-monospace, monospace;
  min-height: 18px;
}
.flow-wait-count {
  flex-shrink: 0; text-align: right; font-variant-numeric: tabular-nums;
  color: #0F172A; font-weight: 600; font-size: 14px;
}
.flow-wait-count-sub { display: block; font-weight: 500; color: #64748B; font-size: 12px; margin-top: 2px; }
.flow-wait-status .flow-progress { max-width: none; margin: 0 0 16px; }
.flow-wait-status .flow-progress-fill { transition: width .45s ease; }
.flow-wait-stages { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; list-style: none; margin: 0; padding: 0; }
.stage-item {
  border: 1px solid #E2E8F0; border-radius: 8px; padding: 10px 12px; background: #F8FAFC;
  min-height: 64px;
}
.stage-item .k { font-size: 11px; font-weight: 600; color: #64748B; text-transform: uppercase; letter-spacing: .04em; margin-bottom: 6px; display: flex; align-items: center; gap: 6px; }
.stage-item .v { font-size: 13px; font-weight: 600; color: #334155; line-height: 1.35; }
.stage-item.is-done { background: #F0FDF4; border-color: #BBF7D0; }
.stage-item.is-done .k, .stage-item.is-done .v { color: #166534; }
.stage-item.is-current {
  border-color: #93C5FD;
  background: #EFF6FF;
  box-shadow: inset 0 0 0 1px #93C5FD;
  animation: stage-pulse 1.8s ease-in-out infinite;
}
.stage-item.is-current .k { color: #2563EB; }
.stage-item.is-current .v { color: #1E40AF; }
@keyframes stage-pulse {
  0%, 100% { box-shadow: inset 0 0 0 1px #93C5FD; background: #EFF6FF; }
  50% { box-shadow: inset 0 0 0 2px #2563EB; background: #DBEAFE; }
}
.flow-wait-grid { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(300px, .85fr); gap: 16px; margin-top: 16px; align-items: start; }
.lock-note { font-size: 12px; color: #64748B; font-weight: 400; }
.flow-bucket-h {
  padding: 12px 16px 6px; font-size: 11px; font-weight: 600;
  color: #64748B; text-transform: uppercase; letter-spacing: .04em;
}
.flow-bucket-h.is-split { border-top: 1px solid #E2E8F0; }
.flow-fact-row {
  display: grid; grid-template-columns: 132px 1fr; gap: 12px; align-items: center;
  padding: 10px 16px; border-bottom: 1px solid #E2E8F0; min-height: 44px;
}
.flow-bucket .flow-fact-row:last-child { border-bottom: 0; }
.flow-fact-row.is-anon { grid-template-columns: 80px 1fr; }
.flow-fact-row .k { color: #64748B; font-size: 12px; }
.flow-fact-row .v { color: #0F172A; font-weight: 600; min-width: 0; overflow-wrap: anywhere; }
.flow-skel.is-label { width: 72px; }
.flow-skel.is-value { width: 72%; max-width: 160px; }
.flow-compare-note {
  margin: 12px 16px 16px; padding: 10px 12px; border-radius: 8px;
  background: #FEF9C3; color: #854D0E; font-size: 12px; line-height: 1.5;
}
.flow-wait-cta { color: #64748B; font-size: 12px; font-weight: 500; }
@media (max-width: 960px) {
  .flow-wait-grid { grid-template-columns: 1fr; }
  .flow-wait-stages { grid-template-columns: 1fr 1fr; }
  .flow-fact-row { grid-template-columns: 1fr; gap: 2px; }
}
@media (prefers-reduced-motion: reduce) {
  .flow-spinner { animation: none; }
  .flow-skel { animation: none; }
  .flow-busy { transition: none; }
  .stage-item.is-current { animation: none; }
  .flow-wait-status .flow-progress-fill { transition: none; }
}
.flow-modal-back { position: fixed; inset: 0; background: rgba(15,23,42,.4); display: flex; align-items: center; justify-content: center; z-index: 1060; padding: 24px; }
.flow-modal { width: min(560px, 100%); background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 24px; box-shadow: 0 10px 15px -3px rgba(0,0,0,.1); }
.flow-matched { padding: 12px 0; border-bottom: 1px solid #E2E8F0; display: grid; grid-template-columns: 240px 1fr auto; gap: 16px; align-items: center; color:#334155; font-size:14px; }
.flow-matched:last-child { border-bottom: 0; }
.flow-matched-meta { display:flex; flex-direction:column; align-items:flex-start; gap:4px; min-width:0; }
.flow-matched-value { color:#0F172A; font-weight:600; }
.flow-matched-source { font-size:12px; color:#64748B; overflow-wrap:anywhere; }
@media (max-width: 650px) {
  .flow-matched { grid-template-columns:minmax(100px, 1fr) minmax(120px, 2fr) auto; gap:8px; }
  .flow-single-source-table { min-width:680px; }
}
.flow-field-row { display: grid; grid-template-columns: minmax(220px, 1fr) 2fr auto; gap: 12px; padding: 10px 12px; border-bottom: 1px solid #E2E8F0; align-items: center; }
.flow-field-row:last-child { border-bottom: 0; }
.flow-field-row > *, .flow-field-row form > input { min-width: 0; }
.flow-decl-sources { display: flex; flex-direction: column; gap: 4px; font-size: 12px; overflow-wrap: anywhere; }
@media (max-width: 900px) {
  .flow-diff-option { grid-template-columns:1fr; }
  #flow-root:has(#flow-diffs-body) .flow-stepper { flex-wrap:wrap; }
  .flow-grid-2, .flow-grid-3, .flow-compare { grid-template-columns: 1fr; }
  .flow-sheet { width: 100%; }
}
#flow-root { --flow-gutter: 24px; }
@media (min-width: 1440px) { #flow-root { --flow-gutter: 28px; } }
@media (min-width: 1800px) { #flow-root { --flow-gutter: 32px; } }
#flow-root .flow-meta-bar,
#flow-root .flow-stepper,
#flow-root .flow-footer-bar { padding-left: var(--flow-gutter); padding-right: var(--flow-gutter); }
#flow-draft-body > .flow-stage.is-wide {
  padding-left: var(--flow-gutter);
  padding-right: var(--flow-gutter);
  box-sizing: border-box;
}
#flow-draft-body .flow-table-toolbar {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 16px;
  border-bottom: 1px solid #E2E8F0;
  background: #F8FAFC;
  font-size: 12px;
  font-weight: 500;
  color: #64748B;
  line-height: 1.5;
}
#flow-draft-body .flow-table-toolbar .bi {
  color: #64748B;
  font-size: 14px;
  line-height: 1.5;
  flex-shrink: 0;
}
#flow-draft-body .flow-processing-banner {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 16px;
  border: 1px solid #BFDBFE;
  border-radius: 8px;
  background: #EFF6FF;
  text-align: left;
}
#flow-draft-body .flow-processing-banner .flow-banner-icon { color: #2563EB; margin-top: 2px; }
#flow-draft-body .flow-processing-title { color: #1E3A8A; font-size: 14px; font-weight: 600; line-height: 1.35; }
#flow-draft-body .flow-processing-subtitle { margin-top: 2px; color: #475569; font-size: 12px; line-height: 1.5; }
#flow-draft-body .flow-skeleton-cell {
  display: inline-block;
  height: 18px;
  width: 80%;
  border-radius: 4px;
  background: #E2E8F0;
  animation: flow-skeleton-pulse 1.5s cubic-bezier(0.4, 0, 0.6, 1) infinite;
}
@keyframes flow-skeleton-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.4; } }
@media (prefers-reduced-motion: reduce) {
  #flow-draft-body .flow-skeleton-cell,
  #flow-draft-body .flow-spinner { animation: none; }
}
#flow-draft-body .flow-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 0;
  margin-bottom: 16px;
}
#flow-draft-body button.flow-strip-col {
  display: block;
  width: 100%;
  text-align: left;
  font: inherit;
  color: inherit;
  background: transparent;
  cursor: pointer;
  padding: 16px 20px;
  border: 0;
  border-right: 1px solid #E2E8F0;
  min-width: 0;
}
#flow-draft-body button.flow-strip-col:last-child { border-right: 0; }
#flow-draft-body button.flow-strip-col:hover { background: #EFF6FF; }
#flow-draft-body button.flow-strip-col.is-open { background: #EFF6FF; box-shadow: inset 0 0 0 1px #2563EB; }
#flow-draft-body button.flow-strip-col.is-dirty { box-shadow: inset 3px 0 0 #CA8A04; }
#flow-draft-body button.flow-strip-col.is-open.is-dirty {
  box-shadow: inset 3px 0 0 #CA8A04, inset 0 0 0 1px #2563EB;
}
#flow-draft-body input.is-missing, #flow-decl-body input.is-missing {
  background: #FFFBEB; border: 1px solid #D97706;
}
#flow-draft-body button.flow-strip-col.is-missing,
#flow-draft-body .flow-cell-chip.flow-duty-unavailable {
  background: #FFFBEB;
  box-shadow: inset 3px 0 0 #D97706;
}
#flow-draft-body button.flow-strip-col.is-missing .flow-strip-line,
#flow-draft-body .flow-cell-chip.flow-duty-unavailable .flow-duty-status { color: #92400E; }
#flow-draft-body button.flow-strip-col.is-missing:hover,
#flow-draft-body .flow-cell-chip.flow-duty-unavailable:hover { background: #FEF3C7; }
#flow-draft-body button.flow-strip-col.is-missing.is-open {
  background: #FEF3C7;
  box-shadow: inset 3px 0 0 #D97706, inset 0 0 0 1px #D97706;
}
#flow-draft-body .flow-strip-col .flow-label {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
#flow-draft-body .flow-strip-col .flow-label::after {
  content: "›";
  color: #2563EB;
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0;
  text-transform: none;
  line-height: 1;
}
#flow-draft-body .flow-strip-line {
  color: #0F172A;
  font-weight: 600;
  margin-top: 4px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
#flow-draft-body .flow-strip-sub {
  font-size: 12px;
  color: #64748B;
  margin-top: 2px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
#flow-draft-body .flow-table-card { overflow-x: auto; overflow-y: visible; }
#flow-draft-body .flow-edit-cell { display: flex; flex-direction: column; gap: 8px; min-width: 0; width: 100%; }
#flow-draft-body .flow-edit-cell > * { min-width: 0; max-width: 100%; box-sizing: border-box; }
#flow-draft-body .flow-source-action { white-space: normal; overflow-wrap: anywhere; max-width: 100%; box-sizing: border-box; }
#flow-draft-body .flow-edit-cell .flow-source-action { align-self: flex-start; font-size: 12px; padding: 4px; white-space: nowrap; }
#flow-draft-body table.flow-data { table-layout: fixed; width: 100%; }
#flow-draft-body table.flow-data col.flow-col-row { width: 3%; }
#flow-draft-body table.flow-data col.flow-col-desc { width: 24%; }
#flow-draft-body table.flow-data col.flow-col-qty { width: 7%; }
#flow-draft-body table.flow-data col.flow-col-kg { width: 8.5%; }
#flow-draft-body table.flow-data col.flow-col-chip { width: 12.5%; }
#flow-draft-body table.flow-data th, #flow-draft-body table.flow-data td {
  padding-left: 10px;
  padding-right: 10px;
  min-width: 0;
}
#flow-draft-body table.flow-data tbody tr { height: 1px; }
#flow-draft-body table.flow-data td {
  height: 100%;
  min-height: 64px;
  vertical-align: top;
}
#flow-draft-body table.flow-data input.flow-cell-in {
  width: 100%;
  max-width: 100%;
  min-width: 0;
  overflow: visible;
  text-overflow: clip;
  white-space: nowrap;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 6px 8px;
}
#flow-draft-body table.flow-data input.flow-cell-in-num {
  text-align: right;
  font-family: "JetBrains Mono", "SF Mono", monospace;
  font-variant-numeric: tabular-nums;
  padding-left: 4px;
  padding-right: 6px;
}
#flow-draft-body table.flow-data input.flow-cell-in.is-dirty {
  border-color: #FDE68A;
  background: #FEF9C3;
}
#flow-draft-body .flow-cell-chip {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 2px;
  width: 100%;
  height: 100%;
  max-width: 100%;
  min-width: 0;
  min-height: 52px;
  box-sizing: border-box;
  border: 1px solid #E2E8F0;
  background: #fff;
  border-radius: 6px;
  padding: 8px 10px;
  cursor: pointer;
  color: #0F172A;
  font: inherit;
  text-align: left;
}
#flow-draft-body .flow-cell-chip:hover { border-color: #93C5FD; background: #EFF6FF; }
#flow-draft-body .flow-cell-chip.is-open { border-color: #2563EB; background: #EFF6FF; }
#flow-draft-body .flow-cell-chip.is-seen .flow-chip-code { color: #1E40AF; }
#flow-draft-body .flow-chip-code {
  font-family: "JetBrains Mono", "SF Mono", monospace;
  font-weight: 700;
  font-size: 13px;
  line-height: 20px;
  min-height: 20px;
  color: #2563EB;
  white-space: nowrap;
  max-width: 100%;
}
#flow-draft-body .flow-chip-meta {
  font-size: 11px;
  line-height: 16px;
  min-height: 16px;
  height: 16px;
  color: #64748B;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
#flow-draft-body .flow-cell-chip.is-warn { border-color: #FDE68A; background: #FEF9C3; }
#flow-draft-body .flow-cell-chip.is-warn .flow-chip-code {
  color: #854D0E;
  font-family: inherit;
  font-weight: 600;
}
#flow-draft-body .flow-duty-chip { cursor: default; gap: 1px; }
#flow-draft-body .flow-duty-chip form {
  display: contents;
}
#flow-draft-body .flow-duty-chip:hover {
  border-color: #E2E8F0;
  background: #fff;
}
#flow-draft-body .flow-duty-chip.is-warn {
  border-color: #E2E8F0;
  background: #FFFBEB;
  box-shadow: inset 3px 0 0 #D97706;
}
#flow-draft-body .flow-duty-chip.is-warn:hover {
  border-color: #E2E8F0;
  background: #FEF3C7;
  box-shadow: inset 3px 0 0 #D97706;
}
#flow-draft-body .flow-duty-chip input.flow-duty-rate {
  display: block;
  width: 100%;
  min-width: 0;
  height: auto;
  min-height: 0;
  margin: 0;
  border: 0;
  background: transparent;
  padding: 0;
  appearance: none;
  -webkit-appearance: none;
  line-height: 20px;
  min-height: 20px;
  height: 20px;
  font-family: "JetBrains Mono", "SF Mono", monospace;
  font-weight: 700;
  font-size: 13px;
  color: #2563EB;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
}
#flow-draft-body .flow-duty-chip input.flow-duty-rate:focus-visible {
  outline: 2px solid #2563EB;
  outline-offset: 2px;
  border-radius: 2px;
}
#flow-draft-body .flow-duty-chip.is-warn input.flow-duty-rate {
  color: #92400E;
  font-family: inherit;
  font-weight: 600;
}
#flow-draft-body .flow-duty-chip.is-warn input.flow-duty-rate::placeholder {
  color: #92400E;
  opacity: 1;
}
#flow-draft-body .flow-measure-chip {
  cursor: default;
  align-items: flex-end;
  text-align: right;
}
#flow-draft-body .flow-measure-chip:hover {
  border-color: #93C5FD;
  background: #EFF6FF;
}
#flow-draft-body .flow-measure-chip input.flow-measure-value {
  display: block;
  width: 100%;
  min-width: 0;
  height: auto;
  min-height: 0;
  margin: 0;
  border: 0;
  background: transparent;
  padding: 0;
  appearance: none;
  -webkit-appearance: none;
  font-family: "JetBrains Mono", "SF Mono", monospace;
  font-weight: 700;
  font-size: 13px;
  color: #2563EB;
  text-align: right;
  font-variant-numeric: tabular-nums;
  line-height: 20px;
  min-height: 20px;
  height: 20px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
}
#flow-draft-body .flow-measure-chip input.flow-measure-value:focus-visible {
  outline: 2px solid #2563EB;
  outline-offset: 2px;
  border-radius: 2px;
}
#flow-draft-body .flow-duty-retry {
  appearance: none;
  -webkit-appearance: none;
  display: block;
  width: auto;
  max-width: 100%;
  height: auto;
  min-height: 0;
  margin: 0;
  border: 0;
  background: transparent;
  padding: 0;
  color: #2563EB;
  font: inherit;
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
  cursor: pointer;
}
#flow-draft-body .flow-duty-retry:hover { text-decoration: underline; text-underline-offset: 2px; }
#flow-draft-body .flow-duty-retry:focus-visible {
  outline: 2px solid #2563EB;
  outline-offset: 2px;
  border-radius: 2px;
}
#flow-scrim {
  display: none;
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.28);
  z-index: 1040;
}
#flow-root:has(.flow-sheet.is-open) #flow-scrim,
#flow-root:has(.flow-header-sheet.is-open) #flow-scrim { display: block; }
#flow-root .flow-sheet.is-open,
#flow-root .flow-header-sheet.is-open {
  position: fixed;
  left: 50%;
  top: 50%;
  right: auto;
  bottom: auto;
  width: min(480px, calc(100vw - 48px));
  max-height: min(720px, calc(100vh - 32px));
  transform: translate(-50%, -50%);
  border: 1px solid #E2E8F0;
  border-radius: 8px;
  border-left: 1px solid #E2E8F0;
  box-shadow: 0 10px 15px -3px rgba(0, 0, 0, 0.1);
  z-index: 1050;
}
#flow-root .flow-header-sheet {
  display: none;
  flex-direction: column;
  background: #FFFFFF;
}
#flow-root .flow-header-sheet.is-open { display: flex; }
#flow-draft-body .flow-header-sheet input.flow-text,
#flow-draft-body .flow-header-sheet select.flow-text {
  border: 1px solid #E2E8F0;
  background: #fff;
  white-space: normal;
  overflow: visible;
  text-overflow: clip;
  padding: 8px 10px;
}
#flow-draft-body .flow-header-sheet input.flow-text.is-blocking {
  border-color: #FECACA;
  background: #fff;
}
#flow-draft-body .flow-sheet-pair {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
#flow-draft-body .flow-sheet-field { margin-bottom: 12px; }
#flow-draft-body .flow-sheet-field .flow-label { margin-bottom: 4px; }
#flow-draft-body .flow-why { margin: 0 0 12px; padding-left: 18px; }
#flow-draft-body .flow-why li,
#flow-root .flow-why li { margin-bottom: 6px; }
#flow-root .flow-facts { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 16px; }
#flow-root .flow-fact { background: #F8FAFC; border-radius: 6px; padding: 10px 12px; }
#flow-root .flow-fact b { display: block; color: #0F172A; font-size: 14px; margin-top: 2px; }
#flow-root .flow-hidden { display: none !important; }
#flow-root .flow-pop-origin {
  position: fixed;
  width: 10px;
  height: 10px;
  margin: -5px 0 0 -5px;
  border-radius: 999px;
  background: #2563EB;
  z-index: 1051;
  pointer-events: none;
  display: none;
}
@media (min-width: 1440px) {
  #flow-draft-body table.flow-data col.flow-col-desc { width: 26%; }
  #flow-draft-body table.flow-data col.flow-col-chip { width: 12%; }
}
@media (min-width: 1800px) {
  #flow-draft-body table.flow-data col.flow-col-row { width: 2.5%; }
  #flow-draft-body table.flow-data col.flow-col-desc { width: 24%; }
  #flow-draft-body table.flow-data col.flow-col-qty { width: 6.5%; }
  #flow-draft-body table.flow-data col.flow-col-chip { width: 12.5%; }
}
@media (max-width: 1280px) {
  #flow-draft-body table.flow-data col.flow-col-row { width: 48px; }
  #flow-draft-body table.flow-data col.flow-col-desc { width: auto; }
  #flow-draft-body table.flow-data col.flow-col-qty { width: 88px; }
  #flow-draft-body table.flow-data col.flow-col-kg { width: 128px; }
  #flow-draft-body table.flow-data col.flow-col-chip { width: 152px; }
}
@media (max-width: 1100px) {
  #flow-draft-body .flow-strip { grid-template-columns: 1fr 1fr; }
  #flow-draft-body button.flow-strip-col:nth-child(2),
  #flow-draft-body button.flow-strip-col:nth-child(4) { border-right: 0; }
  #flow-draft-body button.flow-strip-col:nth-child(3),
  #flow-draft-body button.flow-strip-col:nth-child(4) { border-top: 1px solid #E2E8F0; }
}
@media (prefers-reduced-motion: reduce) {
  #flow-root .flow-sheet.is-open,
  #flow-root .flow-header-sheet.is-open { transition: none !important; }
}
"""


def flow_styles() -> object:
    """Return the scoped style block for flow pages."""

    return (Style(FLOW_CSS), Script("""
    (() => {
      if (window.flowEscapeBound) return;
      window.flowEscapeBound = true;
      document.addEventListener('keydown', event => {
        if (event.key !== 'Escape') return;
        const modal = document.querySelector('#flow-modal .flow-modal-back');
        if (modal) { modal.remove(); event.preventDefault(); return; }
        const close = document.querySelector('#flow-sheet.is-open [hx-get="/batch/flow/sheet/close"]');
        if (close) { close.click(); event.preventDefault(); return; }
        const header = document.querySelector('.flow-header-sheet.is-open .flow-header-close');
        if (header) { header.click(); event.preventDefault(); }
      });
    })();
    """))


def flow_badge(label: str, tone: str = "muted") -> object:
    """Render a pill badge with a semantic tone (ok/warn/err/info/muted)."""

    return Span(label, cls=f"flow-badge flow-badge-{tone}")


def flow_banner(text: object, tone: str = "info") -> object:
    """Render a full-width banner with a semantic tone."""

    if not isinstance(text, str):
        return Div(text, cls=f"flow-banner flow-banner-{tone}")
    icons = {
        "ok": "bi bi-check-circle-fill",
        "warn": "bi bi-exclamation-triangle-fill",
        "err": "bi bi-exclamation-circle-fill",
        "info": "bi bi-info-circle-fill",
    }
    return Div(
        Span(
            cls=f"flow-banner-icon {icons.get(tone, 'bi bi-info-circle-fill')}",
            aria_hidden="true",
        ),
        Span(text, cls="flow-banner-text"),
        cls=f"flow-banner flow-banner-{tone}",
        role="status",
    )


def flow_processing_banner(title: str, subtitle: str) -> object:
    """Render the calm active state used while a draft is recalculated."""

    return Div(
        Span(cls="flow-banner-icon flow-spinner", aria_hidden="true"),
        Div(
            Div(title, cls="flow-processing-title"),
            Div(subtitle, cls="flow-processing-subtitle"),
            cls="flow-banner-text",
        ),
        cls="flow-processing-banner",
        role="status",
        aria_live="polite",
    )


def flow_stepper(active: str, *, skip_diffs: bool = False) -> object:
    """Render the 4-step progress header.

    Args:
        active: Active step key from ``FLOW_STEP_ORDER``.
        skip_diffs: Mark the diffs step as skipped (no differences found).

    Returns:
        FastHTML nav element with numbered steps.
    """

    labels = {
        "upload": t("flow.step_upload"),
        "scan": t("flow.step_scan"),
        "diffs": t("flow.step_diffs"),
        "draft": t("flow.step_draft"),
    }
    active_index = FLOW_STEP_ORDER.index(active) if active in FLOW_STEP_ORDER else 0
    children: list[object] = []
    for index, key in enumerate(FLOW_STEP_ORDER):
        cls = "flow-step"
        suffix = ""
        if index < active_index:
            cls += " is-done"
        if index == active_index:
            cls += " is-active"
        if key == "diffs" and skip_diffs and active == "draft":
            cls = "flow-step is-skip"
            suffix = f" · {t('flow.step_diffs_none')}"
        children.append(
            Div(
                Span(str(index + 1), cls="flow-step-num"),
                f"{labels[key]}{suffix}",
                cls=cls,
            )
        )
        if index < len(FLOW_STEP_ORDER) - 1:
            children.append(Div(cls="flow-step-line"))
    return Div(*children, cls="flow-stepper")


def flow_meta_bar(*, packet_label: str = "") -> object:
    """Render the procedure context line above the stepper.

    Args:
        packet_label: Optional procedure text. Job ids are not shown.

    Returns:
        FastHTML bar shown above the stepper on every flow screen.
    """

    meta = packet_label.strip() or t("flow.nav_packet_pending")
    return Div(
        Span(meta, cls="flow-nav-meta"),
        cls="flow-meta-bar",
    )


def flow_packet_label(*, job_id: str = "", procedure: str = "") -> str:
    """Return the nav meta line for a flow job.

    Args:
        job_id: Unused. Kept so callers can keep passing the job id.
        procedure: Localized procedure label.

    Returns:
        Procedure text only. Internal job ids are not shown to reviewers.
    """

    del job_id
    return procedure.strip() or t("flow.nav_procedure")


def flow_footer(*children: object) -> object:
    """Render the sticky footer action bar."""

    return Div(*children, cls="flow-footer-bar")


def flow_step_request_attrs() -> dict[str, str]:
    """HTMX attrs that show the busy overlay and disable the triggering control."""

    return {
        "hx_indicator": f"#{FLOW_BUSY_ID}",
        "hx_disabled_elt": "this",
    }


def flow_scan_panel_sync_attrs() -> dict[str, str]:
    """Abort in-flight Scan panel requests so a stale poll cannot overwrite Confirm."""

    return {"hx_sync": "#flow-scan-panel:abort"}


def flow_root_guard_attrs() -> dict[str, str]:
    """Stop HTMX attributes on a parent from leaking onto buttons and radios."""

    return {"hx_disinherit": "*"}


def flow_click_only_attrs() -> dict[str, str]:
    """Buttons fire only on click, never on an inherited polling trigger."""

    return {"hx_trigger": "click"}


def flow_scan_panel_swap_attrs() -> dict[str, str]:
    """Replace the Scan panel with the full fragment; do not hx-select.

    HTMX 2 ``hx-select`` on an unwrapped ``#flow-scan-panel`` root can match
    nothing and delete the panel. ``HX-Reselect: unset`` on the response
    disables any leftover select.
    """

    return {
        "hx_target": "#flow-scan-panel",
        "hx_swap": "outerHTML",
        "hx_push_url": "false",
    }


def flow_diffs_body_swap_attrs() -> dict[str, str]:
    """Save a Diffs choice without replacing the questions.

    Response headers must not send ``HX-Reswap``/``HX-Retarget``; those
    override this and can blank ``#flow-diffs-body``. The footer refreshes
    out-of-band.
    """

    return {
        "hx_swap": "none",
        "hx_push_url": "false",
    }


def flow_busy_overlay(*, title: str | None = None) -> object:
    """Full-viewport wait layer shown while a step-changing HTMX request runs.

    Hidden until HTMX adds ``htmx-request``. Sits above the footer and below
    the PDF/export modal (z-index 1040 vs 1060).
    """

    return Div(
        Div(
            Span(cls="flow-spinner flow-spinner-lg", aria_hidden="true"),
            Div(title or t("flow.busy_title"), cls="flow-busy-title"),
            cls="flow-busy-inner",
        ),
        id=FLOW_BUSY_ID,
        cls="flow-busy htmx-indicator",
        role="status",
        aria_live="polite",
    )


def flow_progress_bar(*, done: int, total: int) -> object:
    """Thin determinate bar for scan/OCR progress."""

    pct = 0 if total <= 0 else min(100, int(round(100 * done / total)))
    return Div(
        Div(cls="flow-progress-fill", style=f"width:{pct}%"),
        cls="flow-progress",
        role="progressbar",
        aria_valuemin="0",
        aria_valuemax="100",
        aria_valuenow=str(pct),
    )


def taric_code_html(code: str | None, *, size: str = "") -> object:
    """Render a TARIC code in grouped 4-2-2-2 monospace segments."""

    digits = "".join(ch for ch in str(code or "") if ch.isdigit())
    if not digits:
        return Span("—", cls="flow-muted")
    parts = tuple(part for part in (digits[0:4], digits[4:6], digits[6:8], digits[8:]) if part)
    cls = f"flow-taric-code {size}".strip()
    return Span(*(Span(part) for part in parts), cls=cls)


def source_card(meta: str, quote: str, note: str = "") -> object:
    """Render an evidence source card with document meta and quote."""

    return Div(
        Div(meta, cls="flow-source-meta"),
        Div(f"„{quote}“" if quote else "—", cls="flow-source-quote"),
        Div(note, cls="flow-source-note") if note else None,
        cls="flow-source-card",
    )
