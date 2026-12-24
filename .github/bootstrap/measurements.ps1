# Keep every sample in the run artifact. Only create a reference when one
# does not already exist, and only the first successful CI run caches it.
param([string]$Directory = 'artifacts/perf')
$ErrorActionPreference = 'Stop'
$results = Get-Content -Raw -LiteralPath "$Directory/results.json" | ConvertFrom-Json
$baseline = Join-Path $Directory 'perf_baseline.json'
$reference = [ordered]@{}
$rows = foreach ($row in $results.benchmarks | Sort-Object name, mode) {
    if (!$reference.Contains($row.name)) { $reference[$row.name] = @{} }
    $reference[$row.name][$row.mode] = $row.median_seconds
    $ratio = 'new'
    if ($row.regression_check_enabled) { $ratio = '{0:N3}x' -f $row.regression_ratio }
    $samples = ($row.runs_seconds | ForEach-Object { '{0:F3}' -f ($_ * 1000) }) -join ', '
    '| {0} | {1} | {2:F3} | {3} | {4} |' -f $row.name, $row.mode, ($row.median_seconds * 1000), $ratio, $samples
}
if (Test-Path -LiteralPath $baseline) {
    $anchor = Get-Content -Raw -LiteralPath $baseline | ConvertFrom-Json
    $commit = $anchor.meta.git_sha
} else {
    $commit = $results.meta.git_sha
    $anchor = [ordered]@{meta = $results.meta; benchmarks = $reference}
    $anchor | ConvertTo-Json -Depth 6 | Set-Content -Encoding utf8NoBOM -LiteralPath $baseline
}
$summary = @(
    '## Performance'
    "CPU $($results.meta.host_cpu), reference $commit"
    "Median limit $($results.meta.max_regression_ratio)x, noise floor 1 ms."
    'Program samples exclude launch. Compiler samples include launch and linking.'
    ''
    '| Benchmark | Mode | Median (ms) | Ratio | Samples (ms) |'
    '|---|---|---:|---:|---|'
) + $rows
if ($env:GITHUB_STEP_SUMMARY) { $summary | Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY }
else { $summary }
