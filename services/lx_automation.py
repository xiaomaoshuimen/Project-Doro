"""通过 Windows 辅助功能操作洛雪的搜索结果。只在最后一步提交音质。"""
import json
import os
import re
from pathlib import Path
import subprocess
from threading import Event
from time import monotonic


_ERRORS = {
    "closed": "请先打开洛雪音乐桌面版，等主窗口显示后再试。",
    "version": "请用洛雪桌面版 2.12 的中文界面，或把下载好的歌曲拖给我。",
    "busy": "洛雪窗口有弹窗或还在编辑，请先处理完再点歌。",
    "changed": "洛雪窗口或歌曲变了，没继续操作。请再试一次，或把音频拖给我。",
    "missing": "洛雪当前搜索结果里没找到完全匹配的版本，可以换个来源或把音频拖给我。",
    "ambiguous": "洛雪找到了不同歌手的同名歌曲，告诉我想听谁的吧，比如「洛雪下载 温岚 - 夏天的风」。",
    "recordings": "洛雪里这位歌手有多个录音版本，选好后把你想听的那份音频拖给我吧。",
    "quality": "没找到可用的音质选项，请检查洛雪的下载设置和当前音源，或直接拖入音频。",
    "timeout": "洛雪响应较慢，请检查下载列表，下载好后也可以直接拖给我。",
    "ui": "我没能操作洛雪，请打开它的中文主窗口再试，或直接拖入下载好的音频。",
    "task": "洛雪的上一条任务状态不确定，我先不重复下载啦，请检查洛雪下载列表。",
}

_SOURCES = ("小蜗音乐", "小枸音乐", "小秋音乐", "小芸音乐", "小蜜音乐", "聚合大会")
_FINAL_FAILURES = ("failed", "blocked", "corrupt")
_STATES = (*_FINAL_FAILURES, "pending", "paused", "done", "unknown")


class AutomationError(ValueError):
    """只有明确没有提交下载的 missing、quality 才能直接尝试下一平台。"""

    def __init__(self, code, *, platform="", platforms=(), window=""):
        self.code = code if code in _ERRORS else "ui"
        self.platform = platform
        self.platforms = tuple(platforms)
        self.window = window
        super().__init__(_ERRORS[self.code])


class Ticket(tuple):
    """兼容原先歌名、歌手二元组。仅当次任务保留窗口及版本信息。"""

    def __new__(cls, title, artist, *, platform="", platforms=(), album="", seconds=0, quality="", token=""):
        obj = super().__new__(cls, (title, artist))
        obj.title, obj.artist = title, artist
        obj.platform, obj.platforms = platform, tuple(platforms)
        obj.album, obj.seconds = album, seconds
        obj.quality, obj.token = quality, token
        obj.retried = False
        obj.consumed = False
        obj.last_state = "unknown"
        obj.last_platform = platform
        obj.row_id = ""
        obj.rechecking = False
        return obj


