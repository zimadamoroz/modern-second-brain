# Установка второго мозга на Windows одной командой.
# Политика выполнения сценариев этому не мешает: команда не запускает файл, а исполняет текст.
#   irm https://raw.githubusercontent.com/zimadamoroz/modern-second-brain/main/install.ps1 | iex
# Если сохранил файл и PowerShell пишет, что выполнение сценариев отключено:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
# BRAIN_HOME — куда ставить (%USERPROFILE%\brain). BRAIN_REF — ветка (main).
# BRAIN_NO_SETUP=1 — без ярлыков и браузера, для проверки. Права администратора не нужны.
# Файл без BOM: в Windows PowerShell 5.1 метка UTF-8 прилипает к первому слову и irm|iex падает.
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
    $venvPy = Join-Path $Target '.venv\Scripts\python.exe'
    if ((Test-Path -LiteralPath $gitDir) -and (Test-Path -LiteralPath $marker)) {
        Write-Host "Обновляю $Target"
        & git -C $Target pull --ff-only --quiet
        if ($LASTEXITCODE -ne 0) {
            # Оборовавшаяся установка (код уже есть, окружения нет) должна доделываться без сети.
            if (Test-Path -LiteralPath $venvPy) {
                throw 'Не обновилось: в папке есть свои правки или ветка разошлась. Данные не тронуты.'
            }
            Write-Host 'Код не обновился. Доделываю установку на уже скачанной копии.'
        }
    } elseif (Test-Path -LiteralPath $marker) {
        Write-Host "Использую уже скачанную копию $Target"
    } elseif (Test-Path -LiteralPath $Target) {
        $items = @(Get-ChildItem -Force -LiteralPath $Target -ErrorAction SilentlyContinue)
        $foreign = @($items | Where-Object { $_.Name -ne '.git' })
        if ($foreign.Count -gt 0) {
            throw "$Target уже есть и это не второй мозг. Выбери другую папку: `$env:BRAIN_HOME = Join-Path `$env:USERPROFILE 'другая-папка'"
        }
        Write-Host "Убираю оборванную копию $Target"
        Remove-Item -LiteralPath $Target -Recurse -Force
    }
    if (-not (Test-Path -LiteralPath $marker)) {
        Write-Host "Скачиваю в $Target"
        $parent = Split-Path $Target -Parent
        if ($parent -and -not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Force -Path $parent | Out-Null
        }
        & git clone --quiet --depth 1 --branch $Ref $Repo $Target
        if ($LASTEXITCODE -ne 0) {
            throw "Не получилось скачать репозиторий ($Repo, ветка $Ref)."
        }
    }

    $venv = Join-Path $Target '.venv'
    if (-not (Test-Path -LiteralPath $venvPy)) {
        if (Test-Path -LiteralPath $venv) {
            Remove-Item -LiteralPath $venv -Recurse -Force
        }
        Write-Host 'Создаю виртуальное окружение'
        & $python -m venv $venv
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $venvPy)) {
            throw 'Не получилось создать виртуальное окружение Python.'
        }
    }

    Install-BrainCommand $Target $BinDir

    Write-Host "Установлено: $Target"
    if ($env:BRAIN_NO_SETUP) {
        Write-Host "Дальше: brain serve --open — откроет настройку в браузере"
        $brainCmd = Join-Path $BinDir 'brain.cmd'
        # Справка по-русски. В перенаправленный stdout Python иначе пишет в ANSI и падает,
        # если в этой кодировке нет кириллицы. На консоль пользователя это не влияет.
        $savedIo = $env:PYTHONIOENCODING
        $env:PYTHONIOENCODING = 'utf-8'
        try {
            & $brainCmd --help | Out-Null
            if ($LASTEXITCODE -ne 0) { throw 'Команда brain не запустилась.' }
        } finally {
            if ($null -eq $savedIo) { Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue }
            else { $env:PYTHONIOENCODING = $savedIo }
        }
        return
    }

    $pyw = Join-Path $Target '.venv\Scripts\pythonw.exe'
    $exe = if (Test-Path -LiteralPath $pyw) { $pyw } else { $venvPy }
    $code = 'import sys; sys.path.insert(0, sys.argv.pop(1)); from brain.cli import main; raise SystemExit(main())'
    $argLine = '-c "{0}" "{1}" serve --open' -f $code, ($Target.Replace('"', '\"'))
    $start = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Второй мозг.lnk'
    $desktop = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Второй мозг.lnk'
    foreach ($link in @($start, $desktop)) {
        try {
            $folder = Split-Path -Parent $link
            if ($folder -and -not (Test-Path -LiteralPath $folder)) {
                New-Item -ItemType Directory -Force -Path $folder | Out-Null
            }
            $wsh = New-Object -ComObject WScript.Shell
            $shortcut = $wsh.CreateShortcut($link)
            $shortcut.TargetPath = $exe
            $shortcut.Arguments = $argLine
            $shortcut.WorkingDirectory = $Target
            $shortcut.WindowStyle = 7
            $shortcut.Description = 'Второй мозг'
            $shortcut.Save()
        } catch {
            Write-Host "Ярлык не создался ($link). Панель открывается командой: brain serve --open"
        }
    }
    if (Test-Path -LiteralPath $start) {
        Start-Process -FilePath $start
        Write-Host 'Открываю настройку в браузере. Если не открылась: brain serve --open'
        Write-Host 'Окно консоли свёрнуто в панели задач: Ctrl+C в нём останавливает панель. Фоновая синхронизация от него не зависит.'
    } else {
        Start-Process -FilePath $exe -ArgumentList $argLine -WorkingDirectory $Target -WindowStyle Minimized
        Write-Host 'Открываю настройку в браузере. Если не открылась: brain serve --open'
    }
}

