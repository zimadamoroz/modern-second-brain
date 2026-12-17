"""Чаты Cursor: агент (composer) и вопросы (ask).

Глобальная база %APPDATA%\\Cursor\\User\\globalStorage\\state.vscdb (на macOS — в Application Support)
хранит composerData:<id> и bubbleId:<composerId>:<bubbleId>. Порядок реплик — в
fullConversationHeadersOnly, а у чатов нового формата — частями composerConvHeaders:<id>:<NNNNNN>
(тот же список заголовков; длинный чат разрезан на :000000, :000001, …). Папка проекта — в
workspaceStorage/<hash>/workspace.json, а состав чатов воркспейса — в его state.vscdb.
Если чата там нет, папка берётся из путей в composerData и в заголовках (toolDisplayPath):
file URI, .cursor и новые файлы.

База только читается: соединение mode=ro, при занятом файле — копия. Незнакомая схема и битый JSON
пропускаются, синхронизация из-за одного чата не падает. Пока Cursor запущен, писать в его файл нельзя.
"""
from __future__ import annotations

import json
import os
import re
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


# Текст реплик и тела файлов не сканируем: оттуда легко вытащить чужой путь.
_HINT_SKIP = {
    "text", "rawtext", "richtext", "content", "initialcontent", "originaltext",
    "name", "title", "summary", "thinking", "markdown", "description", "diff",
    "newcontent", "suggesteddiff", "code", "body",
}
_DRIVE_URI = re.compile(r"^/[A-Za-z]:")


def _file_uri_to_path(value: str) -> str:
    """file:///c%3A/… и c:\\… → c:/…. %3A — закодированное двоеточие диска."""
    text = value.strip().strip('"')
    if not text:
        return ""
    if text.lower().startswith("file:"):
        parsed = urlparse(text)
        path = unquote(parsed.path or "")
        netloc = unquote(parsed.netloc or "")
        if re.match(r"^[A-Za-z]:$", netloc):
            path = netloc + path
        elif _DRIVE_URI.match(path):
            path = path[1:]
        text = path or text
    else:
        if "%" in text:
            text = unquote(text)
        if _DRIVE_URI.match(text):
            text = text[1:]
    return text.replace("\\", "/")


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


def _ignored_hint(path: str) -> bool:
    """Кэш плагинов и профиль Windows — не папка проекта.

    Чат, который трогал только их, остаётся без проекта, а не прилипает к AppData.
    """
    folded = path.replace("\\", "/").casefold()
    if "/.cursor/plugins/cache" in folded or folded.endswith("/.cursor/plugins/cache"):
        return True
    if re.search(r"(?:^|/)users/[^/]+/appdata(?:/|$)", folded):
        return True
    if folded == "~/appdata" or folded.startswith("~/appdata/"):
        return True
    return False


def _cursor_workspace(path: str) -> Optional[str]:
    """…/сайт/admin/.cursor/rules/php.mdc → …/сайт/admin. Нет сегмента .cursor — None."""
    parts = path.split("/")
    for index, segment in enumerate(parts):
        if segment.casefold() != ".cursor":
            continue
        root = "/".join(parts[:index]).rstrip("/")
        return root or None
    return None


def _looks_like_path(value: str) -> bool:
    text = value.strip()
    if not text or len(text) > 1024 or "\n" in text or "\r" in text:
        return False
    low = text.lower()
    if low.startswith("file:"):
        return True
    if re.match(r"^[A-Za-z]:[\\/]", text):
        return True
    if text.startswith("\\\\") or text.startswith("~/") or text.startswith("~\\"):
        return True
    return text.startswith("/") and text.count("/") >= 2


def _as_project(raw) -> Optional[str]:
    text = _coerce_path(raw)
    if not text:
        return None
    path = _file_uri_to_path(text)
    if len(path) > 3:
        path = path.rstrip("/")
    if path.casefold().endswith(".code-workspace"):
        path = path.rsplit("/", 1)[0] or path
    workspace = _cursor_workspace(path)
    if workspace:
        path = workspace
    if not path or _ignored_hint(path):
        return None
    return home_relative(path)


def _hint_folder(raw: str) -> Optional[str]:
    """Файл или папка из composerData → каталог проекта, если путь не служебный."""
    path = _file_uri_to_path(raw)
    if not path or _ignored_hint(path):
        return None
    if len(path) > 3:
        path = path.rstrip("/")
    workspace = _cursor_workspace(path)
    if workspace:
        if _ignored_hint(workspace):
            return None
        return home_relative(workspace)
    if path.casefold().endswith(".code-workspace"):
        path = path.rsplit("/", 1)[0]
    else:
        name = path.rsplit("/", 1)[-1]
        # php.mdc и index.php — файлы; admin и xml — уже папки.
        if "." in name and not name.startswith(".") and not path.endswith(":"):
            parent = path.rsplit("/", 1)[0]
            if parent and not parent.endswith(":"):
                path = parent
    if not path or path.endswith(":") or _ignored_hint(path) or re.fullmatch(r"[A-Za-z]:", path):
        return None
    return home_relative(path)