# 固定脚本随模块一起打包。查询词由环境传入，绝不拼入命令或脚本。
# 只向已核对的洛雪窗口发送右键事件。搜索和菜单均通过可访问性控件操作，
# 不使用系统鼠标或键盘，也不把当前窗口的其他文字带回 Doro。
_COMMON = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$platform = ''
$platforms = @()
function Fail($reason) {
    $fault = @{code=$reason; platform=$platform; platforms=@($platforms); window=$token}
    [Console]::WriteLine(($fault | ConvertTo-Json -Compress))
    exit 1
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class LxMenu {
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h,int m,IntPtr w,IntPtr l);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h,int show);
}
'@
[void][LxMenu]::SetProcessDPIAware()
$ae = [Windows.Automation.AutomationElement]
$tree = [Windows.Automation.TreeScope]
$type = [Windows.Automation.ControlType]
$walker = [Windows.Automation.TreeWalker]::ControlViewWalker
$all = [Windows.Automation.Condition]::TrueCondition
$title = $env:DORO_LX_TITLE
$artist = $env:DORO_LX_ARTIST
function Key([string]$text) { return ($text.Normalize([Text.NormalizationForm]::FormKC).Trim() -replace '\s+',' ').ToLowerInvariant() }
function Find-By($node,$prop,$value) {
    $test = [Windows.Automation.PropertyCondition]::new($prop,$value)
    $node.FindAll($tree::Descendants,$test)
}
function Get-Quality {
    Find-By $win $ae::ControlTypeProperty $type::Button | Where-Object {
        $_.Current.Name -match '^(普通音质 128K|高清音质 320K|无损音质 FLAC)( - [\d.]+ [KMG]I?B)?$' -and
        $_.Current.IsEnabled -and !$_.Current.IsOffscreen
    }
}
function Get-Header($quality) {
    $body = $walker.GetParent($quality)
    $cap = $walker.GetFirstChild($body)
    if ($cap.Current.ControlType -ne $type::Text) { Fail 'changed' }
    return $cap.Current.Name
}
function Get-RowX($rowBounds, $blocked) {
    # 始终在同一行找空白，跳过会拦截右键的歌手、专辑、旧菜单和其他文字。
    foreach ($fraction in @(.60, .53, .49, .66, .56, .72, .81, .46, .75, .85)) {
        $screenX = [int]($rowBounds.Left + $rowBounds.Width * $fraction)
        $free = $true
        foreach ($box in $blocked) {
            if ($screenX -ge $box.Left-10 -and $screenX -le $box.Right+10) {
                $free = $false
                break
            }
        }
        if ($free) { return $screenX }
    }
    Fail 'changed'
}
function Check-Query {
    if ($value.Current.Value -cne $query -or $win.Current.NativeWindowHandle -ne $handle.ToInt32()) { Fail 'changed' }
    if ($platform -and !(Is-Selected $activeSource)) { Fail 'changed' }
}
function Get-Rows {
    $names = Find-By $win $ae::ClassNameProperty 'select name'
    foreach ($name in $names) {
        if ((Key $name.Current.Name) -cne (Key $title)) { continue }
        $row = $walker.GetParent($name)
        if ($row.Current.ClassName -notmatch '^list-item( selected)?$' -or
            $walker.GetParent($row).Current.ClassName -ne 'scroll') { continue }
        $cells = @($row.FindAll($tree::Children,$all) | Where-Object { $_.Current.ClassName -eq 'select' })
        if (!$cells.Count) { continue }
        $singer = $cells[0].Current.Name.Trim()
        if (!$singer -or $singer.Length -gt 100 -or ($artist -and (Key $singer) -cne (Key $artist))) { continue }
        $album = if ($cells.Count -gt 1) { $cells[1].Current.Name } else { '' }
        $duration = $row.FindAll($tree::Children,$all) | ForEach-Object {
            if ($_.Current.ControlType -eq $type::Text) { $_.Current.Name }
        } | Where-Object { $_ -match '^\d{1,2}:[0-5]\d$' } | Select-Object -Last 1
        $seconds = 0
        if ($duration -match '^(\d{1,2}):([0-5]\d)$') { $seconds = [int]$Matches[1]*60+[int]$Matches[2] }
        [pscustomobject]@{ Row=$row; Title=$name.Current.Name; Artist=$singer; Recording=($album+'|'+$duration); Album=$album; Seconds=$seconds }
    }
}
function Get-Menu {
    foreach ($bar in (Find-By $win $ae::ControlTypeProperty $type::ToolBar)) {
        $items = $bar.FindAll($tree::Children,$all)
        if ($items.Count -ge 3 -and $items[0].Current.Name -eq '播放' -and
            $items[1].Current.Name -eq '下载' -and $items[2].Current.Name -eq '稍后播放' -and
            $items[1].Current.ControlType -eq $type::TabItem -and $items[1].Current.IsEnabled) {
            return $items[1]
        }
    }
}
$ids = @((Get-Process -Name lx-music-desktop -ErrorAction SilentlyContinue).Id)
$windows = @($ae::RootElement.FindAll($tree::Children,$all) | Where-Object {
    $_.Current.ProcessId -in $ids -and $_.Current.ClassName -eq 'Chrome_WidgetWin_1'
})
if ($windows.Count -ne 1) { Fail 'closed' }
$win = $windows[0]
$process = Get-Process -Id $win.Current.ProcessId
$version = (Get-Item -LiteralPath $process.Path).VersionInfo
if ($version.ProductName -ne 'lx-music-desktop' -or $version.FileVersion -notlike '2.12.*') { Fail 'version' }
$handle = [IntPtr]$win.Current.NativeWindowHandle
$token = '{0}:{1}:{2}' -f $process.Id,$handle,$process.StartTime.Ticks
if ($env:DORO_LX_OWNER -and $env:DORO_LX_OWNER -cne $token) { Fail 'changed' }
function Is-Selected($tab) {
    if (!$tab -or !$tab.Current.IsEnabled) { return $false }
    return $tab.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Current.IsSelected
}
function Select-Tab($tab) {
    if (!$tab -or !$tab.Current.IsEnabled -or $tab.Current.IsOffscreen) { Fail 'changed' }
    if (!(Is-Selected $tab)) {
        $tab.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
    }
}
function Get-Sources {
    $tabs = @(Find-By $win $ae::ControlTypeProperty $type::TabItem | Where-Object {
        $_.Current.Name -in ($env:DORO_LX_TABS -split ',') -and $_.Current.IsEnabled -and
        $walker.GetParent($_).Current.ControlType -eq $type::Tab
    })
    $current = @($tabs | Where-Object { Is-Selected $_ })
    if ($current.Count -ne 1) { return }
    $container = $walker.GetParent($current[0])
    $labels = @($tabs | ForEach-Object { $_.Current.Name })
    if (@($labels | Select-Object -Unique).Count -ne $tabs.Count) { return }
    foreach ($tab in $tabs) {
        if (![Windows.Automation.Automation]::Compare($container,$walker.GetParent($tab))) { return }
    }
    $current[0]
    $tabs | Where-Object { $_.Current.Name -ne $current[0].Current.Name }
}
"""

_LIST = _COMMON + r"""
$tabs = @(Get-Sources)
$result = @{platforms=@($tabs | ForEach-Object { $_.Current.Name })}
"""

_WINDOW = r"""
if ([LxMenu]::IsIconic($handle)) {
    if ($env:DORO_LX_OWNER) { Fail 'task' }
    # 恢复到原大小但不抢占前台。
    [void][LxMenu]::ShowWindow($handle,4)
    Start-Sleep -Milliseconds 400
}
for ($i=0; $i -lt 16; $i++) {
    $edits = @(Find-By $win $ae::NameProperty 'Search for something...' | Where-Object {
        $_.Current.ControlType -eq $type::Edit -and $_.Current.IsEnabled
    })
    if ($edits.Count -eq 1) { break }
    Start-Sleep -Milliseconds 200
}
if ($edits.Count -ne 1) { Fail 'ui' }
$edit = $edits[0]
$value = $edit.GetCurrentPattern([Windows.Automation.ValuePattern]::Pattern)
$query = $title
if ($artist) { $query += ' ' + $artist }
if ($env:DORO_LX_PAST -and ($env:DORO_LX_PAST -cne $token -or
    $edit.Current.HasKeyboardFocus -or $value.Current.Value -cne $query)) { Fail 'changed' }
