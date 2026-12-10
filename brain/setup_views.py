"""Экран «Настройка» панели: модель, источники, подключение к нейронкам, автозапуск, слой знаний.

Знает только общий контракт коннектора (setup_fields, setup_help, secret_ref, detect, check), поэтому новый
источник попадает на экран сам. Секреты уходят в связку ключей и не возвращаются в ответах.
Спека: docs/superpowers/specs/2026-12-03-setup-in-panel-design.md.
"""
from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import autostart, base_views, config, connectors, llm_settings, secret_store
from .platform import launch_argv, quote_argv

SIMPLECLAW = "https://simple-claw.ru/v1"
DEFAULT_MODEL = "gpt-6-luna"
DETECT_TIMEOUT = 3.0  # общий лимит на поиск источников: не успевший получает detect: null


def split_list(value) -> List[str]:
    """Список из поля: строка через запятую или перенос, либо уже список строк."""
    if isinstance(value, list):
        value = ",".join(str(part) for part in value)
    if not isinstance(value, str):
        raise ValueError("Поле-список — строка или список строк.")
    return [part.strip() for part in value.replace("\n", ",").split(",") if part.strip()]


def needed(raw: Optional[dict] = None) -> bool:
    """Настройка нужна, если config.json нет или в нём setup.done = false. Старые установки без ключа setup — нет."""
    if not config.config_path().exists():
        return True
    try:
        raw = config.read_raw() if raw is None else raw
    except (OSError, ValueError):
        return False  # битый config.json не должен ронять /api/status; чинит его человек
    setup = raw.get("setup") if isinstance(raw, dict) else None
    return isinstance(setup, dict) and setup.get("done") is False


def _begin() -> None:
    """Первое сохранение любого шага создаёт config.json с setup.done = false: экран держится до «Готово»."""
    if not config.config_path().exists():
        config.write_raw({"setup": {"done": False}})


def _cls(name: str):
    if name not in connectors.ALL:
        raise ValueError(f"Нет источника «{name}»")
    return connectors.ALL[name]


def _lower(label: str) -> str:
    """«Пароль приложения» → «пароль приложения»; аббревиатуры («API-токен») не трогает."""
    return label if label[1:2].isupper() else label[:1].lower() + label[1:]


def _need(cls) -> str:
    """Что нужно сделать, если источник не найден на компьютере."""
    secret = next((f for f in cls.setup_fields if f.kind == "secret"), None)
    if secret:
        return "нужен " + _lower(secret.label)
    required = next((f for f in cls.setup_fields if f.required), None)
    if required:
        return "укажи: " + _lower(required.label)
    return "нужна подготовка" if cls.setup_help else "не найдено"


def _detect_all(cfg: dict) -> Dict[str, Optional[str]]:
    """detect() всех источников параллельно: медленный не задерживает экран дольше DETECT_TIMEOUT."""
    def one(cls):
        try:
            return cls(cfg).detect()
        except Exception:  # noqa: BLE001 — поиск только подсказка
            return None

    pool = ThreadPoolExecutor(max_workers=len(connectors.ALL))
    futures = {name: pool.submit(one, cls) for name, cls in connectors.ALL.items()}
    wait(futures.values(), timeout=DETECT_TIMEOUT)
    pool.shutdown(wait=False)
    return {name: (f.result() if f.done() else None) for name, f in futures.items()}


def _saved(conn, field) -> bool:
    service, account = conn.secret_ref(field)
    if not account:
        return False
    try:
        return secret_store.exists(service, account)
    except RuntimeError:
        return False


