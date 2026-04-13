# setup_worktree.ps1
# Run this once after "git worktree add" to wire up all data symlinks.
# Usage: .\setup_worktree.ps1 [-WorktreePath "C:\path\to\worktree"]
#
# If -WorktreePath is omitted, defaults to the directory containing this script.

param(
    [string]$WorktreePath = $PSScriptRoot
)

$ErrorActionPreference = "Stop"

$taric    = "C:\Users\vikto\Desktop\Taric"
$mainRepo = "$taric\customs_automation"
$harmRepo = "$taric\Other\harmonized-customs"

function Make-Link {
    param([string]$LinkPath, [string]$Target, [string]$Kind = "SymbolicLink")
    if (Test-Path $LinkPath) {
        $item = Get-Item $LinkPath -Force
        if ($item.LinkType) {
            Write-Host "  [ok]  $LinkPath  (already linked)"
            return
        } else {
            Write-Warning "  [!]   $LinkPath exists but is NOT a symlink - skipping"
            return
        }
    }
    if (-not (Test-Path $Target)) {
        Write-Warning "  [!]   Target not found, skipping: $Target"
        return
    }
    $parent = Split-Path $LinkPath
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent | Out-Null }
    New-Item -ItemType $Kind -Path $LinkPath -Target $Target | Out-Null
    Write-Host "  [+]   $LinkPath -> $Target"
}

Write-Host ""
Write-Host "Setting up worktree: $WorktreePath"
Write-Host "-----------------------------------------------------"

Write-Host "`n[data/ databases]"
Make-Link "$WorktreePath\data\bti.duckdb"     "$mainRepo\data\bti.duckdb"
Make-Link "$WorktreePath\data\batch_files.db" "$mainRepo\data\batch_files.db"

Write-Host "`n[classification notes]"
Make-Link "$WorktreePath\src\customs_assistant\data\hs_notes" "$harmRepo\HS_expl_notes\parser"
Make-Link "$WorktreePath\src\customs_assistant\data\cn_notes" "$harmRepo\Classifier_v2_OPUS_4_5\CN_expl_notes"

Write-Host "`n[.env]"
Make-Link "$WorktreePath\.env" "$mainRepo\.env"

Write-Host "`n[verification]"
$checks = @(
    "$WorktreePath\data\bti.duckdb",
    "$WorktreePath\data\batch_files.db",
    "$WorktreePath\src\customs_assistant\data\hs_notes\customs_hierarchy.json",
    "$WorktreePath\src\customs_assistant\data\cn_notes\cn_notes_parsed.json",
    "$WorktreePath\.env"
)
$allOk = $true
foreach ($f in $checks) {
    if (Test-Path $f) {
        Write-Host "  [ok]  $f"
    } else {
        Write-Warning "  [MISSING] $f"
        $allOk = $false
    }
}

Write-Host ""
if ($allOk) {
    Write-Host "All links verified. Worktree is ready." -ForegroundColor Green
} else {
    Write-Warning "Some links are missing - check warnings above."
}
