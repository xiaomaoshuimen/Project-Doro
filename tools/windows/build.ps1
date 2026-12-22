# 用新目录构建。需要项目的 .venv、uv 和带简中语言包的 Inno Setup 6。
param(
    [Parameter(Mandatory=$true)][string]$Project,
    [Parameter(Mandatory=$true)][string]$ISCC,
    [Parameter(Mandatory=$true)][string]$Output,
    [Parameter(Mandatory=$true)][string]$Notices,
    [string]$PythonExe
)
$ErrorActionPreference = 'Stop'
$Project = (Resolve-Path -LiteralPath $Project).Path
$ISCC = (Resolve-Path -LiteralPath $ISCC).Path
$Notices = (Resolve-Path -LiteralPath $Notices).Path
$py = if ($PythonExe) { (Resolve-Path -LiteralPath $PythonExe).Path } else { Join-Path $Project '.venv\Scripts\python.exe' }
if (!(Test-Path -LiteralPath $py)) {throw '缺少项目的 .venv'}
$version = & $py -I -B -c "import sys,tomllib; print(tomllib.load(open(sys.argv[1], 'rb'))['project']['version'])" (Join-Path $Project 'pyproject.toml')
if ($LASTEXITCODE -or $version -notmatch '^\d{1,5}\.\d{1,5}\.\d{1,5}$') {throw 'pyproject.toml 版本号无效'}
foreach ($n in $version.Split('.')) {if ([int]$n -gt 65535) {throw 'Windows 版本号字段超出范围'}}
if (Test-Path -LiteralPath $Output) {throw '请选择一个未使用的输出目录'}
$dir = New-Item -ItemType Directory -Path $Output
Push-Location -LiteralPath $dir.FullName
try {
    foreach ($part in 'ui','ui\settings','character','services','services\cloud_cover','memory','core','time_system','tools\cover_engine') {
        $target = New-Item -ItemType Directory -Path ("source\"+$part) -Force
        Get-ChildItem -File -LiteralPath (Join-Path $Project $part) -Filter '*.py' |
            Copy-Item -Destination $target.FullName
    }
    Copy-Item -LiteralPath (Join-Path $Project 'services\prices.json') -Destination 'source\services'
    Copy-Item -LiteralPath (Join-Path $Project 'services\update_sources.json') -Destination 'source\services'
    New-Item -ItemType Directory -Path 'source\services\cloud_cover\remote' -Force | Out-Null
    foreach ($file in 'runner.py','run.sh','setup.sh') {
        Copy-Item -LiteralPath (Join-Path $Project "services\cloud_cover\remote\$file") -Destination 'source\services\cloud_cover\remote'
    }
    Copy-Item -LiteralPath (Join-Path $Project 'pyproject.toml') -Destination 'source'
    Copy-Item -LiteralPath $Notices -Destination 'notices' -Recurse
    $env:PYTHONNOUSERSITE='1'
    $env:PYTHONUTF8='1'
    $env:QT_QPA_PLATFORM='offscreen'
    uv pip install --target tools --python $py 'pyinstaller==6.22.3' 'pyinstaller-hooks-contrib==2026.11' 'setuptools==80.10.2'
    if ($LASTEXITCODE) {throw '构建环境准备失败'}
    $env:PYTHONPATH=(Join-Path $pwd 'tools')+';'+(Join-Path $pwd 'source')
    & (Join-Path $PSScriptRoot 'stage-looks.ps1') -Project $Project
    & $py -B -m PyInstaller --noconsole --onedir --name Doro --noupx --icon Doro.ico --paths source --paths tools --copy-metadata httpx2 --copy-metadata httpcore2 --copy-metadata openai --collect-submodules av --collect-data pypinyin --collect-submodules openai --collect-submodules anyio --collect-submodules pydantic --collect-submodules httpx2 --collect-submodules httpcore2 --hidden-import truststore --hidden-import anyio._backends._asyncio --add-data 'source\services\prices.json:services' --add-data 'source\services\update_sources.json:services' --add-data 'source\pyproject.toml:.' --add-data 'source\assets\characters\doro:assets\characters\doro' --add-data 'source\tools\cover_engine:tools\cover_engine' --add-data 'source\services\cloud_cover\remote:services\cloud_cover\remote' --exclude-module tkinter (Join-Path $PSScriptRoot 'desktop_entry.py')
    if ($LASTEXITCODE) {throw '桌宠打包失败'}
    $check = Start-Process -FilePath (Join-Path $pwd 'dist\Doro\Doro.exe') -ArgumentList '--smoke-test',$version -WindowStyle Hidden -PassThru -Wait
    if ($check.ExitCode) {throw "自检失败 $($check.ExitCode)"}
    & $ISCC "/DBuildDir=$($dir.FullName)" "/DDoroVersion=$version" (Join-Path $PSScriptRoot 'Doro.iss')
    if ($LASTEXITCODE) {throw '安装程序编译失败'}
    Get-FileHash -LiteralPath 'release\Doro-Setup.exe'
} finally {
    Pop-Location
}