if ((Get-Quality) -or ($edit.Current.HasKeyboardFocus -and $value.Current.Value -and
    $value.Current.Value -ne $query)) { Fail 'busy' }
"""

# 下载页仅在上次调用已经提交、但仍没有拿到文件时进入。不能根据超时推断失败。
_TASK = r"""
function Read-Status($labels) {
    # 显式终止的文案才可触发重试。未知状态、暂停、取消都由用户接管。
    if ($labels -match '暂停|取消|手动停止') { return 'paused' }
    if ($labels -match '^(下载完成|已完成)$') { return 'done' }
    if ($labels -match '正在下载|等待下载|排队|下载中|重试中|获取中|正在获取|处理中|正在重试') { return 'pending' }
    if ($labels -match '付费|权限|会员|登录|版权|VIP|购买|无权|不允许下载') { return 'blocked' }
    if ($labels -match '^(文件损坏|音频损坏|校验失败|文件校验失败)$') { return 'corrupt' }
    if ($labels -match '^(获取音乐链接失败|获取下载链接失败|获取音乐地址失败|下载失败|解析失败|获取链接失败|获取歌曲链接失败)$') { return 'failed' }
    if ($labels -match '^\d+([.]\d+)?%$') { return 'pending' }
    return 'unknown'
}
function Get-DownloadTab {
    foreach ($bar in (Find-By $win $ae::ControlTypeProperty $type::ToolBar)) {
        $tabs = @($bar.FindAll($tree::Children,$all) | Where-Object { $_.Current.ControlType -eq $type::TabItem })
        $labels = @($tabs | ForEach-Object { $_.Current.Name })
        # 右键菜单也有同名的「搜索、下载」，但以「播放」开头。
        if ($labels.Count -gt 2 -and $labels[0] -eq '搜索' -and '下载' -in $labels) {
            $tabs | Where-Object { $_.Current.Name -eq '下载' }
        }
    }
}
function Get-Task {
    if (!(Is-Selected $nav) -or !(Is-Selected $view) -or $value.Current.Value -cne $priorQuery) { Fail 'task' }
    $rows = @(Find-By $win $ae::ClassNameProperty 'select name' | Where-Object {
        (Key $_.Current.Name) -in @((Key ($title+' - '+$artist)),(Key ($artist+' - '+$title)))
    })
    if ($rows.Count -ne 1) { Fail 'task' }
    $item = $walker.GetParent($rows[0])
    if ($item.Current.ClassName -notmatch '^list-item( selected)?$' -or
        $walker.GetParent($item).Current.ClassName -ne 'scroll') { Fail 'task' }
    $cells = $item.FindAll($tree::Descendants,$all)
    $labels = @($cells | Where-Object {
        $_.Current.ControlType -eq $type::Text -and $_.Current.Name -cne $rows[0].Current.Name
    } | ForEach-Object { $_.Current.Name.Trim() })
    $qualities = @($labels | Where-Object { $_ -match '^(128K|320K|FLAC)$' })
    if ($qualities.Count -ne 1 -or $qualities[0] -ne $env:DORO_LX_QUALITY) { Fail 'task' }
    $start = @($cells | Where-Object {
        $_.Current.ControlType -eq $type::Button -and $_.Current.Name -eq '开始任务' -and
        $_.Current.IsEnabled -and !$_.Current.IsOffscreen
    })
    $status = Read-Status $labels
    if ($status -in @('failed','corrupt','blocked') -and $start.Count -ne 1) { Fail 'task' }
    return @{status=$status; row=$item; button=$start[0]; id=($item.GetRuntimeId() -join ',')}
}
$priorQuery = $value.Current.Value
if ((Key $priorQuery) -notin @((Key $title),(Key $query)) -or $edit.Current.HasKeyboardFocus) { Fail 'task' }
$navigation = @(Get-DownloadTab)
if ($navigation.Count -ne 1) { Fail 'task' }
$nav = $navigation[0]
if (!(Is-Selected $nav)) {
    $tabs = @(Get-Sources)
    if (!$tabs.Count -or $tabs[0].Current.Name -cne $env:DORO_LX_PRIOR -or $env:DORO_LX_ROW) { Fail 'task' }
    Select-Tab $nav
}
for ($i=0; $i -lt 15; $i++) {
    Start-Sleep -Milliseconds 150
    $views = @(Find-By $win $ae::NameProperty '所有任务' | Where-Object { $_.Current.ControlType -eq $type::TabItem })
    if ($views.Count -eq 1 -and (Is-Selected $views[0])) { break }
}
if ($i -eq 15) { Fail 'task' }
$view = $views[0]
$job = Get-Task
if ($env:DORO_LX_ROW -and $env:DORO_LX_ROW -cne $job.id) { Fail 'task' }
$result = @{status=$job.status; row=$job.id}
"""

_VERIFY = r"""
if ($job.status -notin @('failed','blocked','corrupt') -or $job.status -ne $env:DORO_LX_STATUS) { Fail 'task' }
Start-Sleep -Milliseconds 650
$checked = Get-Task
if ($job.status -ne $checked.status -or ![Windows.Automation.Automation]::Compare($job.row,$checked.row)) { Fail 'task' }
"""

_RETRY = _VERIFY + r"""
if ($checked.status -ne 'failed' -or ![Windows.Automation.Automation]::Compare($job.button,$checked.button)) { Fail 'task' }
$checked.button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
$result = @{retried=$true}
"""

_SEARCH = r"""
if ($env:DORO_LX_FROM) {
    $beforeSearch = @(Get-Sources)
    if (!$beforeSearch.Count -or $beforeSearch[0].Current.Name -ne $env:DORO_LX_FROM) { Fail 'changed' }
}
$value.SetValue($query)
Start-Sleep -Milliseconds 260
Check-Query
# 编辑框非空时相邻的两个按钮分别为清空、搜索。
$clear = $walker.GetNextSibling($edit)
$search = $walker.GetNextSibling($clear)
foreach ($button in @($clear,$search)) {
    $b = $button.Current.BoundingRectangle
    if ($button.Current.ControlType -ne $type::Button -or $button.Current.Name -or
        [Math]::Abs($b.Top - $edit.Current.BoundingRectangle.Top) -gt 5 -or
        $b.Left -lt ($edit.Current.BoundingRectangle.Right - 5) -or $b.Width -gt 100) { Fail 'ui' }
}
$search.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
for ($i=0; $i -lt 18; $i++) {
    Start-Sleep -Milliseconds 180
    Check-Query
    $tabs = @(Get-Sources)
    if ($tabs.Count) { break }
}
if (!$tabs.Count) { Fail 'changed' }
if ($env:DORO_LX_FROM -and $tabs[0].Current.Name -ne $env:DORO_LX_FROM) { Fail 'changed' }
if ($env:DORO_LX_TARGET -and $tabs[0].Current.Name -ne $env:DORO_LX_TARGET) {
    $new = @($tabs | Where-Object { $_.Current.Name -ceq $env:DORO_LX_TARGET })
    if ($new.Count -ne 1) { Fail 'changed' }
    Select-Tab $new[0]
    for ($i=0; $i -lt 15; $i++) {
        Start-Sleep -Milliseconds 160
        Check-Query
        $tabs = @(Get-Sources)
        if ($tabs.Count -and $tabs[0].Current.Name -ceq $env:DORO_LX_TARGET) { break }
    }
    if ($i -eq 15) { Fail 'changed' }
}
$activeSource = $tabs[0]
$platform = $activeSource.Current.Name
$platforms = @($tabs | ForEach-Object { $_.Current.Name })
Start-Sleep -Milliseconds 900
$previous = ''
for ($i=0; $i -lt 25; $i++) {
    Check-Query
    $choices = @(Get-Rows)
    if ($env:DORO_LX_OWNER) {
        $choices = @($choices | Where-Object {
            $_.Seconds -gt 0 -and [Math]::Abs($_.Seconds - [int]$env:DORO_LX_SECONDS) -le 2 -and
            (Key $_.Album) -ceq (Key $env:DORO_LX_ALBUM)
        })
    }
    $signature = ($choices | ForEach-Object { $_.Artist + '|' + $_.Recording }) -join ';'
    if ($choices.Count -and $signature -ceq $previous) { break }
    $previous = $signature
    Start-Sleep -Milliseconds 360
}
if (!$choices.Count) { Fail 'missing' }
if ($i -eq 25) { Fail 'changed' }
if (@($choices | ForEach-Object { Key $_.Artist } | Select-Object -Unique).Count -ne 1) { Fail 'ambiguous' }
if (@($choices.Recording | Select-Object -Unique).Count -ne 1) { Fail 'recordings' }
$choice = $choices[0]
$target = $choice.Row
$expected = $choice.Title + ' ' + $choice.Artist
if ($target.Current.IsOffscreen) {
    $target.GetCurrentPattern([Windows.Automation.ScrollItemPattern]::Pattern).ScrollIntoView()
    Start-Sleep -Milliseconds 320
}
Check-Query
if (Get-Quality) { Fail 'busy' }
$r = $target.Current.BoundingRectangle
$base = $win.Current.BoundingRectangle
$oldMenu = Get-Menu
$blocked = @(Find-By $target $ae::ControlTypeProperty $type::Text | ForEach-Object {
    $_.Current.BoundingRectangle
})
if ($oldMenu) {
    $blocked += $walker.GetParent($oldMenu).Current.BoundingRectangle
}
$x = [int]((Get-RowX $r $blocked) - $base.Left)
$y = [int]($r.Top-$base.Top + $r.Height/2)
if ($x -lt 1 -or $x -ge $base.Width -or $y -lt 80 -or $y -ge $base.Height-55 -or
    $target.Current.IsOffscreen -or $r.Height -lt 10 -or $r.Height -gt 130) { Fail 'changed' }
