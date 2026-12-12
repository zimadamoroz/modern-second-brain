"""Проекты: ключ проекта, список проектов и поиск проекта по имени — общее для панели, CLI и MCP."""
from __future__ import annotations

import fnmatch
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse


class ProjectError(ValueError):
    """Имя проекта пустое, не найдено или подходит нескольким проектам."""


# Папки, которые инструменты заводят сами: это разговоры без проекта, а не проекты.
#   ~/Documents/Codex/<дата>/<имя>       — чат Codex без папки (new-chat, files-mentioned-by-the-user-…)
#   ~/.codex/.chatgpt-projects/g-p-…     — проект ChatGPT внутри Codex
#   ~/Documents/kimi/tasks/<дата>/<id>   — задача Kimi
#   /tmp, /private/tmp, /private/var     — временные папки
NO_PROJECT = re.compile(
    r"^(?:~/Documents/Codex/\d{4}-\d{2}-\d{2}/[^/]+"
    r"|~/\.codex/\.chatgpt-projects/.*"
    r"|~/Documents/kimi/tasks/.*"
    r"|(?:/private)?/(?:tmp|var)/.*"
    r"|~|~/Desktop|~/Documents|~/Downloads)$"
)
# Рабочая копия Claude Code (…/проект/.claude/worktrees/имя) относится к самому проекту.
WORKTREE = re.compile(r"^(.+?)/\.claude/worktrees/[^/]+(?:/.*)?$")
_HOME_MAC = re.compile(r"^/Users/[^/]+(?=/|$)")
_HOME_LINUX = re.compile(r"^/home/[^/]+(?=/|$)")
_HOME_WIN = re.compile(r"^[A-Za-z]:/Users/[^/]+(?=/|$)", re.I)
_FILE_URI = re.compile(r"^file:", re.I)
_WIN_DRIVE_URI = re.compile(r"^/[A-Za-z]:")
NONE = ("", "без проекта")

# Первая папка под этими корнями — сайт. admin и xml глубже — не отдельные проекты.
# Сравнение без регистра: на Windows C:\\Inetpub\\wwwroot и c:\\xampp\\htdocs — одно и то же.
_DEFAULT_WEB_ROOTS = ("inetpub/wwwroot", "xampp/htdocs")
_aliases: Dict[str, str] = {}
_path_aliases: List[Tuple[str, str]] = []
_ignore: List[str] = []
_web_roots: List[str] = []


def _slug(name: str) -> str:
    return re.sub(r"[\s_]+", "-", name.strip().lower())


def _is_path_alias(key: str) -> bool:
    return "/" in key or "\\" in key or "*" in key


def configure(cfg: Optional[dict]) -> None:
    """Настройки из config.json.

    project_aliases — «как в базе»: «каким проектом считать». Ключ без «/» и «*»
    сравнивается со слагом последней папки. Ключ с «/» или «*» — путь или glob
    по нормализованному пути, без учёта регистра.
    project_ignore — шаблоны путей или имён, которые проектом не считаются.
    project_roots — дополнительные корни сайтов рядом с inetpub/wwwroot и xampp/htdocs.
    """
    cfg = cfg or {}
    _aliases.clear()
    _path_aliases.clear()
    for raw_key, raw_value in (cfg.get("project_aliases") or {}).items():
        key = str(raw_key).strip()
        if not key:
            continue
        value = str(raw_value)
        if _is_path_alias(key):
            _path_aliases.append((key.replace("\\", "/"), value))
        else:
            _aliases[_slug(key)] = value
    _ignore[:] = [str(x) for x in (cfg.get("project_ignore") or [])]
    _web_roots[:] = []
    seen = {root.casefold() for root in _DEFAULT_WEB_ROOTS}
    for root in cfg.get("project_roots") or []:
        text = str(root).replace("\\", "/").strip().strip("/")
        if not text or text.casefold() in seen:
            continue
        seen.add(text.casefold())
        _web_roots.append(text)


def _from_file_uri(text: str) -> str:
    """file:///c%3A/… и file://c%3A/… → c:/…. Колонку диска Cursor кодирует как %3A."""
    parsed = urlparse(text)
    path = unquote(parsed.path or "")
    netloc = unquote(parsed.netloc or "")
    if re.match(r"^[A-Za-z]:$", netloc):
        path = netloc + path
    elif _WIN_DRIVE_URI.match(path):
        path = path[1:]
    return path or text


def normalize_project_path(project: Optional[str]) -> str:
    """Путь к одному виду: прямые слэши, домашний каталог как ~, file:// распакован.

    C:\\xampp\\htdocs\\nidera, file:///C:/xampp/htdocs/nidera и file:///c%3A/xampp/htdocs/nidera
    дают один и тот же путь. Ключ проекта считается уже по нему.
    """
    p = (project or "").strip()
    if not p or p == "~":
        return p
    if _FILE_URI.match(p):
        p = _from_file_uri(p)
    elif "%" in p:
        decoded = unquote(p)
        if _WIN_DRIVE_URI.match(decoded):
            p = decoded[1:]
        elif re.match(r"^[A-Za-z]:", decoded):
            p = decoded
    p = p.replace("\\", "/")
    if _WIN_DRIVE_URI.match(p):
        p = p[1:]
    if not re.match(r"^[A-Za-z]:/$", p):
        p = p.rstrip("/")
    home = str(Path.home()).replace("\\", "/")
    folded = p.casefold()
    home_folded = home.casefold()
    if home and (folded == home_folded or folded.startswith(home_folded + "/")):
        return "~" + p[len(home):]
    p = _HOME_MAC.sub("~", p)
    p = _HOME_LINUX.sub("~", p)
    return _HOME_WIN.sub("~", p)


