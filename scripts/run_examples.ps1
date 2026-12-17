$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = Join-Path $root 'src'
$py = Join-Path $root '.venv\Scripts\python.exe'
$outDir = Join-Path $root 'examples\output'
New-Item -ItemType Directory -Path $outDir -Force | Out-Null

if (-not (Test-Path $py)) {
    throw "Missing virtual environment: $py. Create it and install requirements.txt first."
}

$cases = @(
    @{ Model = 'structural_plate.step'; Config = 'structural_plate.yaml'; Output = 'structural_plate_optimized.step' },
    @{ Model = 'chamfered_box.step'; Config = $null; Mode = 'structural'; Output = 'chamfered_box_optimized.step' },
    @{ Model = 'cavity_cover_assembly.step'; Config = 'cavity_cover_structural.yaml'; Output = 'cavity_cover_optimized.step' },
    @{ Model = 'structural_plate.step'; Config = 'thermal_steady_plate.yaml'; Output = 'thermal_steady_plate_optimized.step' },
    @{ Model = 'structural_plate.step'; Config = 'thermal_transient_plate.yaml'; Output = 'thermal_transient_plate_optimized.step' },
    @{ Model = 'thermal_finned_plate.step'; Config = 'icepak_finned_plate.yaml'; Output = 'icepak_finned_plate_optimized.step' }
)

foreach ($case in $cases) {
    $model = Join-Path $root ("examples\models\" + $case.Model)
    $output = Join-Path $outDir $case.Output
    $argsList = @('-X', 'utf8', '-m', 'sim_geom_opt', 'optimize', $model, '--output', $output)
    if ($case.Config) {
        $argsList += @('--config', (Join-Path $root ("examples\configs\" + $case.Config)))
    }
    if ($case.Mode) {
        $argsList += @('--mode', $case.Mode)
    }
    Write-Host ("=== " + $case.Output + " ===")
    & $py @argsList
    if ($LASTEXITCODE -ne 0) { throw "Optimization failed: $($case.Output)" }
}

