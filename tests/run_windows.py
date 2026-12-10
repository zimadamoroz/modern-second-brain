"""Прогон тестов на Windows CI.

Раннер GitHub при старте консольной программы (zstd, bash) шлёт python CTRL_C,
и unittest обрывается на KeyboardInterrupt. Дочерние процессы создаём без консоли.
Локально этот файл не нужен: обычный `python -m unittest discover -s tests`.
"""
from __future__ import annotations

import subprocess
import sys

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_Popen = subprocess.Popen


def Popen(*args, **kwargs):  # noqa: N802
    kwargs["creationflags"] = kwargs.get("creationflags", 0) | _NO_WINDOW
    return _Popen(*args, **kwargs)


subprocess.Popen = Popen  # type: ignore[misc]

import unittest  # noqa: E402

raise SystemExit(unittest.main(module=None, argv=[sys.argv[0], "discover", "-s", "tests"]))
