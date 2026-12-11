param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("Check", "Write")]
    [string]$Mode,

    [Parameter(Mandatory = $true)]
    [string]$ProjectDirectory,

    [Parameter(Mandatory = $true)]
    [string]$RepositoryDirectory,

    [Parameter(Mandatory = $true)]
    [string]$DllPath
)

$ErrorActionPreference = "Stop"

$projectRoot = [IO.Path]::GetFullPath($ProjectDirectory)
$repositoryRoot = [IO.Path]::GetFullPath($RepositoryDirectory)
$dll = [IO.Path]::GetFullPath($DllPath)
$stamp = "$dll.inputs.sha256"
$sha256 = [Security.Cryptography.SHA256]::Create()

function Get-FileSha256([string]$Path) {
    $fileSha256 = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try {
        return ([BitConverter]::ToString($fileSha256.ComputeHash($stream))).Replace('-', '')
    }
    finally {
        $stream.Dispose()
        $fileSha256.Dispose()
    }
}

try {
    $inputFiles = @(
        Get-ChildItem -LiteralPath $projectRoot -Recurse -File |
        Where-Object {
            $_.FullName -notmatch '[\\/](bin|obj)[\\/]' -and
            $_.Extension -in '.cs', '.csproj', '.lib', '.props', '.targets'
        }
    )
    $inputFiles += @(
        Join-Path $repositoryRoot 'global.json'
        Join-Path $repositoryRoot 'build_tools\build_native_hook.bat'
        $PSCommandPath
    ) | Where-Object { Test-Path -LiteralPath $_ } | ForEach-Object { Get-Item -LiteralPath $_ }

    $inputLines = $inputFiles |
        Sort-Object FullName -Unique |
        ForEach-Object {
            $relative = $_.FullName.Substring($repositoryRoot.Length).TrimStart('\', '/')
            $hash = Get-FileSha256 $_.FullName
            "$relative|$hash"
        }

    $payload = [Text.Encoding]::UTF8.GetBytes(($inputLines -join "`n"))
    $fingerprint = ([BitConverter]::ToString($sha256.ComputeHash($payload))).Replace('-', '')
}
finally {
    $sha256.Dispose()
}

if ($Mode -eq "Check") {
    if ((Test-Path -LiteralPath $dll) -and (Test-Path -LiteralPath $stamp)) {
        $stored = (Get-Content -LiteralPath $stamp -Raw).Trim()
        $dllHash = Get-FileSha256 $dll
        if ($stored -eq "$fingerprint`n$dllHash") {
            exit 0
        }
    }
    exit 1
}

if (-not (Test-Path -LiteralPath $dll)) {
    throw "Native hook DLL was not produced: $dll"
}

Set-Content -LiteralPath $stamp -Value "$fingerprint`n$(Get-FileSha256 $dll)" -Encoding Ascii -NoNewline
Write-Output $fingerprint