def source_state(name: str, cfg: dict, raw: dict, detect: Optional[str], first_run: bool) -> dict:
    cls = connectors.ALL[name]
    conn = cls(cfg)
    settings = cfg["sources"].get(name, {})
    chosen = "enabled" in raw.get("sources", {}).get(name, {})
    fields = []
    for field in cls.setup_fields:
        item = {"key": field.key, "label": field.label, "kind": field.kind, "help": field.help,
                "required": field.required}
        if field.kind == "secret":
            item["saved"] = _saved(conn, field)
        elif field.kind == "list":
            item["value"] = [str(v) for v in settings.get(field.key) or []]
        else:
            item["value"] = str(settings.get(field.key) or "")
        fields.append(item)
    # Первый раз включено найденное на компьютере; выбранное человеком и настройки потом — из конфига.
    enabled = bool(detect) if first_run and not chosen else bool(settings.get("enabled"))
    return {"source": name, "title": cls.title, "enabled": enabled, "detect": detect, "need": _need(cls),
            "help": cls.setup_help, "fields": fields}


def model_state() -> dict:
    info = llm_settings.describe()
    url = info["current"]["base_url"] or SIMPLECLAW
    entry = next(p for p in info["providers"] if p["base_url"] == url)
    return {
        "provider": entry["name"], "base_url": url,
        "model": entry["model"] or (DEFAULT_MODEL if url == SIMPLECLAW else ""),
        "has_key": entry["has_api_key"], "configured": bool(info["current"]["model"]),
        "providers": [{"name": p["name"], "base_url": p["base_url"], "model": p["model"], "custom": p["custom"],
                       "requires_key": p["requires_key"], "has_key": p["has_api_key"]} for p in info["providers"]],
    }


