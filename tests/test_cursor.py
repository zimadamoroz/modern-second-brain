"""Чаты Cursor: синтетическая state.vscdb, только чтение, проект по папке воркспейса."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pathlib as _pathlib, sys as _sys  # noqa: E401
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parent))
import _pin_security  # noqa: F401,E402
from brain import db  # noqa: E402
from brain import sync as sync_mod  # noqa: E402
from brain.connectors import cursor as cursor_mod  # noqa: E402
from brain.connectors.cursor import CursorConnector  # noqa: E402
from brain.projects import project_key  # noqa: E402
from brain.timeutil import to_iso  # noqa: E402
from test_brain import make_cfg  # noqa: E402

CID = "comp-1"
RICH = {"root": {"children": [{"type": "paragraph", "children": [{"type": "text", "text": "Из richText"}]}]}}


def write_db(path: Path, disk=(), items=()) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE cursorDiskKV (key TEXT UNIQUE ON CONFLICT REPLACE, value TEXT)")
    conn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value TEXT)")
    conn.executemany("INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)", disk)
    conn.executemany("INSERT INTO ItemTable (key, value) VALUES (?, ?)", items)
    conn.commit()
    conn.close()
    return path


def tree(root: Path) -> Path:
    """Каталог User, как у Cursor: глобальная база и один воркспейс с папкой nidera."""
    user = root / "User"
    composer = {
        "composerId": CID,
        "name": "Правка лендинга",
        "createdAt": 1700000000000,
        "lastUpdatedAt": 1700003600000,
        "unifiedMode": "agent",
        "fullConversationHeadersOnly": [
            {"bubbleId": "u", "type": 1},
            {"bubbleId": "a", "type": 2},
            {"bubbleId": "empty", "type": 2},
        ],
    }
    inline = {
        "composerId": "comp-inline",
        "conversation": [
            {"type": 1, "text": "Привет из старого формата"},
            {"type": 2, "text": "И тебе привет"},
        ],
        "createdAt": "2026-01-02T03:04:05Z",
    }
    rich = {
        "composerId": "comp-rich",
        "name": "Rich",
        "conversation": [{"type": 1, "text": "", "richText": json.dumps(RICH)},
                         {"type": 2, "text": "Принял"}],
    }
    disk = [
        (f"composerData:{CID}", json.dumps(composer)),
        (f"bubbleId:{CID}:u", json.dumps({"type": 1, "text": "Поправь шапку в nidera", "createdAt": 1700000000000})),
        (f"bubbleId:{CID}:a", json.dumps({"type": 2, "text": "Поправил шапку."})),
        (f"bubbleId:{CID}:empty", json.dumps({"type": 2, "text": ""})),
        ("composerData:comp-inline", json.dumps(inline)),
        ("composerData:comp-rich", json.dumps(rich)),
        ("composerData:bad", "это не json"),
        ("composerData:empty", json.dumps({"composerId": "empty", "conversation": [{"type": 2, "text": "без вопроса"}]})),
    ]
    write_db(user / "globalStorage" / "state.vscdb", disk)
    ws = user / "workspaceStorage" / "abc123"
    ws.mkdir(parents=True)
    (ws / "workspace.json").write_text(json.dumps({"folder": "file:///C:/xampp/htdocs/nidera"}), encoding="utf-8")
    ask = {"tabs": [{"tabId": "ask-1", "chatTitle": "Вопрос про CSS", "bubbles": [
        {"type": "user", "text": "Какой цвет кнопки?"},
        {"type": "ai", "text": "Синий."},
    ]}]}
    write_db(ws / "state.vscdb", items=[
        ("composer.composerData", json.dumps({"allComposers": [{"composerId": CID}]})),
        ("workbench.panel.aichat.view.aichat.chatdata", json.dumps(ask)),
        ("workbench.panel.aichat.view.aichat.chatdata.panel", "{не json"),
    ])
    return user


def cursor_cfg(tmp: Path, user: Path) -> dict:
    cfg = make_cfg(tmp)
    cfg["sources"]["cursor"] = {"enabled": True, "roots": [str(user)], "idle_minutes": 0}
    return cfg


class CursorParseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.user = tree(self.tmp)
        self.cfg = cursor_cfg(self.tmp, self.user)
        self.conn = CursorConnector(self.cfg)

    def records(self):
        found = []
        for path in self.conn.files():
            found.extend(self.conn.parse(path))
        return {rec.external_id: rec for rec in found}

    def test_agent_ask_and_inline_chats_link_to_project(self):
        found = self.records()
        self.assertEqual(set(found), {"comp-1", "comp-inline", "comp-rich", "ask:abc123:ask-1"})
        agent = found["comp-1"]
        self.assertEqual(agent.title, "Правка лендинга")
        self.assertIn("Пользователь: Поправь шапку в nidera", agent.body)
        self.assertIn("Cursor: Поправил шапку.", agent.body)
        self.assertNotIn("empty", agent.body)
        self.assertEqual(agent.updated_at, to_iso(1700003600))
        self.assertEqual(agent.started_at, to_iso(1700000000))
        self.assertEqual(project_key(agent.project), ("nidera", "nidera"))
        self.assertEqual(project_key(agent.project)[0], project_key("acme/nidera")[0])
        self.assertEqual(project_key(found["ask:abc123:ask-1"].project)[0], "nidera")
        self.assertIn("Какой цвет кнопки?", found["ask:abc123:ask-1"].body)
        self.assertEqual(found["comp-inline"].title, "Привет из старого формата")
        self.assertIn("Из richText", found["comp-rich"].body)
        self.assertIn("чат", self.conn.detect())

    def test_parse_does_not_modify_the_database(self):
        path = self.user / "globalStorage" / "state.vscdb"
        before = path.read_bytes()
        names = sorted(p.name for p in path.parent.iterdir())
        self.conn.parse(path)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), names)

    def test_unknown_schema_is_skipped(self):
        path = self.tmp / "odd.vscdb"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE other (id INTEGER)")
        conn.execute("CREATE TABLE cursorDiskKV (id INTEGER)")  # нет колонок key/value
        conn.commit()
        conn.close()
        self.assertEqual(CursorConnector(self.cfg).parse(path), [])

    def test_locked_database_does_not_crash_sync(self):
        cfg = self.cfg
        brain = db.connect(cfg["db_path"])
        path = self.user / "globalStorage" / "state.vscdb"
        holder = sqlite3.connect(path)
        holder.execute("BEGIN EXCLUSIVE")
        try:
            totals = sync_mod.sync(cfg, brain, only="cursor", log=lambda *_: None)["cursor"]
        finally:
            holder.rollback()
            holder.close()
        self.assertGreaterEqual(totals["errors"], 0)
        self.assertLessEqual(totals["errors"], 2)


class CursorSyncTests(unittest.TestCase):
    def test_incremental_reread_only_when_the_file_changes(self):
        tmp = Path(tempfile.mkdtemp())
        user = tree(tmp)
        cfg = cursor_cfg(tmp, user)
        conn = db.connect(cfg["db_path"])
        quiet = lambda *_: None  # noqa: E731
        first = sync_mod.sync(cfg, conn, only="cursor", log=quiet)["cursor"]
        self.assertEqual((first["new"], first["errors"]), (4, 0))
        again = sync_mod.sync(cfg, conn, only="cursor", log=quiet)["cursor"]
        self.assertEqual((again["new"], again["changed"], again["errors"]), (0, 0, 0))
        path = user / "globalStorage" / "state.vscdb"
        raw = sqlite3.connect(path)
        raw.execute("UPDATE cursorDiskKV SET value = ? WHERE key = ?",
                    (json.dumps({"type": 2, "text": "Поправил шапку и подвал."}), f"bubbleId:{CID}:a"))
        raw.commit()
        raw.close()
        # Размер страницы SQLite может не измениться, а mtime — остаться в той же секунде.
        stamped = path.stat().st_mtime - 30
        os.utime(path, (stamped, stamped))
        third = sync_mod.sync(cfg, conn, only="cursor", log=quiet)["cursor"]
        self.assertEqual(third["errors"], 0)
        self.assertGreaterEqual(third["changed"], 1)
        body = conn.execute("SELECT body FROM records WHERE external_id = ?", (CID,)).fetchone()[0]
        self.assertIn("подвал", body)


class CursorProjectHintTests(unittest.TestCase):
    URI = "file:///c%3A/inetpub/wwwroot/fujitravel_8.3/admin/.cursor/rules/php.mdc"
    WIN = r"c:\inetpub\wwwroot\fujitravel_8.3\admin\.cursor\rules\php.mdc"
    ROOT = "c:/inetpub/wwwroot/fujitravel_8.3/admin"

    def test_file_uri_and_backslash_decode_to_the_same_path(self):
        decode = cursor_mod._file_uri_to_path
        self.assertEqual(decode(self.URI), self.ROOT + "/.cursor/rules/php.mdc")
        self.assertEqual(decode(self.WIN), self.ROOT + "/.cursor/rules/php.mdc")
        self.assertEqual(decode("file://c%3A/inetpub/wwwroot/enjoy-ski/admin"), "c:/inetpub/wwwroot/enjoy-ski/admin")
        self.assertEqual(decode("/c%3A/inetpub/wwwroot/snovid/xml/feed.php"), "c:/inetpub/wwwroot/snovid/xml/feed.php")

    def test_each_composer_field_finds_the_cursor_workspace(self):
        uri = self.URI
        win = self.WIN
        cases = {
            "originalFileStates": {"originalFileStates": {uri: {"content": "<?php echo 1;"}}},
            "toolDisplayPath": {"fullConversationHeadersOnly": [
                {"bubbleId": "u", "type": 1, "grouping": {"toolDisplayPath": win}},
            ]},
            "codeBlockData": {"codeBlockData": {uri: {"0": {"status": "accepted", "code": "<?php"}}}},
            "context file": {"context": {"fileSelections": [{"uri": {"external": uri, "fsPath": win}}]}},
            "context folder": {"context": {"folderSelections": [
                {"folder": r"c:\inetpub\wwwroot\fujitravel_8.3\admin"},
            ]}},
            "workspace": {"workspaceIdentifier": {"uri": "file:///c%3A/inetpub/wwwroot/fujitravel_8.3/admin"}},
        }
        for label, data in cases.items():
            hint = cursor_mod._project_hint(data)
            self.assertIsNotNone(hint, label)
            self.assertEqual(hint.replace("\\", "/").casefold(), self.ROOT, label)
            self.assertEqual(project_key(hint), ("fujitravel-8.3", "fujitravel_8.3"), label)

    def test_file_outside_cursor_dir_still_names_the_site(self):
        data = {
            "newlyCreatedFiles": [{"fsPath": r"c:\inetpub\wwwroot\snovid\xml\feed.php"}],
            "newlyCreatedFolders": [r"c:\inetpub\wwwroot\snovid\xml"],
            "context": {"fileSelections": [{"path": "/c%3A/inetpub/wwwroot/snovid/xml/feed.php"}]},
        }
        hint = cursor_mod._project_hint(data)
        self.assertEqual(hint.replace("\\", "/").casefold(), "c:/inetpub/wwwroot/snovid/xml")
        self.assertEqual(project_key(hint), ("snovid", "snovid"))
        only_file = {"newlyCreatedFiles": [r"c:\xampp\htdocs\nidera\admin\index.php"]}
        self.assertEqual(project_key(cursor_mod._project_hint(only_file)), ("nidera", "nidera"))

    def test_plugin_cache_and_appdata_are_not_projects(self):
        cache = "file:///c%3A/Users/Alex/.cursor/plugins/cache/extensions/demo/index.js"
        appdata = r"c:\Users\Alex\AppData\Roaming\Cursor\User\globalStorage\state.vscdb"
        self.assertIsNone(cursor_mod._project_hint({
            "originalFileStates": {cache: {"content": "plugin"}},
            "codeBlockData": {appdata: {}},
            "conversation": [{"type": 1, "text": "c:\\inetpub\\wwwroot\\should-not-count\\admin\\a.php"}],
        }))
        mixed = cursor_mod._project_hint({
            "originalFileStates": {
                cache: {},
                self.URI: {"content": "rule"},
            },
            "fullConversationHeadersOnly": [
                {"grouping": {"toolDisplayPath": appdata}},
                {"grouping": {"toolDisplayPath": self.WIN}},
            ],
        })
        self.assertEqual(mixed.replace("\\", "/").casefold(), self.ROOT)

    def test_most_common_cursor_workspace_wins(self):
        ski = "file:///c%3A/inetpub/wwwroot/enjoy-ski/admin/.cursor/rules/{}.mdc"
        data = {"originalFileStates": {
            ski.format("a"): {},
            ski.format("b"): {},
            "file:///c%3A/xampp/htdocs/nidera/admin/.cursor/rules/c.mdc": {},
        }}
        hint = cursor_mod._project_hint(data)
        self.assertEqual(hint.replace("\\", "/").casefold(), "c:/inetpub/wwwroot/enjoy-ski/admin")
        self.assertEqual(project_key(hint), ("enjoy-ski", "enjoy-ski"))

    def test_code_workspace_and_plain_file_become_directories(self):
        workspace = cursor_mod._project_hint({
            "workspace": r"c:\inetpub\wwwroot\enjoy-ski\enjoy-ski.code-workspace",
        })
        self.assertEqual(workspace.replace("\\", "/").casefold(), "c:/inetpub/wwwroot/enjoy-ski")
        self.assertEqual(project_key(workspace), ("enjoy-ski", "enjoy-ski"))
        plain = cursor_mod._project_hint({
            "newlyCreatedFiles": [r"C:\Users\someone\dev\client\src\main.ts"],
        })
        self.assertEqual(plain.replace("\\", "/"), "C:/Users/someone/dev/client/src")
        self.assertEqual(project_key(plain), ("src", "src"))

    def test_explicit_workspace_beats_file_hints(self):
        hint = cursor_mod._project_hint({
            "workspace": "file:///C:/xampp/htdocs/nidera",
            "originalFileStates": {self.URI: {}},
        })
        self.assertEqual(project_key(hint), ("nidera", "nidera"))

    def test_parse_without_workspace_storage_uses_composer_paths(self):
        tmp = Path(tempfile.mkdtemp())
        user = tmp / "User"
        cid = "win-1"
        composer = {
            "composerId": cid,
            "name": "Правила PHP",
            "fullConversationHeadersOnly": [
                {"bubbleId": "u", "type": 1, "grouping": {"toolDisplayPath": self.WIN}},
                {"bubbleId": "a", "type": 2},
            ],
            "originalFileStates": {self.URI: {"content": "<?php"}},
            "codeBlockData": {self.URI: {"0": {"status": "accepted"}}},
            "newlyCreatedFiles": [r"c:\inetpub\wwwroot\fujitravel_8.3\admin\src\new.php"],
            "newlyCreatedFolders": [r"c:\inetpub\wwwroot\fujitravel_8.3\admin\src"],
            "context": {
                "fileSelections": [{"uri": {"external": self.URI}}],
                "folderSelections": [{"folder": r"c:\inetpub\wwwroot\fujitravel_8.3\admin"}],
            },
        }
        write_db(user / "globalStorage" / "state.vscdb", [
            (f"composerData:{cid}", json.dumps(composer)),
            (f"bubbleId:{cid}:u", json.dumps({"type": 1, "text": "Обнови правило PHP"})),
            (f"bubbleId:{cid}:a", json.dumps({"type": 2, "text": "Готово"})),
        ])
        found = CursorConnector(cursor_cfg(tmp, user)).parse(user / "globalStorage" / "state.vscdb")
        self.assertEqual([rec.external_id for rec in found], [cid])
        self.assertEqual(found[0].project.replace("\\", "/").casefold(), self.ROOT)
        self.assertEqual(project_key(found[0].project), ("fujitravel-8.3", "fujitravel_8.3"))
        self.assertIn("Обнови правило PHP", found[0].body)

    def test_cache_only_chat_stays_without_project(self):
        tmp = Path(tempfile.mkdtemp())
        user = tmp / "User"
        composer = {
            "composerId": "cache-1",
            "conversation": [
                {"type": 1, "text": "только кэш плагина"},
                {"type": 2, "text": "ок"},
            ],
            "originalFileStates": {
                "file:///c%3A/Users/Alex/.cursor/plugins/cache/extensions/demo/index.js": {"content": "x"},
            },
            "newlyCreatedFiles": [r"c:\Users\Alex\AppData\Roaming\Cursor\User\snippets\php.json"],
        }
        write_db(user / "globalStorage" / "state.vscdb", [
            ("composerData:cache-1", json.dumps(composer)),
        ])
        found = CursorConnector(cursor_cfg(tmp, user)).parse(user / "globalStorage" / "state.vscdb")
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0].project)

    def test_workspace_storage_beats_composer_hint(self):
        tmp = Path(tempfile.mkdtemp())
        user = tree(tmp)
        path = user / "globalStorage" / "state.vscdb"
        conn = sqlite3.connect(path)
        row = conn.execute("SELECT value FROM cursorDiskKV WHERE key = ?", (f"composerData:{CID}",)).fetchone()
        data = json.loads(row[0])
        data["originalFileStates"] = {self.URI: {"content": "rule"}}
        data["fullConversationHeadersOnly"][0]["grouping"] = {"toolDisplayPath": self.WIN}
        conn.execute("UPDATE cursorDiskKV SET value = ? WHERE key = ?", (json.dumps(data), f"composerData:{CID}"))
        conn.commit()
        conn.close()
        found = {rec.external_id: rec for rec in CursorConnector(cursor_cfg(tmp, user)).parse(path)}
        self.assertEqual(project_key(found[CID].project), ("nidera", "nidera"))


class CursorConvHeaderTests(unittest.TestCase):
    """Новый формат: цепочка реплик в composerConvHeaders, fullConversationHeadersOnly пустой."""

    WIN = r"c:\inetpub\wwwroot\fujitravel_8.3\admin\.cursor\rules\php.mdc"
    ROOT = "c:/inetpub/wwwroot/fujitravel_8.3/admin"
    FILE = r"c:\inetpub\wwwroot\fujitravel_8.3\admin\src\new.php"

    def parse(self, disk):
        tmp = Path(tempfile.mkdtemp())
        user = tmp / "User"
        path = write_db(user / "globalStorage" / "state.vscdb", disk)
        before = path.read_bytes()
        found = CursorConnector(cursor_cfg(tmp, user)).parse(path)
        self.assertEqual(path.read_bytes(), before)
        return {rec.external_id: rec for rec in found}

    def test_one_part_reads_bubbles_and_header_path(self):
        cid = "new-one"
        paths = "new-data-path"
        headers = [
            {"bubbleId": "u1", "type": 1, "grouping": {
                "isRenderable": True, "hasText": True, "toolDisplayPath": self.WIN,
            }, "createdAt": "2026-12-16T15:55:36.963Z"},
            {"bubbleId": "a1/s:0", "type": 2, "grouping": {"isRenderable": True, "hasText": True}},
        ]
        found = self.parse([
            (f"composerData:{cid}", json.dumps({
                "composerId": cid,
                "name": "Один кусок",
                "createdAt": "2026-12-16T15:55:36.963Z",
                "lastUpdatedAt": "2026-12-16T16:01:00.000Z",
                "fullConversationHeadersOnly": [],
                "originalFileStates": {self.FILE: {"content": "<?php"}},
            })),
            (f"composerConvHeaders:{cid}:000000", json.dumps(headers)),
            (f"bubbleId:{cid}:u1", json.dumps({"type": 1, "text": "Обнови правило"})),
            (f"bubbleId:{cid}:a1/s:0", json.dumps({"type": 2, "text": "Обновил правило."})),
            (f"composerData:{paths}", json.dumps({
                "composerId": paths,
                "name": "Путь из composerData",
                "fullConversationHeadersOnly": [],
                "originalFileStates": {self.FILE: {"content": "<?php"}},
            })),
            (f"composerConvHeaders:{paths}:000000", json.dumps([
                {"bubbleId": "u", "type": 1},
                {"bubbleId": "a", "type": 2},
            ])),
            (f"bubbleId:{paths}:u", json.dumps({"type": 1, "text": "Где файл"})),
            (f"bubbleId:{paths}:a", json.dumps({"type": 2, "text": "В admin/src"})),
        ])
        rec = found[cid]
        self.assertEqual(rec.title, "Один кусок")
        self.assertEqual(rec.body, "Пользователь: Обнови правило\n\nCursor: Обновил правило.")
        self.assertEqual(rec.started_at, "2026-12-16T15:55:36Z")
        self.assertEqual(rec.updated_at, "2026-12-16T16:01:00Z")
        # .cursor в заголовке важнее файла из composerData: корень воркспейса, не подпапка src.
        self.assertEqual(rec.project.replace("\\", "/").casefold(), self.ROOT)
        # Части без toolDisplayPath не затирают пути, которые остались в composerData.
        self.assertEqual(
            found[paths].project.replace("\\", "/").casefold(),
            "c:/inetpub/wwwroot/fujitravel_8.3/admin/src",
        )

    def test_several_parts_keep_suffix_order(self):
        cid = "new-many"
        newline_id = "asst\nid"
        found = self.parse([
            (f"composerData:{cid}", json.dumps({
                "composerId": cid,
                "name": "Длинный",
                "fullConversationHeadersOnly": [],
            })),
            (f"composerConvHeaders:{cid}:000002", json.dumps([
                {"bubbleId": "u2", "type": 1},
                "мусор",
            ])),
            (f"composerConvHeaders:{cid}:000001", "{не json"),
            (f"composerConvHeaders:{cid}:bogus", json.dumps({"bubbleId": "nope", "type": 1})),
            (f"composerConvHeaders:{cid}:000000", json.dumps([
                {"bubbleId": "u1", "type": 1, "grouping": {"hasText": True}},
                {"bubbleId": newline_id, "type": 2},
            ])),
            (f"bubbleId:{cid}:u1", json.dumps({"type": 1, "text": "Первый вопрос"})),
            (f"bubbleId:{cid}:{newline_id}", json.dumps({"type": 2, "text": "Первый ответ"})),
            (f"bubbleId:{cid}:u2", json.dumps({"type": 1, "text": "Второй вопрос"})),
        ])
        self.assertEqual(
            found[cid].body,
            "Пользователь: Первый вопрос\n\nCursor: Первый ответ\n\nПользователь: Второй вопрос",
        )
        self.assertNotIn("мусор", found[cid].body)

    def test_empty_list_without_parts_keeps_old_fallbacks(self):
        old = "old-headers"
        inline = "old-inline"
        draft = "draft-empty"
        found = self.parse([
            (f"composerData:{old}", json.dumps({
                "composerId": old,
                "name": "Старый список",
                "fullConversationHeadersOnly": [
                    {"bubbleId": "u", "type": 1},
                    {"bubbleId": "a", "type": 2},
                ],
            })),
            (f"bubbleId:{old}:u", json.dumps({"type": 1, "text": "Как в декабре"})),
            (f"bubbleId:{old}:a", json.dumps({"type": 2, "text": "Так и читаем"})),
            (f"composerData:{inline}", json.dumps({
                "composerId": inline,
                "fullConversationHeadersOnly": [],
                "conversation": [
                    {"type": 1, "text": "Текст прямо в composerData"},
                    {"type": 2, "text": "И ответ тоже"},
                ],
            })),
            (f"composerData:{draft}", json.dumps({
                "composerId": draft,
                "name": "",
                "fullConversationHeadersOnly": [],
            })),
        ])
        self.assertEqual(set(found), {old, inline})
        self.assertIn("Как в декабре", found[old].body)
        self.assertIn("Так и читаем", found[old].body)
        self.assertEqual(found[inline].title, "Текст прямо в composerData")
        self.assertIn("И ответ тоже", found[inline].body)

    def test_parts_replace_stale_header_list(self):
        cid = "continued"
        found = self.parse([
            (f"composerData:{cid}", json.dumps({
                "composerId": cid,
                "name": "Продолжение",
                "fullConversationHeadersOnly": [
                    {"bubbleId": "old-user", "type": 1},
                    {"bubbleId": "only-old", "type": 1},
                    {"bubbleId": "old-ai", "type": 2},
                ],
            })),
            (f"composerConvHeaders:{cid}:000000", json.dumps([
                {"bubbleId": "old-user", "type": 1},
                {"bubbleId": "old-ai", "type": 2},
                {"bubbleId": "new-user", "type": 1},
            ])),
            (f"bubbleId:{cid}:old-user", json.dumps({"type": 1, "text": "Старый вопрос"})),
            (f"bubbleId:{cid}:only-old", json.dumps({"type": 1, "text": "Только в старом списке"})),
            (f"bubbleId:{cid}:old-ai", json.dumps({"type": 2, "text": "Старый ответ"})),
            (f"bubbleId:{cid}:new-user", json.dumps({"type": 1, "text": "Новый вопрос после 15 декабря"})),
            (f"bubbleId:{cid}:dropped", json.dumps({"type": 1, "text": "Этого пузыря нет в частях"})),
        ])
        self.assertIn("Старый вопрос", found[cid].body)
        self.assertIn("Новый вопрос после 15 декабря", found[cid].body)
        self.assertNotIn("Только в старом списке", found[cid].body)
        self.assertNotIn("Этого пузыря нет в частях", found[cid].body)

    def test_workspace_storage_beats_conv_header_path(self):
        tmp = Path(tempfile.mkdtemp())
        user = tree(tmp)
        path = user / "globalStorage" / "state.vscdb"
        conn = sqlite3.connect(path)
        row = conn.execute("SELECT value FROM cursorDiskKV WHERE key = ?", (f"composerData:{CID}",)).fetchone()
        data = json.loads(row[0])
        data["fullConversationHeadersOnly"] = []
        conn.execute("UPDATE cursorDiskKV SET value = ? WHERE key = ?", (json.dumps(data), f"composerData:{CID}"))
        conn.execute(
            "INSERT INTO cursorDiskKV (key, value) VALUES (?, ?)",
            (f"composerConvHeaders:{CID}:000000", json.dumps([
                {"bubbleId": "u", "type": 1, "grouping": {"toolDisplayPath": self.WIN}},
                {"bubbleId": "a", "type": 2},
            ])),
        )
        conn.commit()
        conn.close()
        found = {rec.external_id: rec for rec in CursorConnector(cursor_cfg(tmp, user)).parse(path)}
        self.assertIn("Поправь шапку в nidera", found[CID].body)
        self.assertEqual(project_key(found[CID].project), ("nidera", "nidera"))


class CursorProfileTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "каталог Cursor на Windows берётся из APPDATA")
    def test_cyrillic_profile_uses_appdata(self):
        home = Path(tempfile.mkdtemp()) / "\u0410\u043b\u0435\u043a\u0441\u0435\u0439"
        appdata = home / "AppData" / "Roaming"
        env = {"USERPROFILE": str(home), "APPDATA": str(appdata), "BRAIN_CURSOR_USER": ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(cursor_mod.Path, "home", return_value=home):
            found = cursor_mod.default_cursor_user()
        self.assertEqual(found, appdata / "Cursor" / "User")


if __name__ == "__main__":
    unittest.main()
