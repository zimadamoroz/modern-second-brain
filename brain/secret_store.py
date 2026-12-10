"""Секреты источников: пароли приложений, токены и ключи API.

В config.json их не храним. На macOS — связка ключей через /usr/bin/security, на Windows —
Диспетчер учётных данных (CredWrite, без сторонних пакетов). Коннекторы читают секрет
на каждый прогон, экран «Настройка» записывает. Функции те же.
BRAIN_SECURITY подменяет программу связки ключей в тестах и в сквозном сценарии панели
и отключает диспетчер Windows, чтобы тест не писал в настоящие учётные данные.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from typing import List, Optional

SECURITY = "/usr/bin/security"
TIMEOUT = 20
# GENERIC, сохраняется для этого пользователя между входами в систему. Администратор не нужен.
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168


def _windows_store() -> bool:
    """Настоящий диспетчер Windows. Заданная BRAIN_SECURITY — всегда путь macOS, даже на Windows."""
    if os.environ.get("BRAIN_SECURITY"):
        return False
    return sys.platform == "win32"


def _target(service: str, account: str) -> str:
    return f"{service}:{account}"


def _cmd_quote(value: str) -> str:
    if any(c in value for c in ' \t"'):
        return '"' + value.replace('"', "") + '"'
    return value


def add_command(service: str, account: str) -> str:
    """Ручная команда: она сама спросит секрет, в историю терминала он не попадёт."""
    if _windows_store():
        # cmdkey без /pass спрашивает пароль интерактивно и не пишет его в историю.
        return f"cmdkey /generic:{_cmd_quote(_target(service, account))} /user:{_cmd_quote(account)}"
    return f"security add-generic-password -U -s {shlex.quote(service)} -a {shlex.quote(account)} -w"


def _security() -> str:
    return os.environ.get("BRAIN_SECURITY") or SECURITY


def _run(cmd: List[str], stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"не получилось обратиться к связке ключей ({exc})") from None


def get(service: str, account: str, command: Optional[List[str]] = None) -> str:
    if command is None and _windows_store():
        secret = _win_read(service, account)
        if secret is None:
            raise RuntimeError(f"нет пароля в диспетчере учётных данных — выполни `{add_command(service, account)}`")
        return secret
    out = _run(command or [_security(), "find-generic-password", "-s", service, "-a", account, "-w"])
    secret = out.stdout.rstrip("\n")
    if out.returncode != 0 or not secret:
        raise RuntimeError(f"нет пароля в связке ключей — выполни `{add_command(service, account)}`")
    return secret


def exists(service: str, account: str, command: Optional[List[str]] = None) -> bool:
    """Есть ли запись; сам секрет при этом не читается."""
    if command is None and _windows_store():
        return _win_read(service, account) is not None
    return _run(command or [_security(), "find-generic-password", "-s", service, "-a", account]).returncode == 0


def check_secret(secret: str) -> str:
    """Токены и пароли приложений — ASCII: не-ASCII `security -w` потом отдаёт в hex."""
    secret = (secret or "").strip()
    if not secret:
        raise ValueError("пусто")
    if not secret.isascii() or any(ord(c) < 32 for c in secret):
        raise ValueError("ключи и пароли приложений состоят из латиницы, цифр и знаков, без переносов строк")
    return secret


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def put(service: str, account: str, secret: str, command: Optional[List[str]] = None) -> None:
    """Записать или заменить. На macOS секрет идёт через stdin `security -i`, а не аргументом: его не видно в ps.
    На Windows — CredWrite, тоже без argv, истории и журнала."""
    secret = check_secret(secret)
    if command is None and _windows_store():
        _win_write(service, account, secret)
        return
    line = f"add-generic-password -U -s {_quote(service)} -a {_quote(account)} -w {_quote(secret)}\n"
    out = _run(command or [_security(), "-i"], stdin=line)
    problem = out.stderr.strip()
    for form in (secret, _quote(secret)[1:-1]):  # security может повторить строку и в экранированном виде
        if form:
            problem = problem.replace(form, "***")
    if out.returncode != 0 or problem:
        raise RuntimeError(f"связка ключей не приняла запись ({problem or out.returncode})")


def delete(service: str, account: str) -> None:
    """Убрать запись. Нужно тестам Windows, чтобы не оставлять brain-test в диспетчере."""
    if not _windows_store():
        return
    _win_delete(service, account)


def _decode_blob(blob: bytes) -> str:
    """CredWrite пишет байты как есть. cmdkey кладёт пароль в UTF-16-LE — его тоже читаем."""
    if len(blob) >= 2 and blob[1] == 0:
        try:
            return blob.decode("utf-16-le").rstrip("\x00")
        except UnicodeDecodeError:
            pass
    return blob.decode("utf-8")


def _advapi32():
    import ctypes
    from ctypes import wintypes

    dll = getattr(_advapi32, "dll", None)
    if dll is not None:
        return dll
    dll = ctypes.WinDLL("advapi32", use_last_error=True)

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    dll.CREDENTIAL = CREDENTIAL
    dll.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIAL), wintypes.DWORD]
    dll.CredWriteW.restype = wintypes.BOOL
    dll.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(ctypes.POINTER(CREDENTIAL))]
    dll.CredReadW.restype = wintypes.BOOL
    dll.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    dll.CredDeleteW.restype = wintypes.BOOL
    dll.CredFree.argtypes = [ctypes.c_void_p]
    dll.CredFree.restype = None
    _advapi32.dll = dll  # type: ignore[attr-defined]
    return dll


def _win_write(service: str, account: str, secret: str) -> None:
    import ctypes

    dll = _advapi32()
    blob = secret.encode("utf-8")
    buf = ctypes.create_string_buffer(blob)
    cred = dll.CREDENTIAL()
    cred.Type = _CRED_TYPE_GENERIC
    cred.TargetName = _target(service, account)
    cred.UserName = account
    cred.Comment = "brain"
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    if not dll.CredWriteW(ctypes.byref(cred), 0):
        err = ctypes.get_last_error()
        raise RuntimeError(f"диспетчер учётных данных не принял запись (код {err})")


def _win_read(service: str, account: str) -> Optional[str]:
    """Секрет или None, если записи нет. Другая ошибка — RuntimeError без текста секрета."""
    import ctypes

    dll = _advapi32()
    pcred = ctypes.POINTER(dll.CREDENTIAL)()
    if not dll.CredReadW(_target(service, account), _CRED_TYPE_GENERIC, 0, ctypes.byref(pcred)):
        err = ctypes.get_last_error()
        if err == _ERROR_NOT_FOUND:
            return None
        raise RuntimeError(f"диспетчер учётных данных не ответил (код {err})")
    try:
        cred = pcred.contents
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize) if cred.CredentialBlobSize else b""
        return _decode_blob(blob)
    finally:
        dll.CredFree(pcred)


def _win_delete(service: str, account: str) -> None:
    dll = _advapi32()
    dll.CredDeleteW(_target(service, account), _CRED_TYPE_GENERIC, 0)