$pos = [IntPtr](($y -shl 16) + $x)
if (![LxMenu]::PostMessage($handle,516,[IntPtr]2,$pos) -or
    ![LxMenu]::PostMessage($handle,517,[IntPtr]::Zero,$pos)) { Fail 'ui' }
for ($i=0; $i -lt 15; $i++) {
    Start-Sleep -Milliseconds 180
    $menu = Get-Menu
    if ($menu -and [Math]::Abs($menu.Current.BoundingRectangle.Left - $base.Left - $x) -lt 12) {
        $selected = @(Find-By $win $ae::ClassNameProperty 'list-item selected')
        if ($selected.Count -eq 1 -and [Windows.Automation.Automation]::Compare($selected[0],$target)) { break }
    }
    $menu = $null
}
if (!$menu) { Fail 'changed' }
Check-Query
$selected = @(Find-By $win $ae::ClassNameProperty 'list-item selected')
if ($selected.Count -ne 1 -or ![Windows.Automation.Automation]::Compare($selected[0],$target)) { Fail 'changed' }
$menu.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
for ($i=0; $i -lt 16; $i++) {
    Start-Sleep -Milliseconds 180
    $buttons = @(Get-Quality)
    if ($buttons.Count) { break }
}
if (!$buttons.Count) { Fail 'changed' }
Start-Sleep -Milliseconds 220
Check-Query
$buttons = @(Get-Quality)
if (!$buttons.Count) { Fail 'changed' }
foreach ($button in $buttons) {
    if ((Get-Header $button) -cne $expected) { Fail 'changed' }
}
$result = @{ title=$choice.Title; artist=$choice.Artist; options=@($buttons | ForEach-Object { $_.Current.Name });
    album=$choice.Album; seconds=$choice.Seconds; platform=$platform; platforms=$platforms; token=$token }
