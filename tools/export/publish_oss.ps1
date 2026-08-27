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

# --- Private exclude companion (fail closed) ------------------------------
#
# Список исключений сам является публикацией. Этот манифест лежит в ПУБЛИЧНОМ
# репозитории (origin = github.com/antaresdk/koan) и уезжает наружу вместе с
# проекцией; строка `exclude_globs`, называющая приватную площадку, публикует
# ровно то, что призвана скрыть. Скраб-гейт её не ловит: он сканирует отобранные
# файлы приватного дерева, а не собственные tools/ этого репозитория.
#
# Поэтому такие записи живут в файле-компаньоне ВНУТРИ приватного репозитория
# зонтика и подмешиваются к `exclude_globs` на запуске. Держит их граница
# репозитория, а не `.gitignore`: файл осознанно версионируется зонтиком —
# зонтик приватный, а незаверсионированный файл существует в одном экземпляре и
# теряется вместе с диском, после чего экспорт не запускается вовсе.
#
# Обход «исключить каталог целиком, а публичные файлы вернуть в include» не
# работает по построению: отбор ниже проверяет exclude раньше include, и exclude
# выигрывает всегда. Приватное исключение обязано называть конкретные пути.
#
# Наружу печатаются только счётчики. Сами globs в вывод не идут по той же
# причине, по которой они не лежат в манифесте.
$excludeGlobs = @($manifest.exclude_globs)
$publicExcludeCount = $excludeGlobs.Count

