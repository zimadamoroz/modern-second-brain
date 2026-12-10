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


class Popen(_Popen):  # noqa: N801 — подмена класса, asyncio от него наследуется
    def __init__(self, *args, **kwargs):
        kwargs["creationflags"] = int(kwargs.get("creationflags") or 0) | _NO_WINDOW
        super().__init__(*args, **kwargs)


subprocess.Popen = Popen

import unittest  # noqa: E402

raise SystemExit(unittest.main(module=None, argv=[sys.argv[0], "discover", "-s", "tests"]))
