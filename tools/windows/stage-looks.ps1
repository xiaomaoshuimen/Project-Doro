# 私人体验版仅带上这五个已选文件，不打包 data 目录或历史素材。
param([Parameter(Mandatory=$true)][string]$Project)
$ErrorActionPreference='Stop'
$source = Join-Path $Project 'data\characters\doro'
$target = Join-Path $PWD 'source\assets\characters\doro'
if (Test-Path -LiteralPath $target) { throw '请使用新的构建目录，避免混入其他形象文件。' }
New-Item -ItemType Directory -Path $target -Force | Out-Null
foreach ($name in 'config.json','swing.webp','doro-standing.png','doro.png','doro-four.ico') {
    $file = Get-Item -LiteralPath (Join-Path $source $name)
    if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "形象资源必须是普通文件 $name"
    }
    Copy-Item -LiteralPath $file.FullName -Destination $target
}
Copy-Item -LiteralPath (Join-Path $target 'doro-four.ico') -Destination (Join-Path $PWD 'Doro.ico') -Force
