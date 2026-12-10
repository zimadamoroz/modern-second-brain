"""Отличия ОС в одном месте: macOS остаётся как был, Windows — свои секреты, процессы и права.

Модуль не импортирует config наверху, чтобы config мог звать restrict без цикла.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def windows() -> bool:
    return sys.platform == "win32"


def restrict_fd(fd: int) -> None:
    """Права 0600 у ещё открытого файла. На Windows у дескриптора такого нет — restrict() после записи."""
    if not windows():
        os.fchmod(fd, 0o600)


def restrict(path: Path) -> None:
    """Права 0600. На Windows chmod только снимает атрибут «только чтение» (бит записи в 0600 есть),
    файл и так лежит в профиле пользователя. icacls отсюда не зовём: на раннере GitHub дочерний
    консольный процесс роняет интерпретатор с KeyboardInterrupt."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def is_private(path: Path) -> bool:
    """То, что проверяют тесты: на Unix режим 0600. На Windows биты режима не те, файл просто есть."""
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
