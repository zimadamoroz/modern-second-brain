# Windows PowerShell 5.1. Файл нарочно ASCII: без BOM 5.1 читает его в системной ANSI.
# Повторяет irm|iex, кодовую страницу 866 и профиль с кириллицей и пробелом.
$ErrorActionPreference = 'Stop'

function New-CyrillicName {
    # Алексей
    return -join @(
        [char]0x0410, [char]0x043B, [char]0x0435, [char]0x043A,
        [char]0x0441, [char]0x0435, [char]0x0439
    )
}

$name = New-CyrillicName
# Морозов
$surname = -join @(
    [char]0x041C, [char]0x043E, [char]0x0440, [char]0x043E,
    [char]0x0437, [char]0x043E, [char]0x0432
)
$person = "$name $surname"

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$real = (Get-Command python).Source
if (-not $real) { throw 'на PATH нет python' }

Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue
Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue

$pyHome = Join-Path $env:TEMP "$name\py-probe"
if (Test-Path -LiteralPath $pyHome) { Remove-Item -LiteralPath $pyHome -Recurse -Force }
& $real -m venv $pyHome
if ($LASTEXITCODE -ne 0) { throw "не создалось окружение в $pyHome" }
$probePy = Join-Path $pyHome 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $probePy)) { throw "нет $probePy" }

$pyCmd = "@echo off`r`n""%~dp0python.exe"" %*`r`n"
[System.IO.File]::WriteAllText((Join-Path $pyHome 'Scripts\py.cmd'), $pyCmd, (New-Object System.Text.ASCIIEncoding))
$env:Path = "$(Join-Path $pyHome 'Scripts');$env:Path"

$shown = (Get-Command python).Source
if ($shown -notlike "*$name*") { throw "python на PATH не из не-ASCII каталога: $shown" }

cmd.exe /c 'chcp 866>nul'
[Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding(866)
[Console]::InputEncoding = [System.Text.Encoding]::GetEncoding(866)

$realFile = [System.IO.Path]::GetTempFileName()
$probe = @'
import sys
open(sys.argv[1], 'w', encoding='utf-8').write(sys.executable)
'@
& python -c $probe $realFile
if ($LASTEXITCODE -ne 0) { throw 'python не записал sys.executable в файл' }
$realExe = [System.IO.File]::ReadAllText($realFile).Trim()
if ($realExe -notlike "*$name*") { throw "sys.executable без кириллицы: $realExe" }

$previous = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$printed = & python -c "import sys; print(sys.executable)" 2>$null
$printExit = $LASTEXITCODE
$ErrorActionPreference = $previous
if ($printExit -eq 0 -and "$printed".Trim() -eq $realExe) {
    throw 'тест не воспроизвёл порчу пути: stdout Python совпал с путём при кодовой странице 866'
}

$homeDir = Join-Path $env:TEMP $person
$env:BRAIN_HOME = Join-Path $homeDir 'brain'
$env:BRAIN_BIN_DIR = Join-Path $homeDir '.local\bin'
$env:BRAIN_NO_SETUP = '1'
$env:BRAIN_REPO = $repo
if (Test-Path -LiteralPath $env:BRAIN_HOME) { Remove-Item -LiteralPath $env:BRAIN_HOME -Recurse -Force }
if (Test-Path -LiteralPath $env:BRAIN_BIN_DIR) { Remove-Item -LiteralPath $env:BRAIN_BIN_DIR -Recurse -Force }

git -C $repo checkout -B ci-install-smoke
if ($LASTEXITCODE -ne 0) { throw 'не удалось создать ветку ci-install-smoke' }
$env:BRAIN_REF = 'ci-install-smoke'

$scriptPath = Join-Path $repo 'install.ps1'
$bytes = [System.IO.File]::ReadAllBytes($scriptPath)
if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
    throw 'install.ps1 начинается с UTF-8 BOM: irm|iex сломает первую строку'
}
$text = [System.Text.Encoding]::UTF8.GetString($bytes)
if ($text.Length -gt 0 -and [int][char]$text[0] -eq 0xFEFF) {
    throw 'в тексте сценария осталась метка BOM'
}

Invoke-Expression $text

function Invoke-BrainHelp([string]$cmd) {
    $saved = $env:PYTHONIOENCODING
    $env:PYTHONIOENCODING = 'utf-8'
    try {
        & $cmd --help | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "brain --help завершился с кодом $LASTEXITCODE ($cmd)" }
    } finally {
        if ($null -eq $saved) { Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue }
        else { $env:PYTHONIOENCODING = $saved }
    }
}

$brain = Join-Path $env:BRAIN_BIN_DIR 'brain.cmd'
Invoke-BrainHelp $brain
$direct = Join-Path $env:BRAIN_HOME 'brain.cmd'
Invoke-BrainHelp $direct

$runner = [System.IO.File]::ReadAllText((Join-Path $env:BRAIN_BIN_DIR 'brain-run.ps1'))
if ($runner -notlike "*$person*") { throw "лаунчер потерял путь профиля: $runner" }

$venv = Join-Path $env:BRAIN_HOME '.venv'
Remove-Item -LiteralPath (Join-Path $venv 'Scripts\python.exe') -Force
Invoke-Expression $text
Invoke-BrainHelp $brain

$lnk = Join-Path $env:TEMP 'brain-encoding.lnk'
$wsh = New-Object -ComObject WScript.Shell
$shortcut = $wsh.CreateShortcut($lnk)
$pyw = Join-Path $env:BRAIN_HOME '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pyw)) { throw "нет pythonw.exe в $pyw" }
# WScript.Shell пишет путь в системной ANSI. На русской Windows это cp1251, кириллица
# помещается. На раннере CI страница 1252, и COM отвечает ArgumentException. Установщик
# такой сбой ярлыка глотает и не срывает установку.
try {
    $shortcut.TargetPath = $pyw
    $shortcut.WorkingDirectory = $env:BRAIN_HOME
    $shortcut.Arguments = '-c "print(1)"'
    $shortcut.Save()
    $back = $wsh.CreateShortcut($lnk)
    $resolved = (Get-Item -LiteralPath $back.TargetPath).FullName
    if ($resolved -notlike "*$name*") { throw "ярлык потерял путь: $resolved (как записано: $($back.TargetPath))" }
    Write-Host "ярлык сохранил путь"
} catch [System.ArgumentException] {
    Write-Host "ярлык на этой кодовой странице ANSI не записался; на cp1251 установка его создаёт"
}

$xmlPath = Join-Path $env:TEMP 'brain-task.xml'
$snippet = @'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from brain.autostart import render_task_xml
xml = render_task_xml(Path(sys.argv[1]))
open(sys.argv[2], 'w', encoding='utf-8').write(xml)
'@
$installed = Join-Path $env:BRAIN_HOME '.venv\Scripts\python.exe'
& $installed -c $snippet $env:BRAIN_HOME $xmlPath
if ($LASTEXITCODE -ne 0) { throw 'не собрался XML задачи планировщика' }
$xml = [System.IO.File]::ReadAllText($xmlPath)
if ($xml -notlike "*$name*") { throw 'XML задачи потерял путь профиля' }
if ($xml -notmatch 'pythonw\.exe') { throw 'в задаче нет pythonw.exe' }

Write-Host "install.ps1: iex, cp866, путь с пробелом и кириллицей — ок"