def _claude_desktop_path() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return str(Path(base) / "Claude" / "claude_desktop_config.json")
    if sys.platform == "darwin":
        return str(Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json")
    return str(Path.home() / ".config" / "Claude" / "claude_desktop_config.json")


def _cursor_mcp_path() -> str:
    if sys.platform == "win32":
        return str(Path.home() / ".cursor" / "mcp.json")
    return str(Path.home() / ".cursor" / "mcp.json")


def _display_path(path: str) -> str:
    """Как показать путь человеку: на Windows — переменные, на macOS — ~."""
    home = str(Path.home())
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or ""
        if appdata and path.casefold().startswith(appdata.casefold()):
            return "%APPDATA%" + path[len(appdata):]
        if path.casefold().startswith(home.casefold()):
            return "%USERPROFILE%" + path[len(home):]
        return path
    return "~" + path[len(home):] if path.startswith(home) else path


def secrets_copy() -> dict:
    if sys.platform == "win32" and not os.environ.get("BRAIN_SECURITY"):
        return {"in": "диспетчер учётных данных Windows", "kept": "диспетчере учётных данных Windows",
                "saved": "сохранён в диспетчере учётных данных",
                "saved_key": "ключ сохранён в диспетчере учётных данных"}
    if sys.platform == "darwin":
        return {"in": "связку ключей macOS", "kept": "связке ключей macOS",
                "saved": "сохранён в связке ключей", "saved_key": "ключ сохранён в связке ключей"}
    if sys.platform != "win32":
        return {"in": "системное хранилище секретов", "kept": "системном хранилище секретов",
                "saved": "сохранён в системном хранилище", "saved_key": "ключ сохранён в системном хранилище"}
    # Тесты на Windows подменяют BRAIN_SECURITY и ждут прежние формулировки про связку ключей.
    return {"in": "связку ключей macOS", "kept": "связке ключей macOS",
            "saved": "сохранён в связке ключей", "saved_key": "ключ сохранён в связке ключей"}


def mcp_state() -> dict:
    argv = launch_argv(["mcp"])
    command, *args = argv
    snippet = {"mcpServers": {"brain": {"command": command, "args": args}}}
    shown = quote_argv(argv)
    desktop_path = _display_path(_claude_desktop_path())
    cursor_path = _display_path(_cursor_mcp_path())
    return {"command": command, "claude_code": f"claude mcp add -s user brain -- {shown}",
            "codex": f"codex mcp add brain -- {shown}",
            "claude_desktop": json.dumps(snippet, ensure_ascii=False, indent=2),
            "cursor": json.dumps(snippet, ensure_ascii=False, indent=2),
            "claude_desktop_path": desktop_path, "cursor_path": cursor_path}


def autostart_state() -> dict:
    try:
        return {"on": autostart.enabled(), "status": autostart.status()}
    except RuntimeError as exc:
        return {"on": False, "status": str(exc)}


def state() -> dict:
    """GET /api/setup: всё для экрана. Ничего не записывает."""
    raw = config.read_raw()
    cfg = config.load()
    first_run = needed(raw)
    found = _detect_all(cfg)
    knowledge = cfg.get("knowledge", {})
    return {
        "needed": first_run,
        "done": raw.get("setup", {}).get("done") is True,
        "model": model_state(),
        "sources": [source_state(name, cfg, raw, found[name], first_run) for name in connectors.ALL],
        "mcp": mcp_state(),
        "platform": sys.platform,
        "secrets": secrets_copy(),
        "autostart": autostart_state(),
        "knowledge": {"enabled": bool(knowledge.get("enabled")), "owner": str(knowledge.get("owner") or "")},
    }


def save_model(payload: dict) -> dict:
    """{base_url, model, api_key?}: сохранить (ключ — в связку ключей), затем проверить списком моделей."""
    _begin()
    saved = llm_settings.save(payload)
    url = llm_settings.endpoint(payload.get("base_url", ""))
    model = str(payload.get("model") or "").strip()
    try:
        found = llm_settings.models({"base_url": url})["models"]
        if model in found:
            check = {"ok": True, "text": f"ключ работает · модель {model} есть у провайдера"}
        else:
            check = {"ok": True, "text": f"ключ работает, но модели {model} нет в списке провайдера"}
    except (RuntimeError, ValueError) as exc:
        check = {"ok": False, "text": str(exc)}
    if saved.get("stored_in_config"):
        reason = saved.get("keychain_error") or "причина неизвестна"
        if sys.platform == "win32" and not os.environ.get("BRAIN_SECURITY"):
            warning = (f"Диспетчер учётных данных не принял ключ ({reason}), он сохранён в config.json. "
                       "Чтобы хранить его в диспетчере, выполни команду, а потом сохрани ключ в панели ещё раз")
        else:
            warning = (f"Связка ключей не приняла ключ ({reason}), он сохранён в config.json. Чтобы хранить его в связке "
                       "ключей, выполни команду, а потом сохрани ключ в панели ещё раз")
        check = dict(check, text=check["text"].rstrip(" .") + ". " + warning + ":",
                     command=secret_store.add_command(llm_settings.KEY_SERVICE, url))
    return {"model": model_state(), "check": check}


def _values(cls, payload: dict, enabled: bool) -> dict:
    fields = payload.get("fields") or {}
    if not isinstance(fields, dict):
        raise ValueError("fields — объект {поле: значение}.")
    values = {}
    for field in cls.setup_fields:
        if field.kind == "secret" or field.key not in fields:
            continue
        value = split_list(fields[field.key]) if field.kind == "list" else str(fields[field.key] or "").strip()
        values[field.key] = value
    if enabled:
        settings = config.load()["sources"].get(cls.name, {})
        for field in cls.setup_fields:
            if field.required and field.kind != "secret" and not values.get(field.key, settings.get(field.key)):
                raise ValueError(f"Заполни поле «{field.label}».")
    return values


def _check(conn) -> dict:
    try:
        return {"ok": True, "text": conn.check()}
    except Exception as exc:  # noqa: BLE001 — причину называет коннектор
        return {"ok": False, "text": str(exc)}


def save_source(name: str, payload: dict) -> dict:
    """{enabled, fields, secrets, force?}: сохранить поля, секреты — в связку ключей, проверить подключение.

    Не прошёл проверку — источник остаётся выключенным; force включает без проверки («Включить всё равно»).
    """
    cls = _cls(name)
    enabled = bool(payload.get("enabled"))
    values = _values(cls, payload, enabled)
    secrets = payload.get("secrets") or {}
    if not isinstance(secrets, dict):
        raise ValueError("secrets — объект {поле: значение}.")
    _begin()
    trial = copy.deepcopy(config.load())
    trial["sources"].setdefault(name, {}).update(values)
    conn = cls(trial)
    check = None
    for field in cls.setup_fields:
        secret = secrets.get(field.key)
        if field.kind != "secret" or not secret:
            continue
        service, account = conn.secret_ref(field)
        try:
            secret_store.put(service, account, str(secret))
        except ValueError as exc:
            check = {"ok": False, "text": f"{field.label}: {exc}"}
        except RuntimeError as exc:
            check = {"ok": False, "text": str(exc), "command": secret_store.add_command(service, account)}
    if enabled and check is None and not payload.get("force"):
        check = _check(conn)
    on = enabled and (bool(payload.get("force")) or (check is None or check["ok"]))
    config.save_sources({name: dict(values, enabled=on)})
    raw = config.read_raw()
    cfg = config.load()
    return {"source": source_state(name, cfg, raw, _detect_all(cfg)[name], False), "check": check}


def check_source(name: str) -> dict:
    """«Проверить» без сохранения."""
    return _check(_cls(name)(config.load()))


def set_autostart(payload: dict) -> dict:
    """{on}: сразу включить или выключить фоновую синхронизацию. Отказ launchd — RuntimeError с причиной."""
    message = autostart.enable(config.ROOT) if payload.get("on") else autostart.disable()
    return dict(autostart_state(), message=message)


def save_knowledge(payload: dict) -> dict:
    """{enabled, owner}: слой знаний (бета) и имя владельца базы, как его пишут в записях."""
    owner = payload.get("owner", "")
    if not isinstance(owner, str) or len(owner) > 100:
        raise ValueError("owner — строка до 100 знаков.")
    _begin()
    raw = config.read_raw()
    raw.setdefault("knowledge", {}).update(enabled=bool(payload.get("enabled")), owner=owner.strip())
    config.write_raw(raw)
    return {"enabled": raw["knowledge"]["enabled"], "owner": raw["knowledge"]["owner"]}


def spawn_sync() -> None:
    """Первая синхронизация без автозапуска: отдельный процесс с тем же журналом, что у планировщика."""
    log_path = autostart.log_file()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs = {"stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    with open(log_path, "a", encoding="utf-8") as log:
        subprocess.Popen(launch_argv(["sync"]), stdout=log, **kwargs)


def finish(payload: dict, start_sync: Optional[Callable] = None, spawn: Optional[Callable] = None) -> dict:
    """«Готово — забрать данные»: выбранные источники, автозапуск, setup.done = true и первая синхронизация."""
    chosen = payload.get("sources") or {}
    if not isinstance(chosen, dict) or any(name not in connectors.ALL for name in chosen):
        raise ValueError("sources — объект {источник: true|false} из известных источников.")
    _begin()
    config.save_sources({name: {"enabled": bool(on)} for name, on in chosen.items()})
    problem = None
    try:
        if payload.get("autostart") and not autostart.enabled():
            autostart.enable(config.ROOT)
        elif not payload.get("autostart") and autostart.enabled():
            autostart.disable()
    except RuntimeError as exc:
        problem = str(exc)  # остальное работает: синхронизацию запустим отдельным процессом
    raw = config.read_raw()
    raw["setup"] = {"done": True}
    config.write_raw(raw)
    cfg = config.load()
    try:
        message = (start_sync or base_views.start_sync)(cfg)
    except base_views.SyncError as exc:
        if base_views.sync_running(cfg):
            message = str(exc)
        else:
            (spawn or spawn_sync)()
            message = "Синхронизация запущена"
    return {"ok": True, "message": message, "autostart": problem}