if ($manifest.local_excludes_file) {
    $localExclPath = Join-Path (Split-Path -Parent $manifestPath) $manifest.local_excludes_file
    if (Test-Path $localExclPath) {
        $localExclCfg   = Get-Content $localExclPath -Raw | ConvertFrom-Json
        $localExclGlobs = @($localExclCfg.exclude_globs)
        if ($localExclGlobs.Count -eq 0 -and $manifest.require_local_excludes) {
            # Пустой компаньон — та же тихая деградация, что и отсутствующий,
            # только на шаг позже. Отказ, а не предупреждение.
            throw ("Projection excludes: private companion is present but carries no " +
                   "exclude_globs: $localExclPath`n" +
                   "An empty companion is indistinguishable from a missing one: the " +
                   "projection would run with public exclusions only. Fill it as " +
                   "{`"exclude_globs`": [...]} with the paths that must never reach the " +
                   "public repo, or set require_local_excludes to false and accept a " +
                   "weaker gate.")
        }
        $excludeGlobs += $localExclGlobs
        Write-Host ("Excludes: {0} public + {1} private glob(s)." -f `
            $publicExcludeCount, $localExclGlobs.Count) -ForegroundColor Green
    } elseif ($manifest.require_local_excludes) {
        throw ("Projection excludes: private companion not found: $localExclPath`n" +
               "It lives in the private workspace repository on purpose: a list of what " +
               "must not be published is itself a publication of that list, and this " +
               "manifest is tracked by the PUBLIC repository.`n" +
               "Create it as {`"exclude_globs`": [...]} with the paths that must never " +
               "reach the public repo, or set require_local_excludes to false and accept " +
               "a weaker gate.")
    } else {
        Write-Host ("Excludes: private companion absent, {0} public glob(s) only." -f `
            $publicExcludeCount) -ForegroundColor Yellow
    }
} elseif ($manifest.require_local_excludes) {
    throw ("Projection excludes: require_local_excludes is set, but the manifest " +
           "declares no local_excludes_file. The gate cannot be satisfied; fix the " +
           "manifest rather than the flag.")
}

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
$excludeRegex = @($excludeGlobs | ForEach-Object { Convert-GlobToRegex $_ })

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
# публиковать, сам является публикацией этого списка.
#
# Файл НЕ в .gitignore — до 2026-08-27 здесь стояло именно это, и утверждение было
# неверным. Он лежит в другом репозитории: приватный зонтик версионирует его
# осознанно (`git ls-files` его перечисляет), а сюда, в публичное дерево, он не
# попадает потому, что его тут нет, а не потому, что его кто-то игнорирует.
# Разница практическая: игнор теряет файл вместе с диском, а этот существует в
# истории приватного зонтика, и без него экспорт не запускается вовсе.
$genericCount  = @($scanCfg.patterns).Count
$personalCount = 0
if ($scanCfg.local_patterns_file) {
    $localPath = Join-Path (Split-Path -Parent $manifestPath) $scanCfg.local_patterns_file
    if (Test-Path $localPath) {
        $localCfg = Get-Content $localPath -Raw | ConvertFrom-Json
        $patterns += @($localCfg.patterns)
        $personalCount = @($localCfg.patterns).Count
        Write-Host ("Secret scan: {0} generic + {1} personal patterns." -f `
            $genericCount, $personalCount) -ForegroundColor Green
    } elseif ($scanCfg.require_local) {
        # Гейт, который молча слабеет, хуже отсутствующего: отказ, а не предупреждение.
        throw ("Secret scan: personal pattern file not found: $localPath`n" +
               "It lives in the private workspace repository on purpose, not in this " +
               "public one. Create it as {`"patterns`": [...]} with the logins, mail " +
               "addresses and hosts that must never reach the public repo, or set " +
               "secret_scan.require_local to false and accept a weaker gate.")
    } else {
        Write-Host "Secret scan: personal pattern file absent, generic patterns only." `
            -ForegroundColor Yellow
    }
}

$violations = New-Object System.Collections.Generic.List[string]
$scannedCount = 0
foreach ($item in $selected) {
    # Only scan text-like files
    if ($item.Rel -match '\.(py|md|json|yml|yaml|txt|cfg|ini|toml|js|css|html)$') {
        $content = Get-Content -LiteralPath $item.Full -Raw -ErrorAction SilentlyContinue
        if ($null -eq $content) { continue }
        $scannedCount++
        for ($pi = 0; $pi -lt $patterns.Count; $pi++) {
            $pat = $patterns[$pi]
            if ([System.Text.RegularExpressions.Regex]::IsMatch($content, $pat)) {
                # Общие эвристики печатаются дословно: они и так лежат в этом публичном
                # манифесте. Личные — по номеру: вывод экспортёра оседает в логах, в
                # транскриптах и в чужих терминалах, а список личных идентификаторов
                # публикацией быть не должен нигде, включая консоль. Номер разрешается
                # по приватному файлу-компаньону.
                $label = "/$pat/"
                if ($pi -ge $genericCount) {
                    $label = "personal pattern #{0} (resolve via secret_scan.local.json)" -f ($pi - $genericCount + 1)
                }
                $violations.Add(("{0}  ::  {1}" -f $item.Rel, $label))
            }
        }
    }
}

$skippedCount = $selected.Count - $scannedCount

if ($violations.Count -gt 0) {
    Write-Host "SECRET SCAN: potential secrets/PII detected:" -ForegroundColor Red
    $violations | ForEach-Object { Write-Host "  $_" -ForegroundColor Red }
    if ($failOnMatch) {
        throw "Export aborted: secret scan found $($violations.Count) match(es). Resolve them and re-run."
    } else {
        Write-Host "WARNING: continuing despite matches (fail_on_match=false)." -ForegroundColor Yellow
    }
} else {
    # `Secret scan: clean` читалось как «личных данных нет», а означало «ни один из
    # образцов не совпал». Разница не академическая: гейт печатал `clean` над деревом
    # с живыми утечками, потому что их формы в списке не было. Вывод обязан называть
    # свой предмет — закрытый список образцов, а не персональные данные вообще.
    Write-Host ("Secret scan: no match. {0} of {1} selected file(s) scanned ({2} skipped: not text-like)." -f `
        $scannedCount, $selected.Count, $skippedCount) -ForegroundColor Green
    Write-Host ("             Checked against a CLOSED list of {0} generic + {1} personal pattern(s)." -f `
        $genericCount, $personalCount) -ForegroundColor Green
    Write-Host "             This proves those patterns are absent. It does NOT prove the projection" -ForegroundColor Yellow
    Write-Host "             is free of personal data: an identifier whose form is not in the list" -ForegroundColor Yellow
    Write-Host "             passes unseen. Review the diff." -ForegroundColor Yellow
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
