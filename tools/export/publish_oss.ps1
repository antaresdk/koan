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

# Copied code must travel with its origin notices and complete licence texts.
$thirdPartySelected = @($selected | Where-Object { $_.Rel -like 'src/mind/third_party/*' }).Count -gt 0
if ($thirdPartySelected -and -not ($selected | Where-Object { $_.Rel -eq 'src/mind/third_party/NOTICES.md' })) {
    throw 'Third-party code selected without src/mind/third_party/NOTICES.md. Refusing projection.'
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
# --- Two tiers, not one (T-0725) -----------------------------------------
#
# A class belongs in the GATE only if its pattern yields single-digit matches on
# the live tree. This is not taste: the gate is fail-closed, so a pattern that
# hits every other file does not "get noisy" -- it stops publication for good,
# and the first role it blocks removes it. That already happened: the bare word
# `user` matched 186 files of 449 and the projection went unpublished for three
# months.
#
# So classes whose FORM is right but noisy -- a bare login, a messenger handle,
# a personal host -- live in the REVIEW tier: it prints its findings and does
# NOT abort the export. In the gate those same classes are represented by their
# values instead. One tier could only ever hold one of the two, which is why the
# noisy classes were simply absent -- and why the gate reported "no match" over a
# tree that held two live leaks.
#
# The two tiers must be impossible to confuse in the output. A role that reads a
# review finding as a blocking one removes the pattern, and the tier collapses
# back into one.
function Get-Array($v) { if ($null -eq $v) { return @() } return @($v) }

$genericCount  = (Get-Array $scanCfg.patterns).Count
$personalCount = 0
$reviewPatterns = @(Get-Array $scanCfg.review_patterns)
$genericReviewCount = $reviewPatterns.Count
if ($scanCfg.local_patterns_file) {
    $localPath = Join-Path (Split-Path -Parent $manifestPath) $scanCfg.local_patterns_file
    if (Test-Path $localPath) {
        $localCfg = Get-Content $localPath -Raw | ConvertFrom-Json
        $patterns += @(Get-Array $localCfg.patterns)
        $personalCount = (Get-Array $localCfg.patterns).Count
        $reviewPatterns += @(Get-Array $localCfg.review_patterns)
        Write-Host ("Secret scan: {0} generic + {1} personal gate pattern(s); {2} review pattern(s)." -f `
            $genericCount, $personalCount, $reviewPatterns.Count) -ForegroundColor Green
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

# --- What counts as text (T-0736) ----------------------------------------
#
# `skipped: not text-like` used to lump two different things together, and the
# label was wrong for both of them. An EMPTY tracked file (`api/__init__.py`)
# reads back as $null and was reported as binary; a file with NO EXTENSION
# (`ollama/Modelfile`) was never scanned at all -- the extension test cannot
# match a name that has no extension, so the file was invisible to the gate for
# its whole life. Both are counted separately below, and extensionless files are
# decided by their bytes rather than by their name.
$textExt = '\.(py|md|json|yml|yaml|txt|cfg|ini|toml|js|css|html|ps1|psm1|sh|bash|sql|kt|ts|tsx|astro|xml|csv|conf|properties|gradle|env|jinja|j2|tmpl|rst)$'

function Test-TextLike([string]$rel, [string]$full) {
    if ($rel -match $textExt) { return $true }
    $leaf = Split-Path $rel -Leaf
    if ($leaf.Contains('.')) { return $false }
    try { $bytes = [System.IO.File]::ReadAllBytes($full) } catch { return $false }
    $n = [Math]::Min($bytes.Length, 8000)
    for ($i = 0; $i -lt $n; $i++) { if ($bytes[$i] -eq 0) { return $false } }
    return $true
}

# A pattern that cannot finish is not a slow pattern, it is a broken gate.
# Measured the hard way while wiring the review tier: one badly written form
# (`^[^\r\n]*?\S[^\r\n]*?@...`) backtracked and the export simply never
# returned. A hang is worse than a block -- a block says why. So every match runs
# under a deadline: in the GATE a timeout aborts (fail closed, §0 п.3 -- a check
# that could not compute is a refusal, not a skip), in REVIEW the pattern is
# switched off for the rest of the run and reported by name.
$reMatchTimeout = [TimeSpan]::FromSeconds(5)
$reOpts = [System.Text.RegularExpressions.RegexOptions]::None

$violations = New-Object System.Collections.Generic.List[string]
$reviews    = New-Object System.Collections.Generic.List[string]
$reviewFiles = New-Object System.Collections.Generic.HashSet[string]
$reviewDead  = New-Object System.Collections.Generic.HashSet[int]
$scannedCount = 0
$emptyCount   = 0
$binaryCount  = 0
foreach ($item in $selected) {
    if (-not (Test-TextLike $item.Rel $item.Full)) { $binaryCount++; continue }
    $content = Get-Content -LiteralPath $item.Full -Raw -ErrorAction SilentlyContinue
    if ($null -eq $content -or $content.Length -eq 0) { $emptyCount++; continue }
    $scannedCount++

    # -- tier 1: gate. Fail-closed, aborts the export. --
    for ($pi = 0; $pi -lt $patterns.Count; $pi++) {
        $pat = $patterns[$pi]
        try {
            $isHit = [System.Text.RegularExpressions.Regex]::IsMatch(
                $content, $pat, $reOpts, $reMatchTimeout)
        } catch [System.Text.RegularExpressions.RegexMatchTimeoutException] {
            throw ("Secret scan: GATE pattern #{0} did not finish within {1}s on {2}.`n" -f `
                   ($pi + 1), $reMatchTimeout.TotalSeconds, $item.Rel) +
                  "A gate that cannot compute is a refusal, not a skip. Fix the pattern " +
                  "(it is backtracking) rather than the file."
        }
        if ($isHit) {
            # Общие эвристики печатаются дословно: они и так лежат в этом публичном
            # манифесте. Личные — по номеру: вывод экспортёра оседает в логах, в
            # транскриптах и чужих терминалах, а список личных идентификаторов публикацией
            # быть не должен нигде, включая консоль. Номер разрешается по приватному
            # файлу-компаньону.
            $label = "/$pat/"
            if ($pi -ge $genericCount) {
                $label = "personal pattern #{0} (resolve via secret_scan.private.json)" -f ($pi - $genericCount + 1)
            }
            $violations.Add(("{0}  ::  {1}" -f $item.Rel, $label))
        }
    }

    # -- tier 2: review. Prints, never aborts. Separator and label differ from
    #    the gate on purpose: `::` blocks, `~~` does not. --
    for ($ri = 0; $ri -lt $reviewPatterns.Count; $ri++) {
        if ($reviewDead.Contains($ri)) { continue }
        $rpat = $reviewPatterns[$ri]
        try {
            $m = [System.Text.RegularExpressions.Regex]::Matches(
                $content, $rpat, $reOpts, $reMatchTimeout)
            $mCount = $m.Count
        } catch [System.Text.RegularExpressions.RegexMatchTimeoutException] {
            [void]$reviewDead.Add($ri)
            Write-Host ("  review  PATTERN #{0} DISABLED: did not finish within {1}s on {2}." -f `
                ($ri + 1), $reMatchTimeout.TotalSeconds, $item.Rel) -ForegroundColor Yellow
            Write-Host "          It is backtracking. Review is off for that class this run." `
                -ForegroundColor Yellow
            continue
        }
        if ($mCount -gt 0) {
            $rlabel = "/$rpat/"
            if ($ri -ge $genericReviewCount) {
                $rlabel = "review pattern #{0} (resolve via secret_scan.private.json)" -f ($ri - $genericReviewCount + 1)
            }
            $reviews.Add(("{0}  ~~  {1}  x{2}" -f $item.Rel, $rlabel, $mCount))
            [void]$reviewFiles.Add($item.Rel)
        }
    }
}

$skippedCount = $emptyCount + $binaryCount

# --- Review tier output ---------------------------------------------------
#
# Printed BEFORE the gate block so that an aborting run ends on its abort. Every
# line here says, in its own words, that it blocks nothing: a role that mistakes
# a review finding for a blocking one deletes the pattern, and two tiers collapse
# back into one -- the exact failure this mechanism exists to prevent.
if ($reviews.Count -gt 0) {
    Write-Host ""
    Write-Host "SECRET SCAN / REVIEW TIER -- PRINTS ONLY, DOES NOT BLOCK THE EXPORT:" -ForegroundColor Cyan
    Write-Host ("  {0} match(es) in {1} file(s) from {2} review pattern(s)." -f `
        $reviews.Count, $reviewFiles.Count, $reviewPatterns.Count) -ForegroundColor Cyan
    $reviews | ForEach-Object { Write-Host "  review  $_" -ForegroundColor DarkCyan }
    Write-Host "  These patterns are right in FORM but noisy in this tree, so they report to" -ForegroundColor Cyan
    Write-Host "  your eyes instead of to the gate. Nothing above aborts anything, nothing" -ForegroundColor Cyan
    Write-Host "  above has to be 'fixed' before publishing, and a review pattern that printed" -ForegroundColor Cyan
    Write-Host "  is a review pattern doing its job -- do NOT delete it for printing." -ForegroundColor Cyan
    Write-Host "  Read them: a real identifier can sit among the false positives, and for these" -ForegroundColor Cyan
    Write-Host "  classes the gate holds only known VALUES, so a new one passes it unseen." -ForegroundColor Cyan
    Write-Host ""
}

if ($violations.Count -gt 0) {
    Write-Host "SECRET SCAN / GATE TIER -- BLOCKING. Potential secrets/PII detected:" -ForegroundColor Red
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
    Write-Host ("Secret scan: no match in the GATE tier. {0} of {1} selected file(s) scanned ({2} skipped: {3} empty, {4} not text-like)." -f `
        $scannedCount, $selected.Count, $skippedCount, $emptyCount, $binaryCount) -ForegroundColor Green
    Write-Host ("             Checked against a CLOSED list of {0} generic + {1} personal GATE pattern(s)" -f `
        $genericCount, $personalCount) -ForegroundColor Green
    Write-Host ("             plus {0} review pattern(s), which never block ({1} review line(s) printed above)." -f `
        $reviewPatterns.Count, $reviews.Count) -ForegroundColor Green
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

# Root NOTICE is a generated projection artifact too. Keep the section stable
# across reruns, preserve the existing trademark/runtime notices, and never
# change it during a preview. This runs only after the secret scan succeeds.
if ($thirdPartySelected -and -not $DryRun) {
    $noticePath = Join-Path $repoRoot 'NOTICE'
    $noticeText = if (Test-Path $noticePath) { [System.IO.File]::ReadAllText($noticePath) } else { '' }
    if ($noticeText -notmatch '(?m)^Third-party code\r?$') {
        $section = @'

-------------------------------------------------------------------------------
Third-party code
-------------------------------------------------------------------------------

This product includes code copied and adapted from third-party projects.
See source/src/mind/third_party/NOTICES.md for origins, copyright notices,
modifications, and complete MIT, BSD and Apache license texts.
'@
        [System.IO.File]::WriteAllText($noticePath, $noticeText.TrimEnd() + "`n" + $section + "`n", (New-Object System.Text.UTF8Encoding($false)))
    }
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