function Install-BrainCommand {
    param([string]$Target, [string]$BinDir)
    # brain.cmd в каталоге установки — чистый ASCII и %~dp0: cmd не перекодирует путь профиля.
    # Хвостовой слэш %~dp0 нельзя заключать в кавычки (он съедает закрывающую), поэтому "%~dp0.".
    $localCmd = Join-Path $Target 'brain.cmd'
    $localBody = "@echo off`r`n""%~dp0.venv\Scripts\python.exe"" -c ""import sys; sys.path.insert(0, sys.argv.pop(1)); from brain.cli import main; raise SystemExit(main())"" ""%~dp0."" %*`r`nexit /b %ERRORLEVEL%`r`n"
    [System.IO.File]::WriteAllText($localCmd, $localBody, (New-Object System.Text.ASCIIEncoding))

    if (-not (Test-Path -LiteralPath $BinDir)) {
        New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    }
    # Команда из PATH: cmd-заготовка ASCII зовёт brain-run.ps1 (UTF-8 с BOM).
    # PowerShell 5.1 читает такой файл как Unicode и сам запускает python.exe, без кодовой страницы консоли.
    $stub = Join-Path $BinDir 'brain.cmd'
    $stubBody = "@echo off`r`npowershell.exe -NoProfile -ExecutionPolicy Bypass -File ""%~dp0brain-run.ps1"" %*`r`nexit /b %ERRORLEVEL%`r`n"
    [System.IO.File]::WriteAllText($stub, $stubBody, (New-Object System.Text.ASCIIEncoding))

    $quoted = $Target.Replace("'", "''")
    $runner = @(
        '$ErrorActionPreference = ''Stop''',
        ('$root = ''{0}''' -f $quoted),
        '$py = Join-Path $root ''.venv\Scripts\python.exe''',
        '$code = ''import sys; sys.path.insert(0, sys.argv.pop(1)); from brain.cli import main; raise SystemExit(main())''',
        '& $py -c $code $root @args',
        'exit $LASTEXITCODE'
    ) -join "`r`n"
    $ps1 = Join-Path $BinDir 'brain-run.ps1'
    $utf8 = New-Object System.Text.UTF8Encoding $true
    [System.IO.File]::WriteAllText($ps1, ($runner + "`r`n"), $utf8)

    Add-BrainUserPath $BinDir
}

function Add-BrainUserPath {
    param([string]$Dir)
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if (-not $userPath) { $userPath = '' }
    $needle = $Dir.TrimEnd('\').ToLowerInvariant()
    $already = $false
    foreach ($part in ($userPath -split ';')) {
        if ($part.TrimEnd('\').ToLowerInvariant() -eq $needle) { $already = $true }
    }
    if (-not $already) {
        $updated = if ($userPath) { "$Dir;$userPath" } else { $Dir }
        [Environment]::SetEnvironmentVariable('Path', $updated, 'User')
        Write-Host "Добавил $Dir в PATH пользователя. В уже открытых окнах команда brain появится после нового терминала."
    }
    $found = $false
    foreach ($part in ($env:Path -split ';')) {
        if ($part.TrimEnd('\').ToLowerInvariant() -eq $needle) { $found = $true }
    }
    if (-not $found) {
        $env:Path = "$Dir;$env:Path"
    }
}

function Find-BrainPython {
    # Нельзя читать sys.executable из stdout. На русской Windows Python в пайпе пишет cp1251,
    # а PowerShell 5.1 читает OEM (cp866): «Алексей» превращается в «└ыхъёхщ».
    # Интерпретатор сам пишет путь в файл UTF-8, аргумент пути приходит как Unicode.
    # Только одинарные кавычки: PowerShell 5.1, передавая аргумент python.exe, съедает двойные.
    $probe = @'
import sys
dest = sys.argv[1]
ok = sys.version_info[:2] >= (3, 9)
with open(dest, 'w', encoding='utf-8') as fh:
    fh.write(sys.executable if ok else '')
raise SystemExit(0 if ok else 1)
'@
    $tries = @(
        @{ Name = 'py'; Args = @('-3') },
        @{ Name = 'python'; Args = @() },
        @{ Name = 'python3'; Args = @() }
    )
    $tmp = [System.IO.Path]::GetTempFileName()
    try {
        foreach ($try in $tries) {
            if (-not (Get-Command $try.Name -ErrorAction SilentlyContinue)) { continue }
            [System.IO.File]::WriteAllText($tmp, '')
            $previous = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            & $try.Name @($try.Args + @('-c', $probe, $tmp)) 2>$null
            $codeExit = $LASTEXITCODE
            $ErrorActionPreference = $previous
            if ($codeExit -ne 0) { continue }
            $out = [System.IO.File]::ReadAllText($tmp).Trim().TrimStart([char]0xFEFF)
            if ($out -and (Test-Path -LiteralPath $out)) {
                return $out
            }
        }
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
    return $null
}

Install-Brain
