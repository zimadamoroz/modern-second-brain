"""Прогон тестов на Windows CI.

Раннер GitHub при старте консольной программы (zstd, bash) шлёт python CTRL_C,
и unittest обрывается на KeyboardInterrupt. Дочерние процессы создаём без консоли.
Локально этот файл не нужен: обычный `python -m unittest discover -s tests`.
"""
from __future__ import annotations

import signal
import subprocess
import sys

# Раннер присылает CTRL_C в группу процесса, когда тест открывает сокет или
# запускает программу. Без этого unittest падает на KeyboardInterrupt.
signal.signal(signal.SIGINT, signal.SIG_IGN)
if hasattr(signal, "SIGBREAK"):
    signal.signal(signal.SIGBREAK, signal.SIG_IGN)

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_Popen = subprocess.Popen


def Popen(*args, **kwargs):  # noqa: N802
    kwargs["creationflags"] = kwargs.get("creationflags", 0) | _NO_WINDOW
    return _Popen(*args, **kwargs)


subprocess.Popen = Popen  # type: ignore[misc]

import unittest  # noqa: E402

raise SystemExit(unittest.main(module=None, argv=[sys.argv[0], "discover", "-s", "tests"]))
