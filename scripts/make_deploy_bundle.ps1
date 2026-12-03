# =========================================================================
# 生成可上传服务器的部署包（Windows 原生，不依赖 WSL / Git Bash）
#
# 用法（在 PowerShell 中，任意目录执行）:
#   powershell -ExecutionPolicy Bypass -File scripts\make_deploy_bundle.ps1
#
# 产物: .local\deploy\stocksage-deploy-<时间戳>.tar.gz
# =========================================================================

$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$stamp = Get-Date -Format 'yyyyMMdd-HHmm'
$outDir = Join-Path $root '.local\deploy'
$stage = Join-Path $outDir 'stage'
$dest = Join-Path $stage 'stocksage'
$pkg = Join-Path $outDir "stocksage-deploy-$stamp.tar.gz"

if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Path $dest -Force | Out-Null

# 排除目录（绝对路径 + 通用目录名）
$excludeDirs = @(
    (Join-Path $root '.git'),
    (Join-Path $root '.venv'),
    (Join-Path $root '.local'),
    (Join-Path $root '.workbuddy-ai'),
    (Join-Path $root '.superpowers'),
    (Join-Path $root '.jbeval'),
    (Join-Path $root '.idea'),
    (Join-Path $root '.vscode'),
    (Join-Path $root 'data'),
    (Join-Path $root 'outputs'),
    (Join-Path $root 'frontend\node_modules'),
    (Join-Path $root 'frontend\dist'),
    '__pycache__'
)

$roboArgs = @($root, $dest, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NC', '/NS')
foreach ($d in $excludeDirs) { $roboArgs += @('/XD', $d) }
foreach ($f in @('*.pyc', '*.log', '.jwt_secret')) { $roboArgs += @('/XF', $f) }

& robocopy @roboArgs | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy 复制失败，退出码 $LASTEXITCODE" }

New-Item -ItemType Directory -Path (Join-Path $dest 'data') -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $dest 'outputs') -Force | Out-Null

# 统一为 LF，避免服务器上执行时报 $'\r': command not found
foreach ($f in @('deploy.sh', 'update.sh', 'docker-compose.yml')) {
    $p = Join-Path $dest $f
    if (Test-Path $p) {
        $text = [IO.File]::ReadAllText($p) -replace "`r`n", "`n"
        [IO.File]::WriteAllText($p, $text, (New-Object Text.UTF8Encoding($false)))
    }
}

if (Test-Path $pkg) { Remove-Item $pkg -Force }
& tar -czf $pkg -C $stage stocksage
if ($LASTEXITCODE -ne 0) { throw "tar 打包失败" }

$sizeMB = [math]::Round((Get-Item $pkg).Length / 1MB, 2)
Write-Host "打包完成: $pkg"
Write-Host "体积: $sizeMB MB"
