param(
    [Parameter(Mandatory = $true)][string]$Stage,
    [Parameter(Mandatory = $true)][string]$OutputPath
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression.FileSystem
$resolvedOutput = [IO.Path]::GetFullPath($OutputPath)
$outputDirectory = Split-Path -Parent $resolvedOutput
$temporaryArchive = Join-Path $outputDirectory ('.tagger-pack-' + [guid]::NewGuid().ToString('N') + '.tmp')
# ZipFile writes the UTF-8 flag for non-ASCII names, including Chinese presets.
[IO.Compression.ZipFile]::CreateFromDirectory(
    $Stage, $temporaryArchive, [IO.Compression.CompressionLevel]::Optimal,
    $true, [Text.Encoding]::UTF8)
try {
    [IO.File]::Move($temporaryArchive, $resolvedOutput)
} catch [IO.IOException] {
    if (-not [IO.File]::Exists($resolvedOutput)) { throw }
    $previousRoot = Join-Path $outputDirectory ('.delete\pack-output-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force -Path $previousRoot | Out-Null
    $previousArchive = Join-Path $previousRoot ([IO.Path]::GetFileName($resolvedOutput))
    [IO.File]::Replace($temporaryArchive, $resolvedOutput, $previousArchive)
}
