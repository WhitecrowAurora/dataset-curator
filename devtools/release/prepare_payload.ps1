param(
    [Parameter(Mandatory = $true)][string]$Stage,
    [switch]$WithEnv,
    [switch]$WithLlama
)
$ErrorActionPreference = 'Stop'
$taskRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))

# 正式单文件构建和已发布在根目录的补丁都可能是最新版；同时间优先正式构建。
$shell = Get-Item -LiteralPath (Join-Path $taskRoot 'dist\desktop-single\Tagger.Shell.exe') -ErrorAction SilentlyContinue
$rootShell = Get-Item -LiteralPath (Join-Path $taskRoot 'Tagger.Shell.exe') -ErrorAction SilentlyContinue
if ($rootShell -and (-not $shell -or $rootShell.LastWriteTimeUtc -gt $shell.LastWriteTimeUtc)) {
    $shell = $rootShell
}
if (-not $shell) { throw '没有可分发的桌面壳，请运行 desktop\build.ps1 -SingleFile -SelfContained。' }
Copy-Item -LiteralPath $shell.FullName -Destination (Join-Path $Stage 'Tagger.Shell.exe') -Force
Write-Host " [pack] desktop: $($shell.FullName)"

$ui = Join-Path $Stage 'tagger\web\ui\dist'
$index = [IO.File]::ReadAllText((Join-Path $ui 'index.html'))
foreach ($match in [regex]::Matches($index, '(?:src|href)=["'']/((?:assets/)[^"'']+)["'']')) {
    if (-not (Test-Path -LiteralPath (Join-Path $ui $match.Groups[1].Value) -PathType Leaf)) {
        throw "前端入口引用的文件缺失：$($match.Groups[1].Value)。请重新运行 npm run build。"
    }
}
if ($WithLlama -and -not (Get-ChildItem -LiteralPath (Join-Path $Stage 'runtime\llama.cpp') -Filter 'llama-server.exe' -File -Recurse)) {
    throw '-WithLlama 需要已经安装的 Windows llama-server.exe。'
}
$python = Join-Path $taskRoot 'env\python\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    $python = (Get-Command python -CommandType Application -ErrorAction Stop).Source
}
$workerBuilder = Join-Path $Stage 'devtools\release\build_worker.py'
& $python -B $workerBuilder --out (Join-Path $Stage 'worker.py') | Out-Null
if ($LASTEXITCODE -ne 0) { throw "独立 worker 生成失败，退出码 $LASTEXITCODE" }

if ($WithEnv) {
    # .pth 的相对路径由 site-packages 解析；向上四级就是解压后的包根。
    # 仅修改分发暂存副本，保留开发机环境的原始路径。
    $repoPathFile = Join-Path $Stage 'env\python\Lib\site-packages\_tagger_repo.pth'
    Set-Content -LiteralPath $repoPathFile -Value '..\..\..\..' -Encoding ASCII
}
