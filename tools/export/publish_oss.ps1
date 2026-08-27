#requires -version 5.1
<#
.SYNOPSIS
    One-way projection of the private koan source tree into the public koan
    repository, according to tools/export/projection.manifest.json.

.DESCRIPTION
    WHITELIST model: only files matching include_globs (and not exclude_globs)
    are copied. The script scans every candidate file for secrets/PII and
    REFUSES to write any output if a match is found.

    This script does NOT commit or push. Review the result, then commit manually.

.PARAMETER DryRun
    List what would be copied without writing anything.

.PARAMETER Force
    Overwrite existing projected files in the destination.

.EXAMPLE
    pwsh tools/export/publish_oss.ps1 -DryRun
    pwsh tools/export/publish_oss.ps1 -Force
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

$repoRoot     = Resolve-Path (Join-Path $PSScriptRoot '..\..')
$manifestPath = Join-Path $PSScriptRoot 'projection.manifest.json'

if (-not (Test-Path $manifestPath)) {
    throw "Manifest not found: $manifestPath"
}

$manifest = Get-Content $manifestPath -Raw | ConvertFrom-Json

$sourceRoot = Resolve-Path (Join-Path $repoRoot $manifest.source_root) -ErrorAction SilentlyContinue
if (-not $sourceRoot) {
    throw "Source root not found: $($manifest.source_root) (resolved from $repoRoot). Make sure the private koan repo sits next to koan-public."
}

$srcBase  = Join-Path $sourceRoot $manifest.source_subdir
$destBase = Join-Path $repoRoot   $manifest.dest_subdir

Write-Host "Source : $srcBase"  -ForegroundColor Cyan
Write-Host "Dest   : $destBase" -ForegroundColor Cyan
Write-Host ("Mode   : {0}" -f ($(if ($DryRun) { 'DRY RUN' } else { 'WRITE' }))) -ForegroundColor Yellow

