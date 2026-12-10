# Установка второго мозга на Windows одной командой.
# Политика выполнения сценариев этому не мешает: команда не запускает файл, а исполняет текст.
#   irm https://raw.githubusercontent.com/zimadamoroz/modern-second-brain/main/install.ps1 | iex
# Если сохранил файл и PowerShell пишет, что выполнение сценариев отключено:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
# BRAIN_HOME — куда ставить (%USERPROFILE%\brain). BRAIN_REF — ветка (main).
# BRAIN_NO_SETUP=1 — без ярлыков и браузера, для проверки. Права администратора не нужны.
$ErrorActionPreference = 'Stop'

function Install-Brain {
    if ($env:OS -ne 'Windows_NT') {
        throw 'install.ps1 — для Windows. На macOS выполни install.sh из того же репозитория.'
    }

    $Repo = if ($env:BRAIN_REPO) { $env:BRAIN_REPO } else { 'https://github.com/zimadamoroz/modern-second-brain.git' }
    $Ref = if ($env:BRAIN_REF) { $env:BRAIN_REF } else { 'main' }
    $Target = if ($env:BRAIN_HOME) { $env:BRAIN_HOME } else { Join-Path $env:USERPROFILE 'brain' }
    $BinDir = if ($env:BRAIN_BIN_DIR) { $env:BRAIN_BIN_DIR } else { Join-Path $env:USERPROFILE '.local\bin' }

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw "Нужен git. Поставь его и открой новое окно PowerShell: winget install Git.Git"
    }

    $python = Find-BrainPython
    if (-not $python) {
        throw @"
Нужен Python 3.9 или новее.
Поставь с python.org (галочка Add python.exe to PATH) или так:
  winget install Python.Python.3.12
Потом открой новое окно PowerShell и запусти установку снова.
"@
    }

    $marker = Join-Path $Target 'brain\cli.py'
    $gitDir = Join-Path $Target '.git'
    if ((Test-Path $gitDir) -and (Test-Path $marker)) {
        Write-Host "Обновляю $Target"
        & git -C $Target pull --ff-only --quiet
        if ($LASTEXITCODE -ne 0) {
            throw 'Не обновилось: в папке есть свои правки или ветка разошлась. Данные не тронуты.'
        }
    } elseif (Test-Path $Target) {
        throw "$Target уже есть и это не второй мозг. Выбери другую папку: `$env:BRAIN_HOME = Join-Path `$env:USERPROFILE 'другая-папка'"
    } else {
        Write-Host "Скачиваю в $Target"
        $parent = Split-Path $Target -Parent
        if ($parent -and -not (Test-Path $parent)) {
            New-Item -ItemType Directory -Force -Path $parent | Out-Null
        }
        & git clone --quiet --depth 1 --branch $Ref $Repo $Target
        if ($LASTEXITCODE -ne 0) {
            throw "Не получилось скачать репозиторий ($Repo, ветка $Ref)."
        }
    }

    $venv = Join-Path $Target '.venv'
    $venvPy = Join-Path $venv 'Scripts\python.exe'
    if (-not (Test-Path $venvPy)) {
        Write-Host 'Создаю виртуальное окружение'
        & $python -m venv $venv
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPy)) {
            throw 'Не получилось создать виртуальное окружение Python.'
        }
    }

    if (-not (Test-Path $BinDir)) {
        New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    }
    $brainCmd = Join-Path $BinDir 'brain.cmd'
    $launcher = @"
@echo off
"$venvPy" -c "import sys; sys.path.insert(0, sys.argv.pop(1)); from brain.cli import main; raise SystemExit(main())" "$Target" %*
"@
    Set-Content -Path $brainCmd -Value $launcher -Encoding ascii

    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (-not $userPath) { $userPath = '' }
    $already = $false
    foreach ($part in ($userPath -split ';')) {
        if ($part.TrimEnd('\') -eq $BinDir.TrimEnd('\')) { $already = $true }
    }
    if (-not $already) {
        $updated = if ($userPath) { "$BinDir;$userPath" } else { $BinDir }
        [Environment]::SetEnvironmentVariable('Path', $updated, 'User')
        Write-Host "Добавил $BinDir в PATH пользователя. В уже открытых окнах команда brain появится после нового терминала."
    }
    if ($env:Path -notlike "*${BinDir}*") {
        $env:Path = "$BinDir;$env:Path"
    }

    if (-not (Get-Command gh -ErrorAction SilentlyContinue)) {
        Write-Host 'gh не найден — источник GitHub заработает после: winget install GitHub.cli, затем gh auth login'
    }

    Write-Host "Установлено: $Target"
    if ($env:BRAIN_NO_SETUP) {
        Write-Host "Дальше: brain serve --open — откроет настройку в браузере"
        & $brainCmd --help | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Команда brain не запустилась.' }
        return
    }

    $code = 'import sys; sys.path.insert(0, sys.argv.pop(1)); from brain.cli import main; raise SystemExit(main())'
    $start = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Второй мозг.lnk'
    $desktop = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Второй мозг.lnk'
    foreach ($link in @($start, $desktop)) {
        try {
            $wsh = New-Object -ComObject WScript.Shell
            $shortcut = $wsh.CreateShortcut($link)
            $shortcut.TargetPath = $venvPy
            $shortcut.Arguments = "-c `"$code`" `"$Target`" serve --open"
            $shortcut.WorkingDirectory = $Target
            $shortcut.WindowStyle = 7
            $shortcut.Description = 'Второй мозг'
            $shortcut.Save()
        } catch {
            Write-Host "Ярлык не создался ($link). Панель открывается командой: brain serve --open"
        }
    }
    if (Test-Path $start) {
        Start-Process -FilePath $start
        Write-Host 'Открываю настройку в браузере. Если не открылась: brain serve --open'
        Write-Host 'Окно консоли свёрнуто в панели задач: Ctrl+C в нём останавливает панель. Фоновая синхронизация от него не зависит.'
    } else {
        Start-Process -FilePath $venvPy -ArgumentList "-c `"$code`" `"$Target`" serve --open" -WorkingDirectory $Target -WindowStyle Minimized
        Write-Host 'Открываю настройку в браузере. Если не открылась: brain serve --open'
    }
}

function Find-BrainPython {
    $code = 'import sys; print(sys.executable); raise SystemExit(0 if sys.version_info[:2] >= (3, 9) else 1)'
    $tries = @(
        @{ Name = 'py'; Args = @('-3') },
        @{ Name = 'python'; Args = @() },
        @{ Name = 'python3'; Args = @() }
    )
    foreach ($try in $tries) {
        if (-not (Get-Command $try.Name -ErrorAction SilentlyContinue)) { continue }
        $previous = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $out = & $try.Name @($try.Args + @('-c', $code)) 2>$null
        $codeExit = $LASTEXITCODE
        $ErrorActionPreference = $previous
        if ($codeExit -eq 0 -and $out) {
            return "$out".Trim()
        }
    }
    return $null
}

Install-Brain
