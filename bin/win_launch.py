"""Запуск brain без окна консоли: журнал в файл, затем команда.

Планировщик заданий вызывает pythonw.exe с аргументами: корень, журнал, команда…
Окно не создаётся, stdout у pythonw пустой — поэтому журнал открываем сами.
"""
from __future__ import annotations

import sys
from pathlib import Path


def main(argv: list) -> int:
    if len(argv) < 3:
        print("нужны аргументы: корень журнал команда…", file=sys.stderr)
        return 2
    root, log_path, *rest = argv
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    log = open(path, "a", encoding="utf-8", buffering=1)
    sys.stdout = log
    sys.stderr = log
    sys.path.insert(0, root)
    from brain.cli import main as brain_main
    return brain_main(rest)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as exc:  # журнал ещё может быть не открыт — пишем и туда, и в запасной stderr
        print(f"не запустилось: {exc}", file=sys.__stderr__)
        raise SystemExit(1) from None