"""

_PROBE = _COMMON + _WINDOW + _SEARCH

# 探测时整个子进程中都不包含这段代码。
_SUBMIT = r"""
foreach ($kind in @('高清音质 320K','无损音质 FLAC','普通音质 128K')) {
    if ($env:DORO_LX_QUALITY -and !$kind.EndsWith(' ' + $env:DORO_LX_QUALITY)) { continue }
    $matchesForKind = @($buttons | Where-Object { $_.Current.Name.StartsWith($kind) })
    if ($matchesForKind.Count -gt 1) { Fail 'changed' }
    if ($matchesForKind.Count -eq 1) {
        $download = $matchesForKind[0]
        break
    }
}
Check-Query
if (!$download) {
    # 仅在确知音质弹窗属于当前歌曲、并且确实没有目标音质时收起，允许换平台。
    if (!$env:DORO_LX_QUALITY -or (Get-Header $buttons[0]) -cne $expected) { Fail 'changed' }
    $body = $walker.GetParent($buttons[0])
    $cap = $walker.GetFirstChild($walker.GetParent($body))
    $close = $walker.GetFirstChild($cap)
    if ($close.Current.ControlType -ne $type::Button -or $close.Current.Name -or
        $close.Current.BoundingRectangle.Height -gt 36 -or $close.Current.BoundingRectangle.Width -gt 50) { Fail 'changed' }
    $close.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    Fail 'quality'
}
if ((Get-Header $download) -cne $expected -or !$download.Current.IsEnabled -or
    $download.Current.IsOffscreen -or $download.Current.Name -notin $result.options) { Fail 'changed' }