# --- Glob helpers ---------------------------------------------------------
function Convert-GlobToRegex([string]$glob) {
    # Normalize separators to '/'
    $g = $glob -replace '\\', '/'
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('^')
    $i = 0
    while ($i -lt $g.Length) {
        $c = $g[$i]
        if ($c -eq '*') {
            if ($i + 1 -lt $g.Length -and $g[$i + 1] -eq '*') {
                # '**' matches across directories
                [void]$sb.Append('.*')
                $i += 2
                if ($i -lt $g.Length -and $g[$i] -eq '/') { $i++ }
                continue
            } else {
                [void]$sb.Append('[^/]*')
            }
        }
        elseif ($c -eq '?') { [void]$sb.Append('[^/]') }
        elseif ('.()+|^$#{}[]'.Contains($c)) { [void]$sb.Append('\' + $c) }
        else { [void]$sb.Append($c) }
        $i++
    }
    [void]$sb.Append('$')
    return $sb.ToString()
}

$includeRegex = @($manifest.include_globs | ForEach-Object { Convert-GlobToRegex $_ })
$excludeRegex = @($manifest.exclude_globs | ForEach-Object { Convert-GlobToRegex $_ })

function Test-AnyMatch([string]$rel, [string[]]$patterns) {
    foreach ($p in $patterns) {
        if ($rel -match $p) { return $true }
    }
    return $false
}

# --- Collect candidate files ---------------------------------------------
Write-Host "Scanning source tree..." -ForegroundColor Cyan
$allFiles = Get-ChildItem -Path $srcBase -Recurse -File

$selected = New-Object System.Collections.Generic.List[object]
foreach ($f in $allFiles) {
    $rel = ($f.FullName.Substring($srcBase.Length)).TrimStart('\', '/') -replace '\\', '/'
    if (Test-AnyMatch $rel $excludeRegex) { continue }
    if (Test-AnyMatch $rel $includeRegex) {
        $selected.Add([pscustomobject]@{ Rel = $rel; Full = $f.FullName })
    }
}

Write-Host ("Selected {0} files." -f $selected.Count) -ForegroundColor Green
if ($selected.Count -eq 0) {
    throw "Nothing selected. Check the manifest globs and source layout."
}

# --- Secret scan (fail closed) -------------------------------------------
$scanCfg  = $manifest.secret_scan
$patterns = @($scanCfg.patterns)
$failOnMatch = [bool]$scanCfg.fail_on_match

# Личные идентификаторы держатся вне публичного репозитория: список того, что нельзя
# публиковать, сам является публикацией этого списка. Файл в .gitignore.
if ($scanCfg.local_patterns_file) {
    $localPath = Join-Path (Split-Path -Parent $manifestPath) $scanCfg.local_patterns_file
    if (Test-Path $localPath) {
        $localCfg = Get-Content $localPath -Raw | ConvertFrom-Json
        $patterns += @($localCfg.patterns)
        Write-Host ("Secret scan: {0} generic + {1} personal patterns." -f `
            @($scanCfg.patterns).Count, @($localCfg.patterns).Count) -ForegroundColor Green
    } elseif ($scanCfg.require_local) {
        # Гейт, который молча слабеет, хуже отсутствующего: отказ, а не предупреждение.
        throw ("Secret scan: personal pattern file not found: $localPath`n" +
               "It is gitignored on purpose. Create it as {`"patterns`": [...]} with the " +
               "logins, mail addresses and hosts that must never reach the public repo, " +
               "or set secret_scan.require_local to false and accept a weaker gate.")
    } else {
        Write-Host "Secret scan: personal pattern file absent, generic patterns only." `
            -ForegroundColor Yellow
    }
}

$violations = New-Object System.Collections.Generic.List[string]
foreach ($item in $selected) {
    # Only scan text-like files
    if ($item.Rel -match '\.(py|md|json|yml|yaml|txt|cfg|ini|toml|js|css|html)$') {
        $content = Get-Content -LiteralPath $item.Full -Raw -ErrorAction SilentlyContinue
        if ($null -eq $content) { continue }
        foreach ($pat in $patterns) {
            if ([System.Text.RegularExpressions.Regex]::IsMatch($content, $pat)) {
                $violations.Add(("{0}  ::  /{1}/" -f $item.Rel, $pat))
            }
        }
    }
}

if ($violations.Count -gt 0) {
    Write-Host "SECRET SCAN: potential secrets/PII detected:" -ForegroundColor Red
    $violations | ForEach-Object { Write-Host "  $_" -ForegroundColor Red }
    if ($failOnMatch) {
        throw "Export aborted: secret scan found $($violations.Count) match(es). Resolve them and re-run."
    } else {
        Write-Host "WARNING: continuing despite matches (fail_on_match=false)." -ForegroundColor Yellow
    }
} else {
    Write-Host "Secret scan: clean." -ForegroundColor Green
}

# --- Copy ----------------------------------------------------------------
$written = 0
foreach ($item in $selected) {
    $destPath = Join-Path $destBase ($item.Rel -replace '/', '\')
    if ($DryRun) {
        Write-Host "  would copy  $($item.Rel)"
        continue
    }
    if ((Test-Path $destPath) -and (-not $Force)) {
        Write-Host "  skip (exists)  $($item.Rel)  [use -Force to overwrite]" -ForegroundColor DarkGray
        continue
    }
    $destDir = Split-Path $destPath -Parent
    if (-not (Test-Path $destDir)) { New-Item -ItemType Directory -Path $destDir -Force | Out-Null }
    Copy-Item -LiteralPath $item.Full -Destination $destPath -Force
    $written++
}

if ($DryRun) {
    Write-Host "DRY RUN complete. Nothing written." -ForegroundColor Yellow
} else {
    Write-Host ("Wrote {0} file(s)." -f $written) -ForegroundColor Green
}

# --- Inject projection stubs ---------------------------------------------
# Stub modules stand in for Excluded-tier dependencies that Core files import,
# so the public package imports cleanly. They live under tools/export/stubs/src
# and always overwrite (they fill/replace excluded module slots). Paths are
# kept relative to the stubs root so the 'src/...' prefix is preserved.
$stubRoot = Join-Path $PSScriptRoot 'stubs'
$stubSrc  = Join-Path $stubRoot 'src'
if (Test-Path $stubSrc) {
    $stubFiles = Get-ChildItem -Path $stubSrc -Recurse -File
    $stubCount = 0
    foreach ($sf in $stubFiles) {
        $rel = ($sf.FullName.Substring($stubRoot.Length)).TrimStart('\', '/')
        if ($DryRun) {
            Write-Host "  would stub  $($rel -replace '\\','/')" -ForegroundColor DarkCyan
            continue
        }
        $destPath = Join-Path $destBase $rel
        $destDir  = Split-Path $destPath -Parent
        if (-not (Test-Path $destDir)) { New-Item -ItemType Directory -Path $destDir -Force | Out-Null }
        Copy-Item -LiteralPath $sf.FullName -Destination $destPath -Force
        $stubCount++
    }
    if (-not $DryRun) {
        Write-Host ("Injected {0} stub file(s)." -f $stubCount) -ForegroundColor Green
    }
}

# --- Trim reminders -------------------------------------------------------
if ($manifest.trim) {
    Write-Host "" 
    Write-Host "MANUAL TRIM REQUIRED for these files (graph-ingest etc.):" -ForegroundColor Yellow
    foreach ($t in $manifest.trim) {
        Write-Host "  - $($t.file)  -- $($t.'$comment')" -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "Done. This script did NOT commit or push. Review the diff, then commit manually." -ForegroundColor Cyan