def _iter_hint_paths(node, depth: int = 0) -> Iterator[str]:
    if depth > 12 or node is None:
        return
    if isinstance(node, str):
        stripped = node.strip()
        if _looks_like_path(stripped):
            yield stripped
            return
        if depth > 0 and stripped[:1] in "[{" and len(stripped) <= 200_000:
            parsed = _loads(stripped)
            if isinstance(parsed, (dict, list)):
                yield from _iter_hint_paths(parsed, depth + 1)
        return
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and _looks_like_path(key):
                yield key
            if isinstance(key, str) and key.casefold() in _HINT_SKIP:
                continue
            yield from _iter_hint_paths(value, depth + 1)
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _iter_hint_paths(item, depth + 1)


def _popular(paths: List[str]) -> Optional[str]:
    if not paths:
        return None
    counts: Dict[str, int] = {}
    order: List[str] = []
    for path in paths:
        ident = path.casefold() if os.name == "nt" or re.match(r"^[A-Za-z]:", path) else path
        if ident not in counts:
            order.append(ident)
        counts[ident] = counts.get(ident, 0) + 1
    best = max(order, key=lambda ident: counts[ident])
    for path in paths:
        ident = path.casefold() if os.name == "nt" or re.match(r"^[A-Za-z]:", path) else path
        if ident == best:
            return path
    return paths[0]


def _project_hint(data: dict) -> Optional[str]:
    """Папка проекта, если composerId нет в workspaceStorage.

    Сначала явное поле воркспейса. Иначе пути из composerData: originalFileStates,
    codeBlockData, toolDisplayPath, newlyCreatedFiles/Folders, context и остальные
    поля с путями. Каталог, внутри которого лежит .cursor, — корень воркспейса.
    """
    if not isinstance(data, dict):
        return None
    for key in ("workspaceIdentifier", "workspace"):
        found = _as_project(data.get(key))
        if found:
            return found
    cursor_roots: List[str] = []
    folders: List[str] = []
    for raw in _iter_hint_paths(data):
        folder = _hint_folder(raw)
        if not folder:
            continue
        if _cursor_workspace(_file_uri_to_path(raw)):
            cursor_roots.append(folder)
        else:
            folders.append(folder)
    return _popular(cursor_roots) or _popular(folders)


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
            # bubbleId бывает с суффиксом /s:0 и даже с переводом строки — ключ в базе тот же.
            found[key[len(prefix):]] = data
    return found


def _header_suffix(part: Tuple[str, list]) -> Tuple[int, object]:
    suffix = part[0]
    if suffix.isdigit():
        return 0, int(suffix)
    return 1, suffix


def _conv_header_map(conn: sqlite3.Connection) -> Dict[str, List[dict]]:
    """composerConvHeaders:<id>:<NNNNNN> → заголовки реплик по порядку суффикса.

    Новый формат: fullConversationHeadersOnly пустой, цепочка пузырей разрезана на части.
    Элемент части — тот же заголовок, что раньше лежал в списке (bubbleId, type, grouping).
    """
    grouped: Dict[str, List[Tuple[str, list]]] = {}
    prefix = "composerConvHeaders:"
    for key, value in _rows(conn, "cursorDiskKV", prefix + "%"):
        rest = key[len(prefix):]
        composer_id, sep, suffix = rest.rpartition(":")
        if not sep or not composer_id:
            continue
        data = _loads(value)
        if not isinstance(data, list):
            continue
        grouped.setdefault(composer_id, []).append((suffix, data))
    found: Dict[str, List[dict]] = {}
    for composer_id, parts in grouped.items():
        parts.sort(key=_header_suffix)
        headers = [item for _suffix, data in parts for item in data if isinstance(item, dict)]
        if headers:
            found[composer_id] = headers
    return found


def _headers_for_hint(data: dict, headers: List[dict]) -> dict:
    """toolDisplayPath из новых заголовков виден той же логике, что пути в composerData."""
    merged = dict(data)
    inline = data.get("fullConversationHeadersOnly")
    if isinstance(inline, list) and inline:
        merged["fullConversationHeadersOnly"] = list(inline) + list(headers)
    else:
        merged["fullConversationHeadersOnly"] = list(headers)
    return merged


def _composer_records(conn: sqlite3.Connection, projects: Dict[str, str], location: Optional[str],
                      fallback_time: str, skip: Set[str]) -> List[Record]:
    records = []
    conv_headers = _conv_header_map(conn)
    # Сначала забираем все ключи: вложенный запрос пузырей на том же соединении иначе падает.
    for key, value in list(_rows(conn, "cursorDiskKV", "composerData:%")):
        composer_id = key.split(":", 1)[1]
        if not composer_id or composer_id in skip:
            continue
        data = _loads(value)
        if not isinstance(data, dict):
            continue
        try:
            inline = data.get("fullConversationHeadersOnly")
            split = conv_headers.get(composer_id) or []
            # Части — полная цепочка нового формата, в том числе продолжение старого чата.
            # Непустой fullConversationHeadersOnly без частей — прежний формат, его не трогаем.
            if split:
                turns = _turns_from_bubbles(split, _bubble_map(conn, composer_id))
                hint = _headers_for_hint(data, split)
            elif isinstance(inline, list) and inline:
                turns = _turns_from_bubbles(inline, _bubble_map(conn, composer_id))
                hint = data
            else:
                conversation = data.get("conversation")
                if not isinstance(conversation, list):
                    conversation = list((data.get("conversationMap") or {}).values()) if isinstance(
                        data.get("conversationMap"), dict) else []
                turns = _turns_from_list(conversation)
                hint = data
            project = projects.get(composer_id) or _project_hint(hint)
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
