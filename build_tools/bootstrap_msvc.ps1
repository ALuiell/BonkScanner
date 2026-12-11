[CmdletBinding()]
param(
    [string]$PythonExecutable
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Path $MyInvocation.MyCommand.Path -Parent
$repoRoot = Split-Path -Path $scriptDir -Parent
$toolsRoot = Join-Path $repoRoot ".tools"
$msvcRoot = Join-Path $toolsRoot "msvc"
$vsAcquireScript = Join-Path $toolsRoot "portable-msvc.py"
$setupBat = Join-Path $msvcRoot "setup_x64.bat"
# Pin the reviewed helper revision. A mutable /raw URL could silently change
# the executable setup code used by a clean checkout.
$portableMsvcRepo = "https://gist.githubusercontent.com/mmozeiko/7f3162ec2988e81e56d5c4e22cde9977/raw/69a4e56e9fe5dd79f96ba5028016aa85742528ef/portable-msvc.py"
$portableMsvcSha256 = "295A6D7E3E6A7132199EC51224216B07C54AF29DF9C8BA9BF01166CE12451C0A"

function Test-PortableMsvc {
    if (-not (Test-Path -LiteralPath $setupBat)) {
        return $false
    }

    $command = 'call "' + $setupBat + '" >nul 2>&1 && where.exe cl.exe 2>nul && where.exe link.exe 2>nul'
    $toolPaths = @(& $env:ComSpec /d /s /c $command 2>$null)
    if ($LASTEXITCODE -ne 0) {
        return $false
    }

    $resolvedPaths = $toolPaths | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
    $clPath = $resolvedPaths | Where-Object { (Split-Path $_ -Leaf) -ieq "cl.exe" } | Select-Object -First 1
    $linkPath = $resolvedPaths | Where-Object { (Split-Path $_ -Leaf) -ieq "link.exe" } | Select-Object -First 1
    foreach ($toolPath in @($clPath, $linkPath)) {
        if ([string]::IsNullOrWhiteSpace($toolPath)) {
            return $false
        }
        try {
            if (-not [IO.Path]::GetFullPath($toolPath).StartsWith(
                $msvcRoot.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar,
                [StringComparison]::OrdinalIgnoreCase
            )) {
                return $false
            }
        }
        catch {
            return $false
        }
    }
    return $true
}

New-Item -ItemType Directory -Force -Path $toolsRoot | Out-Null

if (Test-PortableMsvc) {
    Write-Host "[INFO] Portable MSVC toolchain is ready at $msvcRoot"
    return
}

if (Test-Path -LiteralPath $setupBat) {
    Write-Host "[SETUP] Existing portable MSVC toolchain is incomplete; repairing it..."
}

if (
    -not (Test-Path -LiteralPath $vsAcquireScript) -or
    (Get-FileHash -LiteralPath $vsAcquireScript -Algorithm SHA256).Hash -ne $portableMsvcSha256
) {
    Write-Host "[SETUP] Downloading reviewed portable MSVC bootstrap helper..."
    Invoke-WebRequest -Uri $portableMsvcRepo -OutFile $vsAcquireScript
}
if ((Get-FileHash -LiteralPath $vsAcquireScript -Algorithm SHA256).Hash -ne $portableMsvcSha256) {
    throw "Downloaded portable-msvc.py did not match the reviewed SHA-256 digest."
}

$venvPython = Join-Path $repoRoot ".venv\Scripts\python.exe"
if ([string]::IsNullOrWhiteSpace($PythonExecutable) -and (Test-Path -LiteralPath $venvPython)) {
    $PythonExecutable = $venvPython
}

if ([string]::IsNullOrWhiteSpace($PythonExecutable)) {
    $PythonExecutable = @(
        (Get-Command python.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
        (Get-Command py.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue)
    ) | Where-Object { $_ } | Select-Object -First 1
}

if ([string]::IsNullOrWhiteSpace($PythonExecutable) -or -not (Test-Path -LiteralPath $PythonExecutable)) {
    throw "Python was not found. Run 'dev.bat setup' or pass -PythonExecutable explicitly."
}

$pythonExe = [IO.Path]::GetFullPath($PythonExecutable)
Write-Host "[SETUP] Bootstrapping portable MSVC and Windows SDK into $msvcRoot..."
Push-Location $toolsRoot
try {
    if ((Split-Path $pythonExe -Leaf).ToLowerInvariant() -eq "py.exe") {
        & $pythonExe -3.12 $vsAcquireScript --accept-license
    }
    else {
        & $pythonExe $vsAcquireScript --accept-license
    }
}
finally {
    Pop-Location
}

$bootstrapExitCode = $LASTEXITCODE
if ($bootstrapExitCode -ne 0 -or -not (Test-PortableMsvc)) {
    throw "portable-msvc bootstrap did not produce setup_x64.bat."
}

Write-Host "[DONE] Portable MSVC initialized under $msvcRoot"