$download.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
$result.quality = $kind.Split(' ')[1]
"""
_REPORT = "\n[Console]::WriteLine(($result | ConvertTo-Json -Compress))"


def _platforms(result):
    names = result.get("platforms")
    if not isinstance(names, list):
        return ()
    return tuple(dict.fromkeys(name for name in names if name in _SOURCES))


def _run(script, title, artist, cancel, *, platform="", previous=None, observed=""):
    if cancel.is_set():
        raise InterruptedError
    if os.name != "nt":
        raise AutomationError("version")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script += _REPORT
    env = {name: os.environ[name] for name in (
        "SystemRoot", "WINDIR", "TEMP", "TMP", "PATH", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
        "ProgramFiles", "ProgramData", "COMSPEC", "SystemDrive",
    ) if name in os.environ}
    if isinstance(observed, tuple):
        observed, env["DORO_LX_PAST"] = observed
    env.update(DORO_LX_TITLE=title, DORO_LX_ARTIST=artist, DORO_LX_TABS=",".join(_SOURCES),
               DORO_LX_TARGET=platform, DORO_LX_FROM=observed)
    if previous is not None:
        env.update(DORO_LX_OWNER=previous.token, DORO_LX_PRIOR=previous.last_platform,
                   DORO_LX_SECONDS=str(previous.seconds), DORO_LX_ALBUM=previous.album,
                   DORO_LX_QUALITY=previous.quality, DORO_LX_ROW=previous.row_id,
                   DORO_LX_STATUS=previous.last_state)
    try:
        proc = subprocess.Popen(
            [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        raise AutomationError("ui") from None
    deadline = monotonic() + 32
    try:
        while True:
            if cancel.is_set():
                raise InterruptedError
            if monotonic() >= deadline:
                raise AutomationError("timeout")
            try:
                output, _ = proc.communicate(timeout=.15)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    status = output.decode("utf-8", errors="replace").strip()
    try:
        result = json.loads(status)
    except (ValueError, RecursionError):
        raise AutomationError(status if proc.returncode else "ui") from None
    if not isinstance(result, dict):
        raise AutomationError("ui")
    if proc.returncode:
        names = _platforms(result)
        actual = result.get("platform")
        code = result.get("code")
        window = result.get("window")
        raise AutomationError(code if isinstance(code, str) else "ui",
                              platform=actual if actual in names else "", platforms=names,
                              window=window if isinstance(window, str) and re.fullmatch(r"\d+:-?\d+:\d+", window) else "")
    return result


def platforms(cancel: Event) -> tuple[str, ...]:
    """只读取当前搜索页，首位为洛雪实际选中的标签。其他页面不猜测。"""
    result = _run(_LIST, "", "", cancel)
    return _platforms(result)


def _invoke(title, artist, cancel, *, inspect_only, platform="", previous=None, observed=""):
    script = _PROBE if previous is None else _COMMON + _WINDOW + _TASK + _VERIFY + _SEARCH
    if not inspect_only:
        script += _SUBMIT
    result = _run(script, title, artist, cancel, platform=platform, previous=previous, observed=observed)
    if not all(isinstance(result.get(k), str) and result[k].strip() for k in ("title", "artist")):
        raise AutomationError("ui")
    if not result.get("options") or (platform and result.get("platform") != platform):
        raise AutomationError("changed")
    return result


def _valid(ticket):
    return (isinstance(ticket, Ticket) and bool(ticket.token) and not ticket.consumed
            and ticket.quality in ("320K", "FLAC", "128K") and ticket.platform in ticket.platforms
            and ' - ' not in ticket.title and ' - ' not in ticket.artist)


def task_status(ticket: Ticket, cancel: Event) -> str:
    """只有唯一匹配当前进程、曲名、歌手、音质和同一行的任务才有已知状态。"""
    if not _valid(ticket):
        return "unknown"
    ticket.last_state = "unknown"
    try:
        result = _run(_COMMON + _WINDOW + _TASK, ticket.title, ticket.artist, cancel, previous=ticket)
    except AutomationError:
        return "unknown"
    row = result.get("row")
    if not isinstance(row, str) or not re.fullmatch(r"[-0-9,]{1,240}", row):
        return "unknown"
    if ticket.row_id and row != ticket.row_id:
        return "unknown"
    ticket.row_id = row
    if result.get("status") in _STATES:
        ticket.last_state = result["status"]
    return ticket.last_state


def retry(ticket: Ticket, cancel: Event) -> bool:
    """只重试同一行的「开始任务」一次，不新建任务。"""
    if not _valid(ticket) or ticket.retried or ticket.last_state != "failed" or not ticket.row_id:
        return False
    ticket.retried = True
    try:
        result = _run(_COMMON + _WINDOW + _TASK + _RETRY, ticket.title, ticket.artist,
                      cancel, previous=ticket)
        return result.get("retried") is True
    except AutomationError:
        return False
    finally:
        ticket.last_state = "unknown"


def _preferred(cancel):
    from services import music_experience

    available = platforms(cancel)
    if len(available) < 2:
        return "", ""
    ordered = music_experience.rank(["lx:" + p for p in available if p == available[0] or p != "聚合大会"])
    first = ordered[0].removeprefix("lx:") if ordered else ""
    if first in available and first not in (available[0], "聚合大会"):
        return first, available[0]
    return "", ""


def download(title: str, artist: str, cancel: Event, *, platform="", previous=None, after_miss=None) -> Ticket:
    """首次优先使用历史表现较好的平台。换台前再次确认上一首已明确终止。"""
    observed = ""
    if platform and (platform not in _SOURCES or platform == "聚合大会"):
        raise AutomationError("changed")
    if previous is not None:
        if (not _valid(previous) or not (previous.row_id or previous.rechecking)
                or previous.last_state not in _FINAL_FAILURES
                or previous.platform == platform or platform not in previous.platforms
                or not previous.seconds or not previous.album
                or title != previous.title or (artist and artist != previous.artist)):
            raise AutomationError("task")
        artist = previous.artist
    elif after_miss is not None:
        if not after_miss.window or platform not in after_miss.platforms or platform == after_miss.platform:
            raise AutomationError("changed")
        observed = after_miss.platform, after_miss.window
    elif not platform:
        platform, observed = _preferred(cancel)
    try:
        result = _invoke(title, artist, cancel, inspect_only=False, platform=platform, previous=previous,
                         observed=observed)
    except AutomationError as err:
        if previous is not None:
            if err.code in ("missing", "quality") and err.platform == platform:
                # 搜索页和下载页使用不同的控件树。重回下载页重新核对上一条终止状态。
                previous.last_platform, previous.row_id, previous.rechecking = platform, "", True
            else:
                previous.consumed = True
        raise
    if previous is not None:
        previous.consumed = True
    # 后续平台始终用首份录音的时长校验，避免每换一次平台就累积两秒的偏差。
    return Ticket(result["title"], result["artist"], platform=result.get("platform", ""),
                  platforms=_platforms(result), album=previous.album if previous else result.get("album", ""),
                  seconds=previous.seconds if previous else result.get("seconds", 0), quality=result.get("quality", ""),
                  token=result.get("token", ""))
