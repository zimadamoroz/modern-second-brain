"""Чаты Cursor: агент (composer) и вопросы (ask).

Глобальная база %APPDATA%\\Cursor\\User\\globalStorage\\state.vscdb (на macOS — в Application Support)
хранит composerData:<id> и bubbleId:<composerId>:<bubbleId>. Папка проекта — в
workspaceStorage/<hash>/workspace.json, а состав чатов воркспейса — в его state.vscdb.

База только читается: соединение mode=ro, при занятом файле — копия. Незнакомая схема и битый JSON
пропускаются, синхронизация из-за одного чата не падает. Пока Cursor запущен, писать в его файл нельзя.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple
from urllib.parse import unquote, urlparse

from ..timeutil import to_iso
from .base import FileConnector, Record, clip, first_line, home_relative, render_dialog

ASK_KEYS = (
    "workbench.panel.aichat.view.aichat.chatdata",
    "workbench.panel.aichat.view.aichat.chatdata.panel",
    "aiChat.chatdata",
)
_USER = {1, "1", "user", "human"}
_ASSISTANT = {2, "2", "assistant", "ai", "bot"}


def default_cursor_user() -> Path:
    """Каталог User Cursor. Тесты подменяют HOME: тогда не лезем в настоящий профиль."""
    override = os.environ.get("BRAIN_CURSOR_USER")
    if override:
        return Path(override).expanduser()
    home = Path.home()
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        profile = os.environ.get("USERPROFILE")
        if appdata and profile and _same(Path(profile), home):
            return Path(appdata) / "Cursor" / "User"
        return home / "AppData" / "Roaming" / "Cursor" / "User"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Cursor" / "User"
    return home / ".config" / "Cursor" / "User"


def _same(left: Path, right: Path) -> bool:
    if os.name == "nt":
        return str(left).casefold() == str(right).casefold()
    return left == right


def _loads(value) -> object:
    if value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return None
    return data


def _stamp(value) -> Optional[str]:
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    if isinstance(value, (int, float)) and value > 10_000_000_000:
        value = value / 1000.0
    try:
        return to_iso(value)
    except (OverflowError, OSError, ValueError):
        return None


def _rich(node, depth: int = 0) -> str:
    if depth > 12:
        return ""
    if isinstance(node, str):
        parsed = _loads(node)
        if isinstance(parsed, (dict, list)):
            return _rich(parsed, depth + 1)
        return node
    if isinstance(node, list):
        return "".join(_rich(item, depth + 1) for item in node)
    if not isinstance(node, dict):
        return ""
    parts = []
    if isinstance(node.get("text"), str):
        parts.append(node["text"])
    children = node.get("children")
    if children is None and isinstance(node.get("root"), (dict, list)):
        children = [node["root"]]
    for child in children or []:
        parts.append(_rich(child, depth + 1))
    return "".join(parts)


def _who(kind) -> str:
    if kind in _USER:
        return "Пользователь"
    if kind in _ASSISTANT:
        return "Cursor"
    return ""


def _bubble_text(bubble: dict) -> str:
    text = bubble.get("text") or bubble.get("rawText") or ""
    if not str(text).strip() and bubble.get("richText"):
        text = _rich(bubble.get("richText"))
    return str(text).strip()


def _file_uri_to_path(value: str) -> str:
    if value.lower().startswith("file:"):
        path = unquote(urlparse(value).path or "")
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        return path or value
    return value


def _coerce_path(value) -> Optional[str]:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for key in ("fsPath", "path", "external", "uri", "folder", "workspace"):
            if key in value:
                found = _coerce_path(value[key])
                if found:
                    return found
    return None


def _as_project(raw) -> Optional[str]:
    text = _coerce_path(raw)
    if not text:
        return None
    path = _file_uri_to_path(text)
    if path.lower().replace("\\", "/").endswith(".code-workspace"):
        path = str(Path(path).parent)
    return home_relative(path)


def _project_hint(data: dict) -> Optional[str]:
    for key in ("workspaceIdentifier", "workspace"):
        found = _as_project(data.get(key))
        if found:
            return found
    context = data.get("context")
    if isinstance(context, dict):
        for key in ("folderSelections", "fileSelections"):
            for item in context.get(key) or []:
                found = _as_project(item)
                if found:
                    return found
    return None


@contextmanager
def open_db(path: Path) -> Iterator[Optional[sqlite3.Connection]]:
    """Только чтение. Если Cursor держит файл — копия, в оригинал не пишем."""
    conn: Optional[sqlite3.Connection] = None
    copied: Optional[Path] = None
    try:
        conn = _try_ro(path)
        if conn is None:
            conn, copied = _try_copy(path)
        yield conn
    finally:
        if conn is not None:
            conn.close()
        if copied is not None:
            shutil.rmtree(copied, ignore_errors=True)


def _prepare(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    conn.text_factory = lambda raw: raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else raw
    conn.execute("PRAGMA query_only = ON")
    return conn


def _connect_uri(path: Path) -> sqlite3.Connection:
    return _prepare(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.5))


def _try_ro(path: Path) -> Optional[sqlite3.Connection]:
    conn = None
    try:
        conn = _connect_uri(path)
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1")
        return conn
    except (sqlite3.Error, OSError):
        if conn is not None:
            conn.close()
        return None


def _try_copy(path: Path) -> Tuple[Optional[sqlite3.Connection], Optional[Path]]:
    if not path.is_file():
        return None, None
    folder = Path(tempfile.mkdtemp(prefix="brain-cursor-"))
    try:
        for suffix in ("", "-wal", "-shm"):
            src = path if not suffix else Path(str(path) + suffix)
            if src.is_file():
                shutil.copy2(src, folder / (path.name + suffix))
        return _connect_uri(folder / path.name), folder
    except (OSError, sqlite3.Error):
        shutil.rmtree(folder, ignore_errors=True)
        return None, None


def _tables(conn: sqlite3.Connection) -> Dict[str, str]:
    found = {}
    try:
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
            found[str(name).lower()] = str(name)
    except sqlite3.Error:
        return {}
    return found


def _columns(conn: sqlite3.Connection, table: str) -> Set[str]:
    try:
        return {str(row[1]).lower() for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _rows(conn: sqlite3.Connection, table: str, like: str) -> Iterator[Tuple[str, object]]:
    real = _tables(conn).get(table.lower())
    if not real or not {"key", "value"} <= _columns(conn, real):
        return
    try:
        cursor = conn.execute(f"SELECT key, value FROM {real} WHERE key LIKE ?", (like,))
    except sqlite3.Error:
        return
    for key, value in cursor:
        if isinstance(key, str):
            yield key, value


def _turns_from_bubbles(headers: list, bubbles: Dict[str, dict]) -> List[Tuple[str, str]]:
    turns = []
    for header in headers:
        if not isinstance(header, dict):
            continue
        bid = str(header.get("bubbleId") or "")
        bubble = bubbles.get(bid) or {}
        who = _who(bubble.get("type", header.get("type")))
        text = _bubble_text(bubble) if bubble else ""
        if who and text:
            turns.append((who, clip(text)))
    return turns


def _turns_from_list(items: list) -> List[Tuple[str, str]]:
    turns = []
    for item in items:
        if not isinstance(item, dict):
            continue
        who = _who(item.get("type") or item.get("role"))
        text = _bubble_text(item)
        if who and text:
            turns.append((who, clip(text)))
    return turns


def _record(source: str, external_id: str, title: str, turns: List[Tuple[str, str]],
            started: Optional[str], updated: Optional[str], project: Optional[str],
            location: Optional[str], fallback_time: str) -> Optional[Record]:
    user = [text for who, text in turns if who == "Пользователь"]
    if not user:
        return None
    return Record(
        source=source,
        external_id=external_id,
        title=(title or "").strip() or first_line(user[0]),
        body=render_dialog(turns),
        updated_at=updated or started or fallback_time,
        started_at=started or updated or fallback_time,
        location=location,
        project=project,
    )


def _bubble_map(conn: sqlite3.Connection, composer_id: str) -> Dict[str, dict]:
    found = {}
    prefix = f"bubbleId:{composer_id}:"
    for key, value in _rows(conn, "cursorDiskKV", prefix + "%"):
        data = _loads(value)
        if isinstance(data, dict):
            found[key[len(prefix):]] = data
    return found


def _composer_records(conn: sqlite3.Connection, projects: Dict[str, str], location: Optional[str],
                      fallback_time: str, skip: Set[str]) -> List[Record]:
    records = []
    # Сначала забираем все ключи: вложенный запрос пузырей на том же соединении иначе падает.
    for key, value in list(_rows(conn, "cursorDiskKV", "composerData:%")):
        composer_id = key.split(":", 1)[1]
        if not composer_id or composer_id in skip:
            continue
        data = _loads(value)
        if not isinstance(data, dict):
            continue
        try:
            headers = data.get("fullConversationHeadersOnly")
            if isinstance(headers, list) and headers:
                turns = _turns_from_bubbles(headers, _bubble_map(conn, composer_id))
            else:
                conversation = data.get("conversation")
                if not isinstance(conversation, list):
                    conversation = list((data.get("conversationMap") or {}).values()) if isinstance(
                        data.get("conversationMap"), dict) else []
                turns = _turns_from_list(conversation)
            project = projects.get(composer_id) or _project_hint(data)
            rec = _record("cursor", composer_id, str(data.get("name") or data.get("title") or ""), turns,
                          _stamp(data.get("createdAt")), _stamp(data.get("lastUpdatedAt") or data.get("updatedAt")),
                          project, location, fallback_time)
        except (TypeError, ValueError, KeyError):
            continue
        if rec:
            records.append(rec)
    return records


def _ids_in(data) -> List[str]:
    found = []
    if isinstance(data, dict):
        if isinstance(data.get("composerId"), str):
            found.append(data["composerId"])
        for key in ("allComposers", "selectedComposerIds", "composers"):
            for item in data.get(key) or []:
                if isinstance(item, str):
                    found.append(item)
                elif isinstance(item, dict) and isinstance(item.get("composerId"), str):
                    found.append(item["composerId"])
    elif isinstance(data, list):
        for item in data:
            found.extend(_ids_in(item))
    return found


def _ask_records(conn: sqlite3.Connection, project: Optional[str], scope: str,
                 location: Optional[str], fallback_time: str) -> List[Record]:
    records = []
    seen = set()
    for key, value in list(_rows(conn, "ItemTable", "%")):
        if key not in ASK_KEYS and "aichat" not in key.lower() and key != "aiService.prompts":
            continue
        if key in seen:
            continue
        data = _loads(value)
        if key == "aiService.prompts":
            rec = _prompts_record(data, conn, project, scope, location, fallback_time)
            if rec:
                records.append(rec)
            continue
        tabs = []
        if isinstance(data, dict):
            tabs = data.get("tabs") or data.get("chats") or []
        elif isinstance(data, list):
            tabs = data
        if not isinstance(tabs, list):
            continue
        seen.add(key)
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            bubbles = tab.get("bubbles") or tab.get("messages") or []
            if not isinstance(bubbles, list):
                continue
            turns = _turns_from_list(bubbles)
            tab_id = str(tab.get("tabId") or tab.get("id") or len(records))
            rec = _record("cursor", f"ask:{scope}:{tab_id}", str(tab.get("chatTitle") or tab.get("title") or ""),
                          turns, _stamp(tab.get("createdAt")), _stamp(tab.get("lastSendTime") or tab.get("updatedAt")),
                          project, location, fallback_time)
            if rec:
                records.append(rec)
    return records


def _prompts_record(prompts, conn: sqlite3.Connection, project: Optional[str], scope: str,
                    location: Optional[str], fallback_time: str) -> Optional[Record]:
    """Старые ask-сессии: список вопросов и, если есть, ответов рядом. Без пар — всё равно один чат."""
    if not isinstance(prompts, list):
        return None
    generations: Dict[str, str] = {}
    for key, value in _rows(conn, "ItemTable", "aiService.generations"):
        data = _loads(value)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("textDescription"):
                    generations[str(item.get("generationUUID") or len(generations))] = str(item["textDescription"])
    turns = []
    answers = list(generations.values())
    for index, prompt in enumerate(prompts):
        text = ""
        if isinstance(prompt, str):
            text = prompt.strip()
        elif isinstance(prompt, dict):
            text = str(prompt.get("text") or "").strip()
        if not text:
            continue
        turns.append(("Пользователь", clip(text)))
        if index < len(answers) and answers[index].strip():
            turns.append(("Cursor", clip(answers[index].strip())))
    return _record("cursor", f"ask:{scope}:prompts", "", turns, None, None, project, location, fallback_time)


def _workspace_projects(user: Path) -> Dict[str, str]:
    """composerId → папка воркспейса. Ошибки отдельных баз пропускаем."""
    mapping: Dict[str, str] = {}
    root = user / "workspaceStorage"
    if not root.is_dir():
        return mapping
    for folder in root.iterdir():
        project = _as_project(_read_json(folder / "workspace.json"))
        db_path = folder / "state.vscdb"
        if not project or not db_path.is_file():
            continue
        try:
            with open_db(db_path) as conn:
                if conn is None:
                    continue
                for key, value in list(_rows(conn, "ItemTable", "composer%")):
                    if key.startswith("composerData:"):
                        mapping.setdefault(key.split(":", 1)[1], project)
                    else:
                        for cid in _ids_in(_loads(value)):
                            mapping.setdefault(cid, project)
        except (OSError, sqlite3.Error):
            continue
    return mapping


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _user_dir(path: Path) -> Optional[Path]:
    """…/User/globalStorage/state.vscdb и …/User/workspaceStorage/<hash>/state.vscdb → …/User."""
    parent = path.parent
    if parent.name == "globalStorage":
        return parent.parent
    if parent.parent.name == "workspaceStorage":
        return parent.parent.parent
    return None


class CursorConnector(FileConnector):
    name = "cursor"
    source = "cursor"
    title = "Cursor"
    about = "чаты Cursor"
    empty_hint = "Открой чат в Cursor — история подхватывается сама, базу программы только читаем."
    one_record_per_file = False
    _global_ids: Optional[Set[str]] = None

    def roots(self) -> List[str]:
        custom = [str(Path(r).expanduser()) for r in self.settings.get("roots") or []]
        return custom or [str(default_cursor_user())]

    def files(self) -> Iterable[Path]:
        for root in self.roots():
            base = Path(root)
            if base.is_file():
                yield base
                continue
            if not base.is_dir():
                continue
            global_db = base / "globalStorage" / "state.vscdb"
            if global_db.is_file():
                yield global_db
            storage = base / "workspaceStorage"
            if storage.is_dir():
                for path in sorted(storage.glob("*/state.vscdb")):
                    if path.is_file():
                        yield path

    def detect(self) -> Optional[str]:
        from ..context import words  # context тянет реестр коннекторов — импорт по месту
        count = 0
        for path in self.files():
            try:
                count += len(self.parse(path))
            except (OSError, sqlite3.Error, RuntimeError):
                continue
        return words(count, ("чат", "чата", "чатов")) if count else None

    def parse(self, path: Path) -> List[Record]:
        fallback = to_iso(path.stat().st_mtime) or ""
        location = home_relative(str(path))
        user = _user_dir(path)
        try:
            with open_db(path) as conn:
                if conn is None:
                    raise RuntimeError("файл базы занят или повреждён, попробуем в следующий раз")
                return self._parse_open(conn, path, user, location, fallback)
        except sqlite3.Error as exc:
            raise RuntimeError(f"не читается база Cursor ({exc})") from None

    def _parse_open(self, conn: sqlite3.Connection, path: Path, user: Optional[Path],
                    location: Optional[str], fallback: str) -> List[Record]:
        global_db = (user / "globalStorage" / "state.vscdb") if user else None
        is_global = global_db is not None and _same(path, global_db)
        projects = _workspace_projects(user) if user and is_global else {}
        project = None
        scope = "global"
        if user and not is_global and path.parent.parent.name == "workspaceStorage":
            scope = path.parent.name
            project = _as_project(_read_json(path.parent / "workspace.json"))
            if project:
                for cid in _ids_in_conn(conn):
                    projects.setdefault(cid, project)
        skip = set() if is_global or global_db is None or not global_db.is_file() else self._ids(global_db)
        # В воркспейсе не дублируем чаты, которые целиком лежат в глобальной базе:
        # иначе более поздний файл затёр бы полный текст коротким.
        composers = _composer_records(conn, projects, location, fallback, skip)
        return composers + _ask_records(conn, project, scope, location, fallback)

    def _ids(self, path: Path) -> Set[str]:
        if self._global_ids is not None:
            return self._global_ids
        found: Set[str] = set()
        try:
            with open_db(path) as conn:
                if conn is not None:
                    for key, _value in _rows(conn, "cursorDiskKV", "composerData:%"):
                        cid = key.split(":", 1)[1]
                        if cid:
                            found.add(cid)
        except (OSError, sqlite3.Error):
            found = set()
        self._global_ids = found
        return found


def _ids_in_conn(conn: sqlite3.Connection) -> List[str]:
    found = []
    for key, value in _rows(conn, "ItemTable", "composer%"):
        if key.startswith("composerData:"):
            found.append(key.split(":", 1)[1])
        else:
            found.extend(_ids_in(_loads(value)))
    return found
