"""Фоновая синхронизация: brain sync каждые 15 минут.

macOS — агент launchd. Windows — задача планировщика текущего пользователя (без прав администратора
и без окна консоли). Plist и XML собираются здесь с путями этой установки, поэтому в репозитории нет
файла с чужими путями. Для обеих ОС одни и те же enable / disable / enabled / status / kick_command.
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from . import config

LABEL = "local.brain.sync"
LEGACY_LABELS = ("com.vladilen.brain-sync",)  # метка ранних версий: снимаем при включении
LAUNCHCTL = "/bin/launchctl"
AGENTS = Path.home() / "Library" / "LaunchAgents"
BOOTSTRAP_TRIES = 3
RETRY_DELAY = 1.0  # секунд между попытками; тесты ставят 0
LOG = Path.home() / "Library" / "Logs" / "brain-sync.log"
# "" — по ОС. Тесты ставят launchd или schtasks, не трогая настоящий планировщик.
BACKEND = ""


def backend() -> str:
    if BACKEND in ("launchd", "schtasks"):
        return BACKEND
    # Подменённый LAUNCHCTL — тесты plist, даже если их когда-нибудь запустят не на macOS.
    if sys.platform == "win32" and LAUNCHCTL == "/bin/launchctl":
        return "schtasks"
    return "launchd"


def _uid() -> int:
    getuid = getattr(os, "getuid", None)
    return int(getuid()) if getuid else 0


def plist_path(label: str = LABEL) -> Path:
    return Path(AGENTS) / f"{label}.plist"


def _task_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "brain"


def log_file() -> Path:
    if backend() == "schtasks":
        return _task_dir() / "brain-sync.log"
    return Path(LOG)


def render(root: Path = config.ROOT, log: Optional[Path] = None) -> bytes:
    """По часам (:00, :15, :30, :45): StartInterval с ProcessType Background macOS откладывала на десятки
    минут. Если Mac спал, пропущенный запуск выполнится при пробуждении."""
    log = str(log or LOG)
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [str(Path(root) / "bin" / "brain"), "sync"],
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},  # иначе журнал пуст до конца прогона
        "StartCalendarInterval": [{"Minute": minute} for minute in (0, 15, 30, 45)],
        "LowPriorityIO": True,
        "Nice": 10,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    })


def _xml(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def render_task_xml(root: Path = config.ROOT, log: Optional[Path] = None) -> str:
    """Задача текущего пользователя: каждые 15 минут, без окна, второй запуск не стартует, пока идёт первый.

    StartWhenAvailable — пропущенное за время сна выполнится при пробуждении, как launchd.
    LeastPrivilege — без повышения прав. pythonw и win_launch.py не создают консоль.
    """
    from .platform import python_executable

    root = Path(root)
    log_path = Path(log or log_file())
    command = python_executable(windowed=True)
    script = root / "bin" / "win_launch.py"
    arguments = subprocess.list2cmdline([str(script), str(root), str(log_path), "sync"])
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Второй мозг: синхронизация каждые 15 минут</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2020-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
      <Repetition>
        <Interval>PT15M</Interval>
        <Duration>P1D</Duration>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT12H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions>
    <Exec>
      <Command>{_xml(command)}</Command>
      <Arguments>{_xml(arguments)}</Arguments>
      <WorkingDirectory>{_xml(str(root))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def kick_command() -> list:
    """Та же задача, что включает автозапуск: планировщик не запустит вторую копию."""
    if backend() == "schtasks":
        return ["schtasks", "/Run", "/TN", LABEL]
    return [LAUNCHCTL, "kickstart", f"gui/{_uid()}/{LABEL}"]


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([LAUNCHCTL, *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"launchctl недоступен ({exc})") from None


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["schtasks", *args], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"планировщик заданий недоступен ({exc})") from None


def _domain() -> str:
    return f"gui/{_uid()}"


def _unload(label: str) -> None:
    _launchctl("bootout", f"{_domain()}/{label}")  # не загружен — тоже нормально
    if plist_path(label).exists():
        plist_path(label).unlink()


def _log_text() -> str:
    path = str(log_file())
    home = str(Path.home())
    if os.name == "nt":
        if path.casefold().startswith(home.casefold()):
            return "~" + path[len(home):]
        return path
    return "~" + path[len(home):] if path.startswith(home) else path


def _enable_windows(root: Path) -> str:
    folder = _task_dir()
    folder.mkdir(parents=True, exist_ok=True)
    log_file().parent.mkdir(parents=True, exist_ok=True)
    xml_path = folder / f"{LABEL}.xml"
    xml_path.write_bytes(render_task_xml(root).encode("utf-16"))
    out = _schtasks("/Create", "/TN", LABEL, "/XML", str(xml_path), "/F")
    if out.returncode != 0:
        reason = (out.stderr or out.stdout).strip() or f"код {out.returncode}"
        raise RuntimeError(f"{reason}; попробуй позже: brain autostart on")
    return f"синхронизация каждые 15 минут, журнал: {_log_text()}"


def _enable_launchd(root: Path) -> str:
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    Path(LOG).parent.mkdir(parents=True, exist_ok=True)
    _launchctl("bootout", f"{_domain()}/{LABEL}")  # перезапуск с новым plist
    path.write_bytes(render(root))
    # bootstrap сразу после bootout иногда отвечает «Bootstrap failed: 5» — launchd ещё выгружает задачу.
    for attempt in range(BOOTSTRAP_TRIES):
        out = _launchctl("bootstrap", _domain(), str(path))
        if out.returncode == 0:
            break
        if attempt + 1 < BOOTSTRAP_TRIES:
            time.sleep(RETRY_DELAY)
    else:
        path.unlink(missing_ok=True)  # иначе при следующем входе загрузится вместе с прежним агентом: две синхронизации
        reason = out.stderr.strip() or f"код {out.returncode}"
        raise RuntimeError(f"{reason}; попробуй позже: brain autostart on")
    for label in LEGACY_LABELS:  # прежнюю метку снимаем, только когда новая встала
        _unload(label)
    return f"синхронизация каждые 15 минут, журнал: {_log_text()}"


def enable(root: Path = config.ROOT) -> str:
    if backend() == "schtasks":
        return _enable_windows(root)
    return _enable_launchd(root)


def _disable_windows() -> None:
    _schtasks("/Delete", "/TN", LABEL, "/F")  # нет задачи — тоже нормально
    xml_path = _task_dir() / f"{LABEL}.xml"
    if xml_path.exists():
        xml_path.unlink()


def disable() -> str:
    if backend() == "schtasks":
        _disable_windows()
    else:
        _unload(LABEL)
    return "автозапуск выключен"


def _enabled_windows() -> bool:
    out = _schtasks("/Query", "/TN", LABEL, "/FO", "LIST")
    if out.returncode != 0:
        return False
    text = out.stdout or ""
    # Отключённая задача всё равно находится запросом. Русская и английская Windows.
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        if key.strip().lower() in ("status", "состояние") and value.strip().lower() in ("disabled", "отключено"):
            return False
    return True


def enabled() -> bool:
    if backend() == "schtasks":
        return _enabled_windows()
    return _launchctl("print", f"{_domain()}/{LABEL}").returncode == 0


def status() -> str:
    if enabled():
        return f"автозапуск включён: каждые 15 минут, журнал: {_log_text()}"
    return "автозапуск выключен"
