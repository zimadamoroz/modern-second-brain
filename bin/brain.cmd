@echo off
rem brain на Windows: тот же запуск, что bin/brain на macOS. Ищет py -3, затем python.
setlocal
set "DIR=%~dp0.."
where py >nul 2>&1 && (
  py -3 -c "import sys; sys.path.insert(0, sys.argv.pop(1)); from brain.cli import main; raise SystemExit(main())" "%DIR%" %*
  exit /b %ERRORLEVEL%
)
where python >nul 2>&1 && (
  python -c "import sys; sys.path.insert(0, sys.argv.pop(1)); from brain.cli import main; raise SystemExit(main())" "%DIR%" %*
  exit /b %ERRORLEVEL%
)
echo Не найден Python 3.9 или новее. Поставь его с python.org или: winget install Python.Python.3.12 1>&2
exit /b 1
