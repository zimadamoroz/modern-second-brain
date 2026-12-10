"""Отличия ОС в одном месте: macOS остаётся как был, Windows — свои секреты, процессы и права.

Модуль не импортирует config наверху, чтобы config мог звать restrict без цикла.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_RESTRICTED: set = set()


def windows() -> bool:
    return sys.platform == "win32"


def restrict_fd(fd: int) -> None:
    """Права 0600 у ещё открытого файла. На Windows у дескриптора такого нет — restrict() после записи."""
    if not windows():
        os.fchmod(fd, 0o600)


def restrict(path: Path) -> None:
    """Только текущий пользователь. На Windows — один раз за процесс: icacls на каждый запрос панели дорогой."""
    path = Path(path)
    if not windows():
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return
    key = str(path)
    if key in _RESTRICTED:
        return
    user = _windows_user()
    if not user:
        return
    try:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(F)"],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    _RESTRICTED.add(key)


def _windows_user() -> str:
    cached = getattr(_windows_user, "value", None)
    if cached is not None:
        return cached
    user = ""
    try:
        out = subprocess.run(["whoami"], capture_output=True, text=True, timeout=10)
        if out.returncode == 0:
            user = out.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        user = ""
    if not user:
        user = os.environ.get("USERNAME") or ""
    _windows_user.value = user  # type: ignore[attr-defined]
    return user


def is_private(path: Path) -> bool:
    """То, что проверяют тесты: на Unix режим 0600, на Windows файл есть (ACL ставит restrict)."""
    path = Path(path)
    if not path.is_file():
        return False
    if windows():
        return True
    return (path.stat().st_mode & 0o777) == 0o600


def open_browser(url: str) -> None:
    """Открыть ссылку. На macOS и Linux — /usr/bin/open, как раньше (тесты на это смотрят)."""
    try:
        if windows():
            os.startfile(url)  # type: ignore[attr-defined]
        else:
            subprocess.run(["/usr/bin/open", url], check=False)
    except OSError:
        pass


def python_executable(windowed: bool = False) -> str:
    """Интерпретатор этой установки. windowed — pythonw, чтобы планировщик не мигал консолью."""
    from . import config

    name = "pythonw.exe" if windowed else "python.exe"
    venv = config.ROOT / ".venv" / "Scripts" / name
    if venv.is_file():
        return str(venv)
    exe = Path(sys.executable)
    if windowed and exe.name.lower() == "python.exe":
        sibling = exe.with_name("pythonw.exe")
        if sibling.is_file():
            return str(sibling)
    return str(exe)


def launch_argv(extra: list) -> list:
    """Как запустить brain этой установки без shell. На macOS — bin/brain, на Windows — python -c."""
    from . import config

    if not windows():
        return [str(config.ROOT / "bin" / "brain"), *extra]
    code = "import sys; sys.path.insert(0, sys.argv.pop(1)); from brain.cli import main; raise SystemExit(main())"
    return [python_executable(False), "-c", code, str(config.ROOT), *extra]


def quote_argv(argv: list) -> str:
    """Строка команды для человека: POSIX-кавычки на Unix, правила cmd на Windows."""
    if windows():
        return subprocess.list2cmdline([str(a) for a in argv])
    import shlex
    return " ".join(shlex.quote(str(a)) for a in argv)


def same_path(left: Path, right: Path) -> bool:
    if windows():
        return str(left).casefold() == str(right).casefold()
    return left == right