def _root_markers() -> List[List[str]]:
    markers = []
    for root in list(_DEFAULT_WEB_ROOTS) + list(_web_roots):
        parts = [seg for seg in root.split("/") if seg not in ("", ".", "..")]
        if parts:
            markers.append(parts)
    return markers


def _site_name(path: str) -> Optional[str]:
    """Первая папка под веб-корнем. c:/inetpub/wwwroot/snovid/xml → snovid."""
    parts = [seg for seg in path.split("/") if seg not in ("", ".")]
    if len(parts) < 2:
        return None
    folded = [seg.casefold() for seg in parts]
    best: Optional[Tuple[Tuple[int, int], str]] = None
    for marker in _root_markers():
        needle = [seg.casefold() for seg in marker]
        width = len(needle)
        if not width or len(folded) <= width:
            continue
        for index in range(len(folded) - width):
            if folded[index:index + width] != needle:
                continue
            site = parts[index + width]
            if site in (".", ".."):
                break
            rank = (width, index)
            if best is None or rank > best[0]:
                best = (rank, site)
            break
    return best[1] if best else None


def _folder_name(path: str) -> str:
    return _site_name(path) or path.split("/")[-1] or path


def _path_alias(path: str) -> Optional[str]:
    folded = path.casefold()
    for pattern, name in _path_aliases:
        pat = pattern.casefold().rstrip("/")
        if not pat:
            continue
        raw = pattern.casefold()
        if "*" in pattern or "?" in pattern or "[" in pattern:
            if fnmatch.fnmatchcase(folded, raw) or fnmatch.fnmatchcase(folded, pat):
                return name
            # c:/site/* должен покрывать и саму папку c:/site, не только детей.
            if raw.endswith("/*") and (folded == raw[:-2] or folded.startswith(raw[:-1])):
                return name
            continue
        if folded == pat or folded.startswith(pat + "/"):
            return name
    return None


def project_key(project: Optional[str]) -> Tuple[str, str]:
    """Ключ и имя проекта. Папка ~/…/club-landing, C:\\…\\nidera и репозиторий owner/nidera — один проект.

    Под inetpub/wwwroot, xampp/htdocs и project_roots имя берётся у сайта, а не у admin или xml.
    """
    p = normalize_project_path(project)
    if "/scratch-workspaces/" in p:
        return "scratch", "Черновики"
    tree = WORKTREE.match(p)
    if tree:
        p = tree.group(1)
    if not p or NO_PROJECT.match(p):
        return NONE
    name = _folder_name(p)
    key = _slug(name)
    if any(fnmatch.fnmatchcase(p, pat) or fnmatch.fnmatchcase(key, _slug(pat)) for pat in _ignore):
        return NONE
    aliased = _path_alias(p)
    if aliased:
        name = aliased
        key = _slug(name)
    elif key in _aliases:
        name = _aliases[key]
        key = _slug(name)
    return key, name


def listing(conn: sqlite3.Connection) -> List[dict]:
    """Проекты базы, свежие сверху. Записи без проекта — элемент с пустым ключом."""
    groups: Dict[str, dict] = {}
    for r in conn.execute("SELECT project, COUNT(*) AS n, MAX(updated_at) AS latest FROM records GROUP BY project"):
        key, name = project_key(r["project"])
        g = groups.setdefault(key, {"key": key, "names": Counter(), "paths": [], "count": 0, "latest": ""})
        g["names"][name] += r["n"]
        if r["project"]:
            g["paths"].append(r["project"])
        g["count"] += r["n"]
        g["latest"] = max(g["latest"], r["latest"] or "")
    items = [{"key": g["key"], "name": g["names"].most_common(1)[0][0], "paths": sorted(g["paths"]),
              "count": g["count"], "latest": g["latest"]} for g in groups.values()]
    items.sort(key=lambda p: p["latest"], reverse=True)
    return items


def find(conn: sqlite3.Connection, name: str) -> dict:
    """Проект по нестрогому имени: ключ, путь или их часть. Несколько кандидатов — ProjectError со списком."""
    query = (name or "").strip()
    if not query:
        raise ProjectError("Не указано имя проекта.")
    items = [p for p in listing(conn) if p["key"]]
    key = project_key(query)[0]
    exact = [p for p in items if p["key"] == key]
    if len(exact) == 1:
        return exact[0]
    low = query.lower()
    found = [p for p in items
             if key in p["key"] or low in p["name"].lower() or any(low in path.lower() for path in p["paths"])]
    if len(found) == 1:
        return found[0]
    if not found:
        raise ProjectError(f"Проект «{query}» не найден. Список проектов — инструмент project без имени.")
    names = ", ".join(p["name"] for p in found[:10])
    raise ProjectError(f"Под «{query}» подходит несколько проектов: {names}. Уточни имя.")
