"""SQLite backing store for chats, messages and reminders.

One connection shared across threads (``check_same_thread=False``) with a
single re-entrant lock around every query.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from uuid import uuid4

from kova import project_pins
from kova.chat_appearance import normalize_colour, normalize_icon
from kova.modes import DEFAULT_MODE, MODES
from kova.permissions import PERMISSIONS

#: ``update_chat`` default meaning "leave this field alone" (``None`` clears
#: an appearance field, so it cannot double as "absent").
_UNSET: object = object()

#: The three chat kinds (design 2.3): today's chat, a direct chat with one bot,
#: and a group. A direct bot chat names exactly one bot; the others name none.
CHAT_KINDS = ("chat", "bot", "group")
MAX_GROUP_MEMBERS = 8

# SQLite schema migrations must not race when worker threads lazily open the
# same database (for example, two first egress observations in parallel).
_STORE_SCHEMA_LOCK = threading.RLock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_WORD = re.compile(r"\w+", re.UNICODE)
# Attachment ids are uuid4().hex. Matching the whole token avoids keeping a
# file because its id happens to appear inside an unrelated hex string.
_ATTACHMENT_ID = re.compile(r"\b[0-9a-f]{32}\b")

#: Messages the search index covers. Tool calls and tool output never match.
SEARCH_ROLES = ("user", "assistant")


def _search_terms(query: str) -> list[str]:
    """Query words, de-duplicated and capped, safe to put in an FTS query."""
    terms: list[str] = []
    seen: set[str] = set()
    for word in _WORD.findall(query or ""):
        key = word.casefold()
        if key not in seen:
            seen.add(key)
            terms.append(word)
        if len(terms) == 12:
            break
    return terms


def _like_pattern(term: str) -> str:
    """A ``%term%`` LIKE pattern with wildcards in the term escaped."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _clean_snippet(text: str) -> str:
    """One readable line: collapse whitespace FTS or a message may contain."""
    return " ".join((text or "").split())


_PREVIEW_FENCE = re.compile(r"```[^\n]*\n?")
_PREVIEW_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_PREVIEW_LINE_MARK = re.compile(r"(?m)^[ \t]{0,3}(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+|\d+[.)][ \t]+)")
_PREVIEW_STRONG = re.compile(r"(\*\*|__|~~)(.+?)\1")
_PREVIEW_EMPHASIS = re.compile(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])")


def _plain_preview(text: str) -> str:
    """A message as one plain line for an inbox row: Markdown marks removed."""
    text = _PREVIEW_FENCE.sub(" ", text or "")
    text = _PREVIEW_LINK.sub(r"\1", text)
    text = _PREVIEW_LINE_MARK.sub("", text)
    text = _PREVIEW_STRONG.sub(r"\2", text)
    text = _PREVIEW_EMPHASIS.sub(r"\1", text)
    return _clean_snippet(text.replace("`", ""))


def _fts5_available(conn: sqlite3.Connection) -> bool:
    """Whether this SQLite build has the FTS5 extension compiled in."""
    try:
        conn.execute("CREATE VIRTUAL TABLE temp._fts5_probe USING fts5(x)")
        conn.execute("DROP TABLE temp._fts5_probe")
        return True
    except sqlite3.OperationalError:
        return False


def _first_per_chat(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Keep only the first (best-ranked) match for each chat."""
    seen: set[str] = set()
    kept: list[sqlite3.Row] = []
    for row in rows:
        if row["chat_id"] in seen:
            continue
        seen.add(row["chat_id"])
        kept.append(row)
    return kept


def _like_snippet(content: str, terms: list[str], before: int = 60, after: int = 100) -> str:
    """A short window around the first hit in ``content``."""
    lower = content.lower()
    hits = [
        (position, term)
        for term in terms
        if (position := lower.find(term.lower())) != -1
    ]
    if not hits:
        return _clean_snippet(content[: before + after])
    position, term = min(hits, key=lambda hit: hit[0])
    start = max(0, position - before)
    end = min(len(content), position + len(term) + after)
    body = _clean_snippet(content[start:end])
    return ("…" if start else "") + body + ("…" if end < len(content) else "")


def _chat_scoped(method):
    """Route chat data to RAM, including late writes after an incognito closes.

    The reserved id namespace prevents an orphaned queue/turn from ever falling
    back to the persistent connection. No connection swapping or global state.
    """
    @wraps(method)
    def routed(self, chat_id, *args, **kwargs):
        if chat_id and self.is_ephemeral(chat_id) and not self._memory_only:
            return method(self._temporary_store(), chat_id, *args, **kwargs)
        return method(self, chat_id, *args, **kwargs)
    return routed


#: Per-answer usage columns on ``messages`` (#75), all nullable.
USAGE_COLUMNS = {
    "prompt_tokens": "INTEGER",
    "completion_tokens": "INTEGER",
    "usage_estimated": "INTEGER",
    "ms_first_token": "INTEGER",
    "ms_generation": "INTEGER",
    "ms_total": "INTEGER",
    "cost_usd": "REAL",
    "usage_local": "INTEGER",
    "usage_model": "TEXT",
    "usage_provider": "TEXT",
}


def _usage_dict(row) -> dict:
    from kova.usage import tokens_per_second
    return {
        "prompt_tokens": row["prompt_tokens"],
        "completion_tokens": row["completion_tokens"],
        "estimated": bool(row["usage_estimated"]),
        "ms_first_token": row["ms_first_token"],
        "ms_generation": row["ms_generation"],
        "ms_total": row["ms_total"],
        "tokens_per_second": tokens_per_second(row["completion_tokens"] or 0, row["ms_generation"]),
        "cost_usd": row["cost_usd"],
        "local": bool(row["usage_local"]),
        "model": row["usage_model"],
        **({"provider": row["usage_provider"]} if row["usage_provider"] else {}),
    }


@dataclass
class Store:
    path: Path
    default_cwd: str | None = None

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self._memory_only = str(self.path) == ":memory:"
        self._temporary = None
        if not self._memory_only:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        # Give another process time to finish a short schema/data transaction
        # rather than failing immediately during concurrent first-run startup.
        self._conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self._conn.execute("PRAGMA temp_store = MEMORY")
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.fts_enabled = False
        # The per-instance query lock cannot protect two Store objects opening
        # the same file at once. Serialize schema creation/migrations in-process.
        with _STORE_SCHEMA_LOCK:
            self._create_tables()
            if not self._memory_only:
                self._setup_fts()

    @staticmethod
    def is_ephemeral(chat_id: str) -> bool:
        """The reserved incognito namespace is never allowed onto disk."""
        return chat_id.startswith("incognito-")

    def _temporary_store(self) -> Store:
        with self._lock:
            if self._temporary is None:
                self._temporary = Store(Path(":memory:"), self.default_cwd)
            return self._temporary

    def drop_ephemeral(self) -> None:
        """Discard all incognito state at shutdown, without touching the disk."""
        with self._lock:
            if self._temporary is not None:
                self._temporary._conn.close()
                self._temporary = None

    @_chat_scoped
    def record_egress(self, chat_id: str | None = None, **metadata) -> dict:
        """Persist an allowlisted metadata row, never a request or response body."""
        fields = ('kind', 'host', 'provider', 'model', 'local', 'resolved_ip',
                  'bytes_in', 'bytes_out', 'tokens_in', 'tokens_out', 'status')
        row = {key: metadata[key] for key in fields}
        row.update(chat_id=chat_id, created=_utc_now_iso())
        with self._lock, self._conn:
            cursor = self._conn.execute(
                'INSERT INTO egress (' + ','.join(row) + ') VALUES (' +
                ','.join('?' for _ in row) + ')', tuple(row.values()))
            row['id'] = cursor.lastrowid
        return row

    def egress_report(self, days: int = 30, chat_id: str | None = None) -> dict:
        """Bounded timeline and complete grouped totals for the requested interval."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        where, values = 'created >= ?', [cutoff]
        if chat_id is not None:
            where += ' AND chat_id = ?'
            values.append(chat_id)
        with self._lock:
            rows = [dict(row) for row in self._conn.execute(
                f'SELECT * FROM egress WHERE {where} ORDER BY id DESC LIMIT 1000', values)]
            groups = [dict(row) for row in self._conn.execute(
                'SELECT substr(created,1,10) AS day, provider, host, kind, local, '
                'COUNT(*) AS requests, SUM(bytes_in) AS bytes_in, SUM(bytes_out) AS bytes_out, '
                'SUM(tokens_in) AS tokens_in, SUM(tokens_out) AS tokens_out '
                f'FROM egress WHERE {where} GROUP BY day, provider, host, kind, local '
                'ORDER BY day DESC, provider, host, kind', values)]
            count = self._conn.execute(f'SELECT COUNT(*) FROM egress WHERE {where}', values).fetchone()[0]
        for row in [*rows, *groups]:
            row['local'] = bool(row['local'])
        return {'days': days, 'items': rows, 'groups': groups, 'requests': count,
                'truncated': count > len(rows), 'bytes_out': sum(g['bytes_out'] for g in groups),
                'bytes_in': sum(g['bytes_in'] for g in groups)}

    # -- schema -----------------------------------------------------------
    def _create_tables(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS egress (
                id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT NOT NULL,
                chat_id TEXT, kind TEXT NOT NULL, host TEXT NOT NULL,
                provider TEXT NOT NULL, model TEXT NOT NULL, local INTEGER NOT NULL,
                resolved_ip TEXT NOT NULL, bytes_in INTEGER NOT NULL, bytes_out INTEGER NOT NULL,
                tokens_in INTEGER, tokens_out INTEGER, status TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS egress_created ON egress(created);
            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY, chat_id TEXT NOT NULL, name TEXT NOT NULL,
                mime TEXT NOT NULL, size INTEGER NOT NULL, pages INTEGER,
                sha256 TEXT NOT NULL, path TEXT NOT NULL, created TEXT,
                used INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, instructions TEXT NOT NULL,
                cwd TEXT, created TEXT NOT NULL, updated TEXT NOT NULL,
                colour TEXT, icon TEXT, model TEXT,
                files TEXT NOT NULL DEFAULT '[]',
                memory_scope INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS chats (
                id TEXT PRIMARY KEY,
                title TEXT,
                created TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'work',
                web INTEGER NOT NULL DEFAULT 1,
                pinned INTEGER NOT NULL DEFAULT 0,
                model TEXT,
                reasoning_effort TEXT,
                project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                kind TEXT NOT NULL DEFAULT 'chat',
                bot_id TEXT,
                group_settings TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS chat_members (
                chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                bot_id TEXT NOT NULL,
                position INTEGER NOT NULL,
                muted INTEGER NOT NULL DEFAULT 0,
                settings TEXT NOT NULL DEFAULT '{}',
                joined TEXT NOT NULL,
                PRIMARY KEY (chat_id, bot_id)
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT,
                tool_calls TEXT,
                tool_call_id TEXT,
                created TEXT,
                turn_model TEXT,
                turn_id TEXT,
                variant INTEGER NOT NULL DEFAULT 1,
                active INTEGER NOT NULL DEFAULT 1,
                author TEXT,
                author_name TEXT,
                bot_turn_id TEXT,
                hop INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS message_attachments (
                message_id INTEGER NOT NULL,
                attachment_id TEXT NOT NULL,
                name TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (message_id, attachment_id)
            );
            CREATE TABLE IF NOT EXISTS chat_compactions (
                chat_id TEXT PRIMARY KEY, cutoff INTEGER NOT NULL, summary TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reminder_at TEXT NOT NULL,
                text TEXT NOT NULL,
                done INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS checkpoints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                created TEXT NOT NULL,
                label TEXT,
                root TEXT NOT NULL,
                files TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS queued_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                text TEXT NOT NULL,
                model TEXT,
                created TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT NOT NULL,
                kind TEXT NOT NULL,
                before TEXT,
                after TEXT,
                chat_id TEXT,
                detail TEXT,
                scope TEXT,
                undone INTEGER NOT NULL DEFAULT 0,
                created TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_diary (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,
                entry TEXT NOT NULL,
                created TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memory_reviews (
                chat_id TEXT PRIMARY KEY,
                turns INTEGER NOT NULL,
                created TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS share_drafts (
                chat_id TEXT PRIMARY KEY
            );
            """
        )
        # Serialize schema inspection and ALTER TABLE operations across
        # concurrent Store instances sharing this database. Without the write
        # reservation, two initializers can both observe a missing column and
        # race to add it, producing "duplicate column name".
        self._conn.execute("BEGIN IMMEDIATE")
        # Older databases predate message timestamps; add and backfill them so
        # ``list_chats`` can show when a chat was last used.
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(attachments)")}
        if "created" not in columns:
            self._conn.execute("ALTER TABLE attachments ADD COLUMN created TEXT")
        if "used" not in columns:
            self._conn.execute("ALTER TABLE attachments ADD COLUMN used INTEGER NOT NULL DEFAULT 0")
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(messages)")}
        if "created" not in columns:
            self._conn.execute("ALTER TABLE messages ADD COLUMN created TEXT")
        if "turn_model" not in columns:
            self._conn.execute("ALTER TABLE messages ADD COLUMN turn_model TEXT")
        # A turn is one user message and every round under it. Retry and edit
        # keep earlier attempts as inactive variants instead of deleting them
        # (#188), so the transcript can flip between them later.
        if "turn_id" not in columns:
            self._conn.execute("ALTER TABLE messages ADD COLUMN turn_id TEXT")
        if "variant" not in columns:
            self._conn.execute("ALTER TABLE messages ADD COLUMN variant INTEGER NOT NULL DEFAULT 1")
        if "active" not in columns:
            self._conn.execute("ALTER TABLE messages ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
            self._backfill_turn_ids()
        self._conn.execute(
            "UPDATE messages SET created = "
            "(SELECT created FROM chats WHERE chats.id = messages.chat_id) "
            "WHERE created IS NULL"
        )
        # Usage of one answer (#75): nullable, only set on a turn's final reply.
        for name, definition in USAGE_COLUMNS.items():
            if name not in columns:
                self._conn.execute(f"ALTER TABLE messages ADD COLUMN {name} {definition}")
        # Who wrote a row (design 2.4). NULL is the user and the default
        # assistant, so every row written before bots existed is already right.
        for name, definition in (
            ("author", "TEXT"),
            ("author_name", "TEXT"),
            ("bot_turn_id", "TEXT"),
            ("hop", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                self._conn.execute(f"ALTER TABLE messages ADD COLUMN {name} {definition}")
        # Same for chat modes and the web-search toggle; existing chats keep
        # today's behaviour (work mode, web on).
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(chats)")}
        if "mode" not in columns:
            self._conn.execute(f"ALTER TABLE chats ADD COLUMN mode TEXT NOT NULL DEFAULT '{DEFAULT_MODE}'")
        for setting in ("model", "reasoning_effort"):
            if setting not in columns:
                self._conn.execute(f"ALTER TABLE chats ADD COLUMN {setting} TEXT")
        if "web" not in columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN web INTEGER NOT NULL DEFAULT 1")
        if "permission" not in columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN permission TEXT NOT NULL DEFAULT 'manual'")
        # A message a paired phone queued keeps that phone's capabilities (#229);
        # NULL means the computer queued it.
        queued_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(queued_messages)")}
        if "capabilities" not in queued_columns:
            self._conn.execute("ALTER TABLE queued_messages ADD COLUMN capabilities TEXT")
            # Rows queued before this column existed may come from a phone, and
            # nothing records which. Treat them as a phone's with the least
            # authority, so no client ever runs them as local input.
            self._conn.execute("UPDATE queued_messages SET capabilities = ?", (json.dumps(["chat"]),))
        # A chat a paired phone wrote in keeps that phone's limits for every
        # later turn, whoever sends it (#229); NULL means no limit.
        chat_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(chats)")}
        if "capabilities" not in chat_columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN capabilities TEXT")
        if "cwd" not in columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN cwd TEXT")
        self._conn.execute("UPDATE chats SET cwd = ? WHERE cwd IS NULL", (self.default_cwd or str(Path.home() / "Kova Files"),))
        if "plan" not in columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN plan TEXT NOT NULL DEFAULT '[]'")
        # Per-chat colour and icon (#213): nullable, so older databases keep
        # working and existing chats fall back to the default sidebar look.
        appearance = {row["name"] for row in self._conn.execute("PRAGMA table_info(chats)")}
        if "colour" not in appearance:
            self._conn.execute("ALTER TABLE chats ADD COLUMN colour TEXT")
        if "icon" not in appearance:
            self._conn.execute("ALTER TABLE chats ADD COLUMN icon TEXT")
        # Pinned chats stay at the top of the sidebar (#195); cosmetic and local,
        # so an existing database keeps every chat and gains an unpinned flag.
        if "pinned" not in columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        if "project_id" not in columns:
            self._conn.execute(
                "ALTER TABLE chats ADD COLUMN project_id TEXT REFERENCES projects(id) ON DELETE SET NULL"
            )
        # Three chat kinds (design 2.3): today's chat, a direct chat with one
        # bot, and a group. Every existing chat is exactly today's kind.
        if "kind" not in columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN kind TEXT NOT NULL DEFAULT 'chat'")
        if "bot_id" not in columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN bot_id TEXT")
        if "group_settings" not in columns:
            self._conn.execute("ALTER TABLE chats ADD COLUMN group_settings TEXT NOT NULL DEFAULT '{}'")
        # A project's colour, icon and default model (#196) are nullable, so an
        # older database keeps its projects with the default look and model.
        project_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(projects)")}
        for name in ("colour", "icon", "model"):
            if name not in project_columns:
                self._conn.execute(f"ALTER TABLE projects ADD COLUMN {name} TEXT")
        # Pinned files are references only (#196): an existing project gains an
        # empty list and its instructions, folder and look are untouched.
        if "files" not in project_columns:
            self._conn.execute("ALTER TABLE projects ADD COLUMN files TEXT NOT NULL DEFAULT '[]'")
        # Project memory is opt-in and off for every existing project (#196).
        if "memory_scope" not in project_columns:
            self._conn.execute(
                "ALTER TABLE projects ADD COLUMN memory_scope INTEGER NOT NULL DEFAULT 0"
            )
        # Jobs share the reminders table: a job is a row with kind 'job', a repeat
        # schedule and either a shell command or a prompt. One table, one loop.
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(reminders)")}
        for name, definition in (
            ("kind", "TEXT NOT NULL DEFAULT 'reminder'"),
            ("schedule", "TEXT"),
            ("command", "TEXT"),
            ("prompt", "TEXT"),
            ("chat_id", "TEXT"),
            ("idle_only", "INTEGER NOT NULL DEFAULT 0"),
            ("runs", "INTEGER NOT NULL DEFAULT 0"),
            ("last_run", "TEXT"),
        ):
            if name not in columns:
                self._conn.execute(f"ALTER TABLE reminders ADD COLUMN {name} {definition}")
        # A revision made in a project scope records which project, so undo
        # restores the right store even when two projects use the same slug.
        revisions = {row["name"] for row in self._conn.execute("PRAGMA table_info(memory_revisions)")}
        if "scope" not in revisions:
            self._conn.execute("ALTER TABLE memory_revisions ADD COLUMN scope TEXT")
        self._conn.commit()

    def _backfill_turn_ids(self) -> None:
        """Give older rows the turn and variant they were written under.

        A message before the first user message gets a turn of its own so every
        stored row has a stable group; nothing is reordered or dropped.
        """
        turn_id = None
        for row in self._conn.execute("SELECT id, role FROM messages ORDER BY id").fetchall():
            if row["role"] == "user" or turn_id is None:
                turn_id = uuid4().hex
            self._conn.execute(
                "UPDATE messages SET turn_id = ?, variant = 1, active = 1 WHERE id = ?",
                (turn_id, row["id"]),
            )

    def _backfill_chat_turns(self, chat_id: str) -> None:
        """Give imported rows a turn before they are read as a transcript."""
        turn_id = None
        for row in self._conn.execute(
            "SELECT id, role, turn_id FROM messages WHERE chat_id = ? ORDER BY id",
            (chat_id,),
        ).fetchall():
            if row["turn_id"]:
                turn_id = row["turn_id"]
                continue
            if row["role"] == "user" or turn_id is None:
                turn_id = uuid4().hex
            self._conn.execute("UPDATE messages SET turn_id = ? WHERE id = ?",
                               (turn_id, row["id"]))

    def _setup_fts(self) -> None:
        """Create (or migrate) the full-text index and keep it in sync.

        FTS5 is optional: SQLite builds without it fall back to LIKE search.
        The table stores its own copy of the messages it indexes, so older
        databases get every existing message back-filled once. Triggers keep
        inserts and deletes aligned, and only user/assistant text is indexed.
        """
        self.fts_enabled = False
        if not _fts5_available(self._conn):
            return
        try:
            self._conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts "
                "USING fts5(content, chat_id UNINDEXED, role UNINDEXED)"
            )
            # Recreate the triggers so a database made before alternatives
            # stops indexing a reply the moment it is archived.
            for name in ("messages_fts_ai", "messages_fts_ad", "messages_fts_au"):
                self._conn.execute(f"DROP TRIGGER IF EXISTS {name}")
            self._conn.executescript(
                """
                CREATE TRIGGER messages_fts_ai AFTER INSERT ON messages
                WHEN NEW.role IN ('user', 'assistant') AND NEW.content IS NOT NULL
                     AND NEW.active = 1
                BEGIN
                    INSERT INTO messages_fts(rowid, content, chat_id, role)
                    VALUES (NEW.id, NEW.content, NEW.chat_id, NEW.role);
                END;
                CREATE TRIGGER messages_fts_ad AFTER DELETE ON messages
                BEGIN
                    DELETE FROM messages_fts WHERE rowid = OLD.id;
                END;
                CREATE TRIGGER messages_fts_au AFTER UPDATE ON messages
                BEGIN
                    DELETE FROM messages_fts WHERE rowid = OLD.id;
                    INSERT INTO messages_fts(rowid, content, chat_id, role)
                    SELECT NEW.id, NEW.content, NEW.chat_id, NEW.role
                    WHERE NEW.role IN ('user', 'assistant') AND NEW.content IS NOT NULL
                          AND NEW.active = 1;
                END;
                """
            )
            self._conn.execute(
                "INSERT INTO messages_fts(rowid, content, chat_id, role) "
                "SELECT m.id, m.content, m.chat_id, m.role FROM messages m "
                "WHERE m.role IN ('user', 'assistant') AND m.content IS NOT NULL "
                "AND m.active = 1 "
                "AND NOT EXISTS (SELECT 1 FROM messages_fts f WHERE f.rowid = m.id)"
            )
            self._conn.execute(
                "DELETE FROM messages_fts WHERE rowid IN "
                "(SELECT id FROM messages WHERE active = 0)"
            )
            self._conn.commit()
            self.fts_enabled = True
        except sqlite3.OperationalError:
            # No FTS5 in this SQLite: remove any half-built pieces and use LIKE.
            self._conn.rollback()
            for statement in (
                "DROP TRIGGER IF EXISTS messages_fts_ai",
                "DROP TRIGGER IF EXISTS messages_fts_ad",
                "DROP TRIGGER IF EXISTS messages_fts_au",
                "DROP TABLE IF EXISTS messages_fts",
            ):
                try:
                    self._conn.execute(statement)
                except sqlite3.OperationalError:
                    pass
            self._conn.commit()
            self.fts_enabled = False

    # -- projects ---------------------------------------------------------
    @staticmethod
    def _project(row: sqlite3.Row) -> dict:
        """One project row as a dict, with pins decoded and the scope flag a boolean."""
        project = dict(row)
        try:
            files = json.loads(project.get("files") or "[]")
        except (TypeError, ValueError):
            files = []
        project["files"] = [path for path in files if isinstance(path, str)] if isinstance(files, list) else []
        project["memory_scope"] = bool(project.get("memory_scope"))
        return project

    def list_projects(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM projects ORDER BY name COLLATE NOCASE, id")
            return [self._project(row) for row in rows]

    def get_project(self, project_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._project(row) if row else None

    def create_project(self, name: str, instructions: str = "", cwd: str | None = None, *,
                       colour: str | None = None, icon: str | None = None,
                       model: str | None = None, files: list[str] | None = None,
                       memory_scope: bool = False) -> dict:
        """A new project. ``colour``/``icon`` use the chat appearance keys (#213)."""
        timestamp = _utc_now_iso()
        pinned = list(files or [])
        project = {"id": uuid4().hex[:12], "name": name, "instructions": instructions,
                   "cwd": cwd, "created": timestamp, "updated": timestamp,
                   "colour": normalize_colour(colour), "icon": normalize_icon(icon),
                   "model": model or None, "files": pinned,
                   "memory_scope": bool(memory_scope)}
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO projects (id, name, instructions, cwd, created, updated, "
                "colour, icon, model, files, memory_scope) "
                "VALUES (:id, :name, :instructions, :cwd, :created, :updated, "
                ":colour, :icon, :model, :files, :memory_scope)",
                {**project, "files": json.dumps(pinned),
                 "memory_scope": 1 if memory_scope else 0}
            )
        return project

    def update_project(self, project_id: str, *, name: str | None = None,
                       instructions: str | None = None, cwd: str | None = _UNSET,
                       colour: str | None = _UNSET, icon: str | None = _UNSET,
                       model: str | None = _UNSET, files: list[str] | None = _UNSET,
                       memory_scope: bool | None = _UNSET) -> dict | None:
        """Change a project; ``_UNSET`` leaves a field alone and ``None`` clears it."""
        changes: dict = {"updated": _utc_now_iso()}
        if name is not None:
            changes["name"] = name
        if instructions is not None:
            changes["instructions"] = instructions
        if cwd is not _UNSET:
            changes["cwd"] = cwd
        if colour is not _UNSET:
            changes["colour"] = normalize_colour(colour)
        if icon is not _UNSET:
            changes["icon"] = normalize_icon(icon)
        if model is not _UNSET:
            changes["model"] = model or None
        if files is not _UNSET:
            changes["files"] = json.dumps(list(files or []))
        if memory_scope is not _UNSET:
            changes["memory_scope"] = 1 if memory_scope else 0
        assignments = ", ".join(f"{field} = ?" for field in changes)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE projects SET {assignments} WHERE id = ?",
                               (*changes.values(), project_id))
            return self.get_project(project_id)

    def move_chat(self, chat_id: str, project_id: str | None) -> bool:
        """Put a saved chat in a project, or take it out with ``None``.

        Only membership changes: the chat keeps its working folder, model and
        settings, and from its next turn reads the new project's instructions.
        Returns False for an unknown chat; raises ``LookupError`` for an unknown
        project and ``ValueError`` for an incognito chat.
        """
        if self.is_ephemeral(chat_id) or self._memory_only:
            raise ValueError("Incognito chats cannot belong to a project.")
        with self._lock, self._conn:
            if project_id is not None and self.get_project(project_id) is None:
                raise LookupError("project not found")
            return self._conn.execute("UPDATE chats SET project_id = ? WHERE id = ?",
                                      (project_id, chat_id)).rowcount > 0

    def delete_project(self, project_id: str) -> bool:
        """Remove the project, ungrouping its chats without changing their cwd."""
        with self._lock, self._conn:
            return self._conn.execute("DELETE FROM projects WHERE id = ?", (project_id,)).rowcount > 0

    def import_project(self, project: dict) -> bool:
        """Insert a project from a backup, preserving its id and timestamps.

        Returns False when the id already exists, so a merging import never
        overwrites local instructions. The caller chooses the id and the
        folder, which is only meaningful on the machine being restored to.
        """
        project_id, name = project.get("id"), project.get("name")
        if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", project_id):
            # A project id becomes a folder name for its memory scope, so an
            # unsafe one from a hand-edited archive is skipped, never joined.
            return False
        if not isinstance(name, str) or not name.strip():
            raise ValueError("project has no name")
        with self._lock:
            if self.get_project(project_id) is not None:
                return False
            # The look and the instructions are cosmetic or shared text, so a
            # hand-edited archive falls back to the default look rather than
            # failing the whole restore, exactly as an imported chat does.
            try:
                colour = normalize_colour(project.get("colour"))
            except ValueError:
                colour = None
            try:
                icon = normalize_icon(project.get("icon"))
            except ValueError:
                icon = None
            instructions = project.get("instructions")
            cwd, model = project.get("cwd"), project.get("model")
            # Pins are references relative to the folder; a restore keeps only
            # the valid ones, and none when the folder did not come with it.
            pinned = project_pins.salvage(
                project.get("files"), cwd if isinstance(cwd, str) and cwd else None,
            )
            now = _utc_now_iso()
            with self._conn:
                self._conn.execute(
                    "INSERT INTO projects (id, name, instructions, cwd, created, updated, "
                    "colour, icon, model, files, memory_scope) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (project_id,
                     name.strip()[:200],
                     instructions if isinstance(instructions, str) else "",
                     cwd if isinstance(cwd, str) and cwd else None,
                     project["created"] if isinstance(project.get("created"), str) else now,
                     project["updated"] if isinstance(project.get("updated"), str) else now,
                     colour, icon,
                     model if isinstance(model, str) and model else None,
                     json.dumps(pinned),
                     1 if project.get("memory_scope") is True else 0),
                )
            return True

    # -- chats ------------------------------------------------------------
    def create_chat(self, title: str | None = None, mode: str = DEFAULT_MODE,
                    web: bool = True, permission: str = "manual", cwd: str | None = None, *,
                    ephemeral: bool = False, colour: str | None = None,
                    icon: str | None = None, model: str | None = None,
                    reasoning_effort: str | None = None, project_id: str | None = None,
                    kind: str = "chat", bot_id: str | None = None,
                    members: list[str] | None = None, group_settings: dict | None = None) -> dict:
        if (ephemeral or self._memory_only) and (kind != "chat" or bot_id is not None):
            raise ValueError("Incognito chats cannot have bots or groups.")
        if kind == "group":
            if not members or len(members) > MAX_GROUP_MEMBERS:
                raise ValueError("A group needs 1–8 members.")
            if len(members) != len(set(members)):
                raise ValueError("Group members must be unique.")
        elif members is not None or group_settings is not None:
            raise ValueError("Only group chats have members or group settings.")
        if project_id is not None and (ephemeral or self._memory_only):
            raise ValueError("Incognito chats cannot belong to a project.")
        if ephemeral and not self._memory_only:
            return self._temporary_store().create_chat(
                title or "Incognito", "chat", False, "manual", cwd, model=model,
                reasoning_effort=reasoning_effort)
        if mode not in MODES:
            raise ValueError(f"unknown mode '{mode}'")
        if permission not in PERMISSIONS:
            raise ValueError(f"unknown permission '{permission}'")
        if kind not in CHAT_KINDS:
            raise ValueError(f"unknown chat kind '{kind}'")
        bot_id = (bot_id or "").strip() or None
        if kind == "bot" and bot_id is None:
            raise ValueError("a bot chat needs a bot_id")
        if kind != "bot" and bot_id is not None:
            raise ValueError("only a bot chat may name a bot")
        colour = normalize_colour(colour)
        icon = normalize_icon(icon)
        with self._lock, self._conn:
            if project_id is not None:
                project = self.get_project(project_id)
                if project is None:
                    raise LookupError("project not found")
                cwd = cwd or project["cwd"]
            cwd = cwd or self.default_cwd or str(Path.home() / "Kova Files")
            cid = ("incognito-" if self._memory_only else "") + uuid4().hex[:12]
            created = _utc_now_iso()
            self._conn.execute(
                "INSERT INTO chats (id, title, created, mode, web, permission, cwd, colour, icon, "
                "model, reasoning_effort, project_id, kind, bot_id, group_settings) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (cid, title, created, mode, web, permission, cwd, colour, icon, model,
                 reasoning_effort, project_id, kind, bot_id, json.dumps(group_settings or {})),
            )
            if kind == "group":
                self._conn.executemany(
                    "INSERT INTO chat_members (chat_id, bot_id, position, joined) VALUES (?, ?, ?, ?)",
                    [(cid, member, position, created) for position, member in enumerate(members)],
                )
            return {"id": cid, "title": title, "created": created, "mode": mode, "web": web,
                    "permission": permission, "cwd": cwd, "colour": colour, "icon": icon,
                    "model": model, "reasoning_effort": reasoning_effort, "plan": [], "pinned": False,
                    "project_id": project_id, "kind": kind, "bot_id": bot_id,
                    **self._group_fields(cid, kind, group_settings or {}),
                    **({"ephemeral": True} if self._memory_only else {})}

    def _group_fields(self, chat_id: str, kind: str, settings: dict) -> dict:
        if kind != "group":
            return {}
        return {"group_settings": settings, "members": self.chat_members(chat_id)}

    def chat_members(self, chat_id: str) -> list[dict]:
        """Members in answer order, with only their stored overrides."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT bot_id, position, muted, settings, joined FROM chat_members "
                "WHERE chat_id = ? ORDER BY position, bot_id", (chat_id,)).fetchall()
        return [{**dict(row), "muted": bool(row["muted"]),
                 "settings": json.loads(row["settings"])} for row in rows]

    def add_chat_member(self, chat_id: str, bot_id: str) -> dict:
        with self._lock, self._conn:
            chat = self._conn.execute("SELECT kind FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if chat is None or chat["kind"] != "group":
                raise LookupError("group chat not found")
            members = self.chat_members(chat_id)
            if any(member["bot_id"] == bot_id for member in members):
                raise ValueError("This bot is already a member.")
            if len(members) >= MAX_GROUP_MEMBERS:
                raise ValueError("A group can have at most 8 members.")
            joined = _utc_now_iso()
            self._conn.execute(
                "INSERT INTO chat_members (chat_id, bot_id, position, joined) VALUES (?, ?, ?, ?)",
                (chat_id, bot_id, len(members), joined))
            return {"bot_id": bot_id, "position": len(members), "muted": False,
                    "settings": {}, "joined": joined}

    def _order_chat_members(self, chat_id: str, members: list[dict]) -> None:
        self._conn.executemany(
            "UPDATE chat_members SET position = ? WHERE chat_id = ? AND bot_id = ?",
            [(position, chat_id, member["bot_id"]) for position, member in enumerate(members)
             if member["position"] != position])

    def update_chat_member(self, chat_id: str, bot_id: str, *, muted: bool | None = None,
                           position: int | None = None, settings: dict | None = None) -> dict:
        with self._lock, self._conn:
            members = self.chat_members(chat_id)
            member = next((row for row in members if row["bot_id"] == bot_id), None)
            if member is None:
                raise LookupError("group member not found")
            if position is not None:
                if not 0 <= position < len(members):
                    raise ValueError("Position is outside the member list.")
                members.remove(member)
                members.insert(position, member)
                self._order_chat_members(chat_id, members)
                member["position"] = position
            if muted is not None:
                member["muted"] = muted
            if settings is not None:
                member["settings"] = settings
            self._conn.execute(
                "UPDATE chat_members SET muted = ?, settings = ? WHERE chat_id = ? AND bot_id = ?",
                (member["muted"], json.dumps(member["settings"]), chat_id, bot_id))
            return member

    def delete_chat_member(self, chat_id: str, bot_id: str) -> bool:
        with self._lock, self._conn:
            deleted = self._conn.execute(
                "DELETE FROM chat_members WHERE chat_id = ? AND bot_id = ?", (chat_id, bot_id))
            if deleted.rowcount:
                self._order_chat_members(chat_id, self.chat_members(chat_id))
            return bool(deleted.rowcount)

    def remove_bot_from_groups(self, bot_id: str) -> None:
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT chat_id FROM chat_members WHERE bot_id = ?", (bot_id,)).fetchall()
            self._conn.execute("DELETE FROM chat_members WHERE bot_id = ?", (bot_id,))
            for row in rows:
                chat_id = row["chat_id"]
                self._order_chat_members(chat_id, self.chat_members(chat_id))

    def fork_chat(self, chat_id: str, *, through: int | None = None) -> dict | None:
        """Clone a conversation, optionally ending at a particular reply."""
        if self.is_ephemeral(chat_id):
            raise ValueError("Incognito chats cannot be forked or exported.")
        with self._lock:
            source = self._conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if source is None:
                return None
            rows = self._conn.execute(
                "SELECT id, role, content, tool_calls, tool_call_id, created, "
                "COALESCE(turn_model, usage_model) AS turn_model, turn_id, variant, "
                "author, author_name, bot_turn_id, hop FROM messages "
                "WHERE chat_id = ? AND active = 1 AND (? IS NULL OR id <= ?) ORDER BY id",
                (chat_id, through, through)).fetchall()
            if through is not None:
                if not rows or rows[-1]["id"] != through:
                    return None
                reply = rows[-1]
                if (reply["role"] != "assistant" or not reply["content"]
                        or json.loads(reply["tool_calls"] or "null")):
                    return None
            links = self._conn.execute(
                "SELECT ma.message_id, ma.attachment_id, ma.name, ma.position "
                "FROM message_attachments ma JOIN messages m ON m.id = ma.message_id "
                "WHERE m.chat_id = ? AND m.active = 1 AND (? IS NULL OR m.id <= ?) "
                "ORDER BY ma.message_id, ma.position",
                (chat_id, through, through)).fetchall()
            compact = self._conn.execute(
                "SELECT cutoff, summary FROM chat_compactions WHERE chat_id = ?", (chat_id,)).fetchone()
            included = {row["id"] for row in rows}
            if compact and compact["cutoff"] not in included:
                compact = None
            linked_files = {link["attachment_id"] for link in links}
            # Older turns can also refer to attachments from their content or tool arguments.
            references = "\n".join(value for row in rows for value in (row["content"], row["tool_calls"]) if value)
            if compact:
                references += "\n" + compact["summary"]
            cid, created = uuid4().hex[:12], _utc_now_iso()
            copied_dir = self.path.parent / "attachments" / cid
            try:
                attachment_ids: dict[str, str] = {}
                for attachment in self.attachments(chat_id):
                    if through is not None and attachment["id"] not in linked_files and attachment["id"] not in references:
                        continue
                    ident = uuid4().hex
                    copied_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                    path = copied_dir / (ident + Path(attachment["path"]).suffix)
                    with open(attachment["path"], "rb") as src:
                        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(fd, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                    attachment_ids[attachment["id"]] = ident
                    self._conn.execute(
                        "INSERT INTO attachments (id, chat_id, name, mime, size, pages, sha256, path, created, used) "
                        "VALUES (:id,:chat_id,:name,:mime,:size,:pages,:sha256,:path,:created,:used)",
                        {**attachment, "id": ident, "chat_id": cid, "path": str(path)})

                def remap(value: str | None) -> str | None:
                    if value is None:
                        return None
                    for old, new in attachment_ids.items():
                        value = value.replace(old, new)
                    return value

                self._conn.execute(
                    "INSERT INTO chats (id, title, created, mode, web, permission, cwd, plan, capabilities, "
                    "colour, icon, model, reasoning_effort, project_id, kind, bot_id, group_settings) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (cid, (source['title'] or 'Untitled') + ' (fork)', created, source['mode'],
                     source['web'], source['permission'], source['cwd'],
                     remap(source['plan']) if through is None else '[]',
                     source['capabilities'], source['colour'], source['icon'], source['model'],
                     source['reasoning_effort'], source['project_id'], source['kind'],
                     source['bot_id'], source['group_settings']))
                self._conn.execute(
                    "INSERT INTO chat_members (chat_id, bot_id, position, muted, settings, joined) "
                    "SELECT ?, bot_id, position, muted, settings, joined FROM chat_members WHERE chat_id = ?",
                    (cid, chat_id))
                ids = {}
                for row in rows:
                    cur = self._conn.execute(
                        "INSERT INTO messages (chat_id, role, content, tool_calls, tool_call_id, "
                        "created, turn_model, turn_id, variant, active, author, author_name, "
                        "bot_turn_id, hop) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                        (cid, row['role'], remap(row['content']), remap(row['tool_calls']),
                         row['tool_call_id'], row['created'], row['turn_model'],
                         row['turn_id'], row['variant'], row['author'], row['author_name'],
                         row['bot_turn_id'], row['hop']))
                    ids[row['id']] = cur.lastrowid
                for link in links:
                    if link['message_id'] in ids:
                        self._conn.execute(
                            "INSERT INTO message_attachments (message_id, attachment_id, name, position) VALUES (?, ?, ?, ?)",
                            (ids[link['message_id']],
                             attachment_ids.get(link['attachment_id'], link['attachment_id']),
                             link['name'], link['position']))
                if compact:
                    self._conn.execute("INSERT INTO chat_compactions (chat_id, cutoff, summary) VALUES (?, ?, ?)",
                                       (cid, ids[compact['cutoff']], remap(compact['summary'])))
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                shutil.rmtree(copied_dir, ignore_errors=True)
                raise
        return self.get_chat(cid)

    def list_chats(self, *, include_ephemeral: bool = False) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT c.id, c.title, c.created, c.mode, c.web, c.permission, c.cwd, "
                "c.colour, c.icon, c.pinned, c.project_id, c.kind, c.bot_id, c.group_settings, "
                "CASE WHEN c.kind IN ('bot', 'group') THEN ("
                " SELECT substr(recent.content, 1, 180) FROM messages AS recent"
                " WHERE recent.chat_id = c.id AND recent.active = 1"
                " AND recent.role IN ('user', 'assistant') AND length(trim(recent.content)) > 0"
                " AND (recent.tool_calls IS NULL OR recent.tool_calls = '[]')"
                " ORDER BY recent.id DESC LIMIT 1) END AS message_preview, "
                "COUNT(m.id) AS message_count, "
                "COALESCE(MAX(m.created), c.created) AS last_message "
                "FROM chats c LEFT JOIN messages m ON m.chat_id = c.id AND m.active = 1 "
                "GROUP BY c.id "
                "ORDER BY c.pinned DESC, last_message DESC, c.created DESC, c.id DESC"
            ).fetchall()
        chats = [
            {
                "id": r["id"],
                **({"ephemeral": True} if self._memory_only else {}),
                "title": r["title"],
                "created": r["created"],
                "mode": r["mode"],
                "web": bool(r["web"]),
                "permission": r["permission"],
                "cwd": r["cwd"],
                "project_id": r["project_id"],
                "kind": r["kind"],
                "bot_id": r["bot_id"],
                "colour": r["colour"],
                "icon": r["icon"],
                "pinned": bool(r["pinned"]),
                "last_message": r["last_message"],
                "message_count": r["message_count"],
                **({"message_preview": _plain_preview(r["message_preview"])}
                   if r["message_preview"] else {}),
                **self._group_fields(r["id"], r["kind"], json.loads(r["group_settings"])),
            }
            for r in rows
        ]
        if include_ephemeral and self._temporary is not None:
            chats += self._temporary.list_chats()
            # Pinned chats stay on top, current activity breaks the tie.
            chats.sort(key=lambda c: (bool(c.get("pinned")), c["last_message"], c["created"], c["id"]),
                       reverse=True)
        return chats

    @_chat_scoped
    def get_chat(self, chat_id: str, include_created: bool = False,
                 include_usage: bool = False, *, include_message_meta: bool = False,
                 include_inactive: bool = False) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, title, created, mode, web, permission, cwd, plan, capabilities, "
                "colour, icon, pinned, model, reasoning_effort, project_id, kind, bot_id, group_settings "
                "FROM chats WHERE id = ?", (chat_id,)
            ).fetchone()
            if row is not None:
                group_fields = self._group_fields(chat_id, row["kind"], json.loads(row["group_settings"]))
        if row is None:
            return None
        return {
            "id": row["id"],
            "title": row["title"],
            "created": row["created"],
            "mode": row["mode"],
            "model": row["model"],
            "reasoning_effort": row["reasoning_effort"],
            "web": bool(row["web"]),
            "permission": row["permission"],
            "cwd": row["cwd"],
            "project_id": row["project_id"],
            "kind": row["kind"],
            "bot_id": row["bot_id"],
            **group_fields,
            "colour": row["colour"],
            "icon": row["icon"],
            "pinned": bool(row["pinned"]),
            "plan": json.loads(row["plan"]),
            **({"capabilities": sorted(json.loads(row["capabilities"]))}
               if row["capabilities"] is not None else {}),
            **({"ephemeral": True} if self._memory_only else {}),
            "messages": self.get_messages(chat_id, include_created=include_created,
                                          include_usage=include_usage, include_message_meta=include_message_meta,
                                          include_inactive=include_inactive),
        }

    @_chat_scoped
    def update_chat(self, chat_id: str, title: str | None = None, mode: str | None = None,
                    web: bool | None = None, permission: str | None = None,
                    cwd: str | None = None, plan: list[dict] | None = None,
                    colour: str | None = _UNSET, icon: str | None = _UNSET,
                    pinned: bool | None = None, model: str | None = _UNSET,
                    reasoning_effort: str | None = _UNSET, group_settings: dict | None = None) -> None:
        """Change chat settings, its pin or its latest plan; ``None`` leaves a field alone.

        ``colour``/``icon`` use ``_UNSET`` for "leave alone" because ``None``
        clears them; blank strings clear them too.
        """
        if mode is not None and mode not in MODES:
            raise ValueError(f"unknown mode '{mode}'")
        if permission is not None and permission not in PERMISSIONS:
            raise ValueError(f"unknown permission '{permission}'")
        fields = {"title": title, "mode": mode, "web": web, "permission": permission, "cwd": cwd,
                  "plan": json.dumps(plan) if plan is not None else None,
                  "pinned": int(pinned) if pinned is not None else None}
        changes = {name: value for name, value in fields.items() if value is not None}
        if colour is not _UNSET:
            changes["colour"] = normalize_colour(colour)
        if icon is not _UNSET:
            changes["icon"] = normalize_icon(icon)
        if model is not _UNSET:
            changes["model"] = model
        if reasoning_effort is not _UNSET:
            changes["reasoning_effort"] = reasoning_effort
        if group_settings is not None:
            changes["group_settings"] = json.dumps(group_settings)
        if not changes:
            return
        assignments = ", ".join(f"{name} = ?" for name in changes)
        with self._lock:
            self._conn.execute(
                f"UPDATE chats SET {assignments} WHERE id = ?", (*changes.values(), chat_id)
            )
            self._conn.commit()

    @_chat_scoped
    def set_title(self, chat_id: str, title: str) -> None:
        self.update_chat(chat_id, title=title)

    def add_attachment(self, row: dict) -> None:
        if self.is_ephemeral(row["chat_id"]):
            raise ValueError("Incognito chats cannot keep attachments.")
        row = {"created": None, "used": 0, **row}
        with self._lock:
            self._conn.execute(
                "INSERT INTO attachments (id, chat_id, name, mime, size, pages, sha256, path, created, used) "
                "VALUES (:id,:chat_id,:name,:mime,:size,:pages,:sha256,:path,:created,:used)", row)
            self._conn.commit()

    def attachment_rows(self) -> list[dict]:
        """Every stored attachment, across all chats (for quota and cleanup)."""
        with self._lock:
            return [dict(row) for row in self._conn.execute("SELECT * FROM attachments")]

    @_chat_scoped
    def attachments(self, chat_id: str) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute("SELECT * FROM attachments WHERE chat_id = ?", (chat_id,))]

    @_chat_scoped
    def mark_attachments_used(self, chat_id: str, ids: list[str]) -> None:
        """Retain these uploads: a persisted message has taken responsibility for them."""
        unique = list(dict.fromkeys(ids))
        if not unique:
            return
        with self._lock:
            self._conn.executemany(
                "UPDATE attachments SET used = 1 WHERE chat_id = ? AND id = ?",
                [(chat_id, ident) for ident in unique])
            self._conn.commit()

    @_chat_scoped
    def add_share_draft(self, chat_id: str) -> None:
        """Remember a share's draft chat until the share is redeemed or expires.

        Share tokens deliberately live only in memory, so a restart makes every
        unredeemed draft unreachable. The journal lets the next startup find
        and remove those chats instead of leaving empty conversations behind.
        """
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO share_drafts (chat_id) VALUES (?)", (chat_id,))
            self._conn.commit()

    @_chat_scoped
    def drop_share_draft(self, chat_id: str) -> None:
        """Forget a draft journal entry once the share is handed off."""
        with self._lock:
            self._conn.execute("DELETE FROM share_drafts WHERE chat_id = ?", (chat_id,))
            self._conn.commit()

    def reap_share_drafts(self) -> list[str]:
        """Clear the journal and return draft chats with no saved messages.

        Called once at startup: every journal entry belongs to a share token
        that did not survive the restart. A draft that already has a message
        is a real conversation (a crash can land between redemption and the
        journal update), so it is kept.
        """
        with self._lock:
            ids = [row["chat_id"] for row in self._conn.execute(
                "SELECT chat_id FROM share_drafts")]
            self._conn.execute("DELETE FROM share_drafts")
            self._conn.commit()
            return [chat_id for chat_id in ids if not self._conn.execute(
                "SELECT 1 FROM messages WHERE chat_id = ? LIMIT 1", (chat_id,)).fetchone()]

    @_chat_scoped
    def referenced_attachment_ids(self, chat_id: str) -> set[str]:
        """Every attachment id a saved chat still uses.

        The explicit ``message_attachments`` link is the authoritative record.
        Older transcripts spell the id out in a message, tool call or summary;
        that scan stays as a fallback for rows created before ``used`` existed
        and for chats restored from a backup. Cleanup therefore never expires
        an upload that a saved message still references, even when a merge or an
        older database leaves ``used`` at zero.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT content, tool_calls FROM messages WHERE chat_id = ?", (chat_id,)
            ).fetchall()
            summary = self._conn.execute(
                "SELECT summary FROM chat_compactions WHERE chat_id = ?", (chat_id,)
            ).fetchone()
            # This table arrives with the name-only message link. Keep working
            # when this branch runs on a database that predates it.
            links = []
            if self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'message_attachments'"
            ).fetchone():
                links = self._conn.execute(
                    "SELECT ma.attachment_id FROM message_attachments ma "
                    "JOIN messages m ON m.id = ma.message_id WHERE m.chat_id = ?",
                    (chat_id,),
                ).fetchall()
        parts = [row[name] for row in rows for name in ("content", "tool_calls")]
        if summary is not None:
            parts.append(summary["summary"])
        found = set(_ATTACHMENT_ID.findall("\n".join(part for part in parts if part)))
        found.update(link["attachment_id"] for link in links)
        return found

    @_chat_scoped
    def delete_attachment(self, chat_id: str, ident: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT path FROM attachments WHERE chat_id = ? AND id = ?", (chat_id, ident)).fetchone()
            if row is None:
                return False
            path = Path(row['path'])
            path.unlink(missing_ok=True)
            try:
                path.parent.rmdir()
            except OSError:
                pass
            self._conn.execute("DELETE FROM attachments WHERE id = ?", (ident,))
            self._conn.commit()
            return True

    @_chat_scoped
    def delete_chat(self, chat_id: str) -> bool:
        for row in self.attachments(chat_id):
            self.delete_attachment(chat_id, row["id"])
        if not self._memory_only and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', chat_id):
            try:
                (self.path.parent / 'attachments' / chat_id).rmdir()
            except OSError:
                pass
        with self._lock:
            self._conn.execute("DELETE FROM chat_compactions WHERE chat_id = ?", (chat_id,))
            self._conn.execute("DELETE FROM share_drafts WHERE chat_id = ?", (chat_id,))
            self._conn.execute(
                "DELETE FROM message_attachments WHERE message_id IN "
                "(SELECT id FROM messages WHERE chat_id = ?)", (chat_id,))
            self._conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
            self._conn.execute("DELETE FROM checkpoints WHERE chat_id = ?", (chat_id,))
            self._conn.execute("DELETE FROM queued_messages WHERE chat_id = ?", (chat_id,))
            cur = self._conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def clear_chats(self) -> None:
        """Delete every chat and message (used by a replacing import)."""
        self.drop_ephemeral()
        for chat in self.list_chats():
            for row in self.attachments(chat["id"]):
                self.delete_attachment(chat["id"], row["id"])
        with self._lock:
            self._conn.execute("DELETE FROM chat_compactions")
            self._conn.execute("DELETE FROM share_drafts")
            self._conn.execute("DELETE FROM message_attachments")
            self._conn.execute("DELETE FROM messages")
            self._conn.execute("DELETE FROM checkpoints")
            self._conn.execute("DELETE FROM queued_messages")
            self._conn.execute("DELETE FROM chats")
            self._conn.commit()

    def clear_projects(self) -> None:
        """Delete every project (used by a replacing import).

        Chats keep their working folders; the foreign key only unsets a link.
        """
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM projects")

    def import_chat(self, chat: dict) -> bool:
        """Insert a chat and its messages, preserving ids and timestamps.

        Returns False when the chat id already exists, so a merging import
        never overwrites local history.
        """
        chat_id = chat.get("id")
        if chat.get("ephemeral") or (isinstance(chat_id, str) and self.is_ephemeral(chat_id)):
            raise ValueError("Incognito chats cannot be imported.")
        if not isinstance(chat_id, str) or not chat_id:
            raise ValueError("chat has no id")
        with self._lock:
            if self._conn.execute(
                "SELECT 1 FROM chats WHERE id = ?", (chat_id,)
            ).fetchone():
                return False
            created = chat.get("created") or _utc_now_iso()
            mode = chat.get("mode")
            if mode not in MODES:
                mode = DEFAULT_MODE
            web = chat.get("web")
            web = 1 if web is None else int(bool(web))
            # A chat a paired phone wrote in keeps that phone's limits across a
            # backup (#229). Unknown names are dropped, which only narrows it.
            limit = chat.get("capabilities")
            if limit is not None:
                from kova.pairing import CAPABILITIES
                if not isinstance(limit, list) or not all(isinstance(c, str) for c in limit):
                    raise ValueError("chat capabilities must be a list of names")
                limit = json.dumps(sorted({"chat", *(c for c in limit if c in CAPABILITIES)}))
            # A restored chat starts at Manual; backup data cannot silently
            # grant unattended command access on this machine.
            try:
                # Appearance is cosmetic: unknown names (hand-edited backup)
                # fall back to the default look instead of failing the import.
                try:
                    colour = normalize_colour(chat.get("colour"))
                except ValueError:
                    colour = None
                try:
                    icon = normalize_icon(chat.get("icon"))
                except ValueError:
                    icon = None
                # A link only survives when the project was restored too. An
                # older backup (or a hand-edited id) imports the chat ungrouped
                # instead of failing on the foreign key.
                project_id = chat.get("project_id")
                if not isinstance(project_id, str) or self.get_project(project_id) is None:
                    project_id = None
                # A bot chat keeps its author attribution and bot link, but a
                # hand-edited backup cannot invent a kind or a bot id: an
                # unknown shape imports as today's plain chat.
                kind = chat.get("kind") if chat.get("kind") in CHAT_KINDS else "chat"
                bot_id = chat.get("bot_id")
                if kind != "bot" or not isinstance(bot_id, str) or not bot_id.strip():
                    kind, bot_id = "chat", None
                self._conn.execute(
                    "INSERT INTO chats (id, title, created, mode, web, cwd, capabilities, colour, icon, pinned, model, reasoning_effort, project_id, kind, bot_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (chat_id, chat.get("title"), created, mode, web,
                     chat.get("cwd") or self.default_cwd or str(Path.home() / "Kova Files"), limit,
                     colour, icon, 1 if chat.get("pinned") else 0,
                     chat["model"] if isinstance(chat.get("model"), str) else None,
                     chat["reasoning_effort"] if isinstance(chat.get("reasoning_effort"), str) else None,
                     project_id, kind, bot_id),
                )
                for message in chat.get("messages", []):
                    if not isinstance(message, dict):
                        raise ValueError("message is not an object")
                    role = message.get("role")
                    if not isinstance(role, str) or not role:
                        raise ValueError("message has no role")
                    tool_calls = message.get("tool_calls")
                    if tool_calls is not None and not isinstance(tool_calls, str):
                        tool_calls = json.dumps(tool_calls)
                    variant = message.get("variant")
                    hop = message.get("hop")
                    cur = self._conn.execute(
                        "INSERT INTO messages "
                        "(chat_id, role, content, tool_calls, tool_call_id, created, turn_model, "
                        "turn_id, variant, active, author, author_name, bot_turn_id, hop) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            chat_id,
                            role,
                            message.get("content"),
                            tool_calls,
                            message.get("tool_call_id"),
                            message.get("created") or created,
                            message["turn_model"] if isinstance(message.get("turn_model"), str) else None,
                            message["turn_id"] if isinstance(message.get("turn_id"), str) else None,
                            int(variant) if isinstance(variant, int) and variant >= 1 else 1,
                            0 if message.get("active") is False else 1,
                            message["author"] if isinstance(message.get("author"), str) else None,
                            message["author_name"] if isinstance(message.get("author_name"), str) else None,
                            message["bot_turn_id"] if isinstance(message.get("bot_turn_id"), str) else None,
                            int(hop) if isinstance(hop, int) and hop >= 0 else 0,
                        ),
                    )
                    rows = message.get("attachments")
                    if isinstance(rows, list):
                        self._add_message_attachments(cur.lastrowid, rows)
                self._backfill_chat_turns(chat_id)
                self._conn.commit()
            except BaseException:
                self._conn.rollback()
                raise
            return True

    # -- search -----------------------------------------------------------
    def search_chats(self, query: str, limit: int = 20,
                     exclude_chat_id: str | None = None, *,
                     workspace: str | None = None) -> list[dict]:
        """Chats with a user/assistant message matching ``query``, newest first.

        Each result carries the surrounding ``snippet`` and the role of the
        message it came from. FTS5 is used when it is compiled in; otherwise
        this falls back to a case-insensitive LIKE scan of the same messages.
        ``exclude_chat_id`` drops one chat (typically the current one) before
        the result cap is applied. A workspace limits matches to its chat kinds.
        """
        terms = _search_terms(query)
        if not terms:
            return []
        with self._lock:
            if self.fts_enabled:
                match = " OR ".join(f'"{term}"*' for term in terms)
                rows = self._conn.execute(
                    """
                    SELECT m.chat_id AS chat_id,
                           m.id AS message_id,
                           messages_fts.role AS role,
                           m.author AS author,
                           snippet(messages_fts, 0, '', '', '…', 12) AS snippet
                    FROM messages_fts
                    JOIN messages m ON m.id = messages_fts.rowid
                    WHERE messages_fts MATCH ? AND m.active = 1
                    ORDER BY bm25(messages_fts)
                    """,
                    (match,),
                ).fetchall()
                rows = _first_per_chat(rows)
            else:
                where = " OR ".join("m.content LIKE ? ESCAPE '\\'" for _ in terms)
                rows = self._conn.execute(
                    f"SELECT chat_id, message_id, role, author, content AS snippet FROM ("
                    "  SELECT m.chat_id AS chat_id, m.id AS message_id, m.role AS role,"
                    "         m.author AS author, m.content AS content,"
                    "         ROW_NUMBER() OVER (PARTITION BY m.chat_id ORDER BY m.id DESC) AS rank"
                    "  FROM messages m"
                    "  WHERE m.role IN ('user', 'assistant') AND m.content IS NOT NULL"
                    "   AND m.active = 1"
                    f"   AND ({where})"
                    ") WHERE rank = 1",
                    tuple(_like_pattern(term) for term in terms),
                ).fetchall()

        chats = {chat["id"]: chat for chat in self.list_chats()}
        results: list[dict] = []
        for row in rows:
            chat = chats.get(row["chat_id"])
            if chat is None:
                continue
            bot_chat = chat["kind"] in {"bot", "group"}
            if workspace is not None and bot_chat != (workspace == "bots"):
                continue
            snippet = row["snippet"] or ""
            if not self.fts_enabled:
                snippet = _like_snippet(snippet, terms)
            results.append(
                {
                    "id": chat["id"],
                    "title": chat["title"],
                    "created": chat["created"],
                    "colour": chat["colour"],
                    "icon": chat["icon"],
                    "last_message": chat["last_message"],
                    "message_count": chat["message_count"],
                    "pinned": chat["pinned"],
                    "kind": chat["kind"],
                    "bot_id": chat["bot_id"],
                    "message_id": row["message_id"],
                    "role": row["role"],
                    "author": row["author"],
                    "snippet": _clean_snippet(snippet),
                }
            )
        results.sort(
            key=lambda r: (r["pinned"], r["last_message"] or "", r["created"] or "", r["id"]),
            reverse=True,
        )
        if exclude_chat_id is not None:
            results = [r for r in results if r["id"] != exclude_chat_id]
        return results[: max(1, limit)]

    # -- messages ---------------------------------------------------------
    def _active_turn(self, chat_id: str) -> tuple[str, int] | None:
        """The turn the next assistant or tool row belongs to."""
        row = self._conn.execute(
            "SELECT turn_id, variant FROM messages "
            "WHERE chat_id = ? AND active = 1 ORDER BY id DESC LIMIT 1",
            (chat_id,),
        ).fetchone()
        if row is None or row["turn_id"] is None:
            return None
        return row["turn_id"], row["variant"]

    @_chat_scoped
    def add_message(
        self,
        chat_id: str,
        role: str,
        content: str | None = None,
        tool_calls: list[dict] | None = None,
        tool_call_id: str | None = None,
        *,
        turn_model: str | None = None,
        created: str | None = None,
        turn_id: str | None = None,
        variant: int | None = None,
        author: str | None = None,
        author_name: str | None = None,
        bot_turn_id: str | None = None,
        hop: int = 0,
    ) -> int:
        """Store one message under a turn and variant.

        A user message without ``turn_id`` starts a new turn. Later rows follow
        the active turn unless a caller names one, so a retry or edit can write
        its new variant while the old one stays on disk.

        ``author`` names the bot that wrote an assistant or tool row; ``None``
        is the user and the default assistant, which is every row written
        before bots existed. ``author_name`` keeps the display name *at the
        time*, and ``bot_turn_id`` groups one bot reply's rows inside the user
        turn (``hop`` 0 for an answer to the user, 1+ for a hand-off).
        """
        with self._lock:
            if turn_id is None:
                current = None if role == "user" else self._active_turn(chat_id)
                if current is None:
                    turn_id = uuid4().hex
                else:
                    turn_id, inherited = current
                    variant = variant or inherited
            variant = variant or 1
            cur = self._conn.execute(
                "INSERT INTO messages "
                "(chat_id, role, content, tool_calls, tool_call_id, created, turn_model, "
                "turn_id, variant, active, author, author_name, bot_turn_id, hop) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                (
                    chat_id,
                    role,
                    content,
                    json.dumps(tool_calls) if tool_calls is not None else None,
                    tool_call_id,
                    created or _utc_now_iso(),
                    turn_model,
                    turn_id,
                    variant,
                    author,
                    author_name,
                    bot_turn_id,
                    max(0, int(hop or 0)),
                ),
            )
            if role == "user" and variant > 1:
                self._conn.execute(
                    "UPDATE messages SET active = 0 WHERE chat_id = ? AND turn_id = ? AND variant != ?",
                    (chat_id, turn_id, variant),
                )
            self._conn.commit()
            return cur.lastrowid

    def link_message_attachments(self, message_id: int, rows: list[dict]) -> None:
        """Record which uploaded files a message used, without storing their text."""
        with self._lock:
            self._add_message_attachments(message_id, rows)
            self._conn.commit()

    def _add_message_attachments(self, message_id: int, rows: list[dict]) -> None:
        for position, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            name, ident = row.get('name'), row.get('id')
            if not isinstance(name, str) or not name:
                continue
            ident = ident if isinstance(ident, str) and ident else f'import-{message_id}-{position}'
            self._conn.execute(
                "INSERT OR REPLACE INTO message_attachments "
                "(message_id, attachment_id, name, position) VALUES (?, ?, ?, ?)",
                (message_id, ident, name, position),
            )

    @_chat_scoped
    def record_usage(self, chat_id: str, message_id: int, usage: dict) -> None:
        """Store what one answer cost and how fast it was (see :mod:`kova.usage`)."""
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET prompt_tokens = ?, completion_tokens = ?, usage_estimated = ?, "
                "ms_first_token = ?, ms_generation = ?, ms_total = ?, cost_usd = ?, usage_local = ?, "
                "usage_model = ?, usage_provider = ? WHERE id = ? AND chat_id = ?",
                (int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0),
                 int(bool(usage.get("estimated"))), usage.get("ms_first_token"),
                 usage.get("ms_generation"), usage.get("ms_total"), usage.get("cost_usd"),
                 int(bool(usage.get("local"))), usage.get("model"), usage.get("provider"), message_id, chat_id),
            )
            self._conn.commit()

    def usage_rows(self, since: str) -> list[dict]:
        """Answers with usage created at or after ``since`` (UTC ISO), oldest first.

        Only the persistent database: incognito chats leave no usage behind.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT chat_id, created, prompt_tokens, completion_tokens, usage_estimated, "
                "ms_generation, cost_usd, usage_local, usage_model FROM messages "
                "WHERE prompt_tokens IS NOT NULL AND active = 1 AND created >= ? ORDER BY id",
                (since,),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_local_model_speeds(self) -> dict[str, dict]:
        """Last timed local reply per model, excluding the incognito store."""
        from kova.usage import tokens_per_second

        with self._lock:
            rows = self._conn.execute(
                "SELECT usage_model, completion_tokens, ms_generation, usage_estimated FROM messages "
                "WHERE id IN (SELECT MAX(id) FROM messages WHERE usage_local = 1 AND active = 1 "
                "AND ms_generation > 0 AND completion_tokens > 0 AND usage_model IS NOT NULL GROUP BY usage_model)"
            ).fetchall()
        return {row["usage_model"]: {
            "tokens_per_second": tokens_per_second(row["completion_tokens"], row["ms_generation"]),
            "estimated": bool(row["usage_estimated"]),
        } for row in rows}

    @_chat_scoped
    def last_turn_model(self, chat_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(turn_model, usage_model) FROM messages WHERE chat_id = ? "
                "AND active = 1 AND (turn_model IS NOT NULL OR usage_model IS NOT NULL) "
                "ORDER BY id DESC LIMIT 1",
                (chat_id,),
            ).fetchone()
        return row[0] if row else None

    @_chat_scoped
    def last_user_message(self, chat_id: str) -> dict | None:
        """The newest active message the user wrote, with its files and turn."""
        with self._lock:
            row = self._conn.execute(
                "SELECT id, content, turn_id, variant FROM messages "
                "WHERE chat_id = ? AND role = 'user' AND active = 1 "
                "ORDER BY id DESC LIMIT 1", (chat_id,)
            ).fetchone()
            if row is None:
                return None
            links = self._conn.execute(
                "SELECT attachment_id FROM message_attachments WHERE message_id = ? "
                "ORDER BY position", (row["id"],)
            ).fetchall()
        return {"id": row["id"], "content": row["content"] or "",
                "turn_id": row["turn_id"], "variant": row["variant"],
                "attachments": [link["attachment_id"] for link in links]}

    @_chat_scoped
    def start_alternative(self, chat_id: str) -> tuple[str, int] | None:
        """Return the turn id and next variant without altering the transcript.

        The previous attempt stays visible until add_message commits its replacement.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT turn_id, variant FROM messages "
                "WHERE chat_id = ? AND role = 'user' AND active = 1 "
                "ORDER BY id DESC LIMIT 1", (chat_id,)
            ).fetchone()
            if row is None or row["turn_id"] is None:
                return None
            turn_id = row["turn_id"]
            newest = self._conn.execute(
                "SELECT MAX(variant) FROM messages WHERE chat_id = ? AND turn_id = ?",
                (chat_id, turn_id),
            ).fetchone()[0] or 0
            return turn_id, int(newest) + 1

    @_chat_scoped
    def turn_alternatives(self, chat_id: str) -> dict | None:
        """How many attempts the newest turn has and which one is active.

        Only the newest turn can be flipped: choosing an older one would leave
        later turns in the transcript describing a history that no longer
        happened. Earlier attempts stay stored either way.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT turn_id, variant FROM messages "
                "WHERE chat_id = ? AND role = 'user' AND active = 1 "
                "ORDER BY id DESC LIMIT 1", (chat_id,)
            ).fetchone()
            if row is None or row["turn_id"] is None:
                return None
            variants = [r[0] for r in self._conn.execute(
                "SELECT DISTINCT variant FROM messages WHERE chat_id = ? AND turn_id = ? "
                "ORDER BY variant", (chat_id, row["turn_id"])
            ).fetchall()]
        if not variants:
            return None
        active = row["variant"] if row["variant"] in variants else variants[-1]
        return {"turn_id": row["turn_id"], "index": variants.index(active) + 1,
                "count": len(variants)}

    @_chat_scoped
    def select_turn_alternative(self, chat_id: str, turn_id: str, index: int) -> bool:
        """Make the ``index``-th variant of ``turn_id`` the active transcript."""
        with self._lock:
            row = self._conn.execute(
                "SELECT turn_id, variant FROM messages "
                "WHERE chat_id = ? AND role = 'user' AND active = 1 "
                "ORDER BY id DESC LIMIT 1", (chat_id,)
            ).fetchone()
            if row is None or row["turn_id"] != turn_id:
                return False
            variants = [r[0] for r in self._conn.execute(
                "SELECT DISTINCT variant FROM messages WHERE chat_id = ? AND turn_id = ? "
                "ORDER BY variant", (chat_id, turn_id)
            ).fetchall()]
            if not 1 <= index <= len(variants):
                return False
            chosen = variants[index - 1]
            self._conn.execute(
                "UPDATE messages SET active = 0 WHERE chat_id = ? AND turn_id = ?",
                (chat_id, turn_id),
            )
            self._conn.execute(
                "UPDATE messages SET active = 1 WHERE chat_id = ? AND turn_id = ? AND variant = ?",
                (chat_id, turn_id, chosen),
            )
            self._conn.commit()
            return True

    @_chat_scoped
    def delete_messages_from(self, chat_id: str, message_id: int, *, include: bool = True) -> int:
        """Drop the messages at and after ``message_id``, or only those after it.

        Retry keeps the user's words and drops the reply; edit drops both. The
        uploaded files stay in the chat until a later turn uses or reaps them.
        """
        compare = ">=" if include else ">"
        with self._lock:
            self._conn.execute(
                "DELETE FROM message_attachments WHERE message_id IN "
                f"(SELECT id FROM messages WHERE chat_id = ? AND id {compare} ?)",
                (chat_id, message_id),
            )
            cur = self._conn.execute(
                f"DELETE FROM messages WHERE chat_id = ? AND id {compare} ?",
                (chat_id, message_id),
            )
            self._conn.commit()
            return cur.rowcount

    @_chat_scoped
    def get_messages(self, chat_id: str, include_created: bool = False,
                     include_usage: bool = False, *, include_message_meta: bool = False,
                     include_inactive: bool = False) -> list[dict]:
        """The active transcript, or every variant when ``include_inactive``."""
        with self._lock:
            where = "chat_id = ?" + ("" if include_inactive else " AND active = 1")
            rows = self._conn.execute(
                "SELECT id, role, content, tool_calls, tool_call_id, created, turn_model, "
                "turn_id, variant, active, author, author_name, bot_turn_id, hop, "
                + ", ".join(USAGE_COLUMNS) +
                f" FROM messages WHERE {where} ORDER BY id",
                (chat_id,),
            ).fetchall()
            links = self._conn.execute(
                "SELECT ma.message_id, ma.attachment_id, ma.name "
                "FROM message_attachments ma JOIN messages m ON m.id = ma.message_id "
                "WHERE m.chat_id = ? ORDER BY ma.message_id, ma.position",
                (chat_id,),
            ).fetchall()
        attached: dict[int, list[dict]] = {}
        for link in links:
            attached.setdefault(link["message_id"], []).append(
                {"id": link["attachment_id"], "name": link["name"]}
            )
        messages: list[dict] = []
        previous_model = None
        for row in rows:
            message_id, role, content, tool_calls, tool_call_id, created = tuple(row)[:6]
            message: dict = {"role": role, "content": content}
            if tool_calls is not None:
                message["tool_calls"] = json.loads(tool_calls)
            if tool_call_id is not None:
                message["tool_call_id"] = tool_call_id
            has_meta = include_message_meta and role in {"user", "assistant"}
            if has_meta:
                message["id"] = message_id
            if include_created or has_meta:
                message["created"] = created
            if include_inactive:
                message["active"] = bool(row["active"])
                message["turn_id"] = row["turn_id"]
                message["variant"] = row["variant"]
            if include_message_meta:
                # Who wrote it, only when it is not the user or the default
                # assistant, so every older transcript keeps its exact shape.
                if row["author"] is not None:
                    message["author"] = row["author"]
                    if row["author_name"]:
                        message["author_name"] = row["author_name"]
                if row["bot_turn_id"] is not None:
                    message["bot_turn_id"] = row["bot_turn_id"]
                if row["hop"]:
                    message["hop"] = row["hop"]
            if include_usage and row["prompt_tokens"] is not None:
                message["usage"] = _usage_dict(row)
            used_model = row["turn_model"] or row["usage_model"]
            if used_model:
                if include_created:
                    message["turn_model"] = used_model
                if include_usage and role == "user" and previous_model and used_model != previous_model:
                    message["model_switch"] = used_model
                previous_model = used_model
            if message_id in attached:
                message["attachments"] = attached[message_id]
            messages.append(message)
        return messages

    @_chat_scoped
    def context_snapshot(self, chat_id: str, *, attributed: bool = False
                         ) -> tuple[str | None, int, list[tuple[int, dict]]]:
        """Return the stored summary and uncompressed messages with stable IDs.

        ``attributed`` also returns each row's ``author``, ``bot_turn_id`` and
        ``turn_id`` (when set), which a group chat needs to build each bot's own
        view and to know where the turn a steer continued began. They are never
        sent to a model as they are.
        """
        with self._lock:
            compact = self._conn.execute("SELECT cutoff, summary FROM chat_compactions WHERE chat_id = ?", (chat_id,)).fetchone()
            cutoff, summary = (compact[0], compact[1]) if compact else (0, None)
            rows = self._conn.execute(
                "SELECT id, role, content, tool_calls, tool_call_id, author, bot_turn_id, turn_id FROM messages "
                "WHERE chat_id = ? AND active = 1 AND id > ? ORDER BY id",
                (chat_id, cutoff),
            ).fetchall()
        messages = []
        for row in rows:
            message = {"role": row[1], "content": row[2]}
            if row[3] is not None:
                message["tool_calls"] = json.loads(row[3])
            if row[4] is not None:
                message["tool_call_id"] = row[4]
            if attributed:
                if row[5] is not None:
                    message["author"] = row[5]
                if row[6] is not None:
                    message["bot_turn_id"] = row[6]
                if row[7] is not None:
                    message["turn_id"] = row[7]
            messages.append((row[0], message))
        return summary, cutoff, messages

    @_chat_scoped
    def turn_has_user_message(self, chat_id: str, turn_id: str) -> bool:
        """Whether the user's message of this turn is stored (a group writes it once)."""
        with self._lock:
            return self._conn.execute(
                "SELECT 1 FROM messages WHERE chat_id = ? AND turn_id = ? AND role = 'user' LIMIT 1",
                (chat_id, turn_id)).fetchone() is not None

    @_chat_scoped
    def get_context_entries(self, chat_id: str) -> list[tuple[int | None, dict]]:
        """Like :meth:`get_context`, but keep each stored message's row id.

        Callers use the id to attach turn-only content to the message they just
        wrote without changing what is stored. The compacted summary has no
        row, so its ``None`` id marks it as not a stored message.
        """
        summary, _, rows = self.context_snapshot(chat_id)
        prefix = [(None, {"role": "user", "content": "Conversation summary (earlier context):\n" + summary})] if summary else []
        return prefix + rows

    @_chat_scoped
    def get_context(self, chat_id: str) -> list[dict]:
        return [message for _, message in self.get_context_entries(chat_id)]

    @_chat_scoped
    def save_compaction(self, chat_id: str, expected_cutoff: int, cutoff: int, summary: str) -> bool:
        with self._lock:
            current = self._conn.execute("SELECT cutoff FROM chat_compactions WHERE chat_id = ?", (chat_id,)).fetchone()
            if (current[0] if current else 0) != expected_cutoff:
                return False
            if not self._conn.execute(
                "SELECT 1 FROM messages WHERE chat_id = ? AND id = ? AND active = 1",
                (chat_id, cutoff),
            ).fetchone():
                return False
            self._conn.execute("INSERT INTO chat_compactions (chat_id, cutoff, summary) VALUES (?, ?, ?) ON CONFLICT(chat_id) DO UPDATE SET cutoff=excluded.cutoff, summary=excluded.summary", (chat_id, cutoff, summary))
            self._conn.commit()
            return True

    # -- queued messages --------------------------------------------------
    @_chat_scoped
    def queue_message(self, chat_id: str, text: str, model: str | None = None,
                      capabilities=None) -> int:
        """Persist a message to run after the chat's current turn ends.

        ``capabilities`` is the paired phone's set when a phone queued it, so the
        turn that runs it later is limited the same way; None for the computer.
        """
        stored = json.dumps(sorted(capabilities)) if capabilities is not None else None
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO queued_messages (chat_id, text, model, created, capabilities) "
                "VALUES (?, ?, ?, ?, ?)",
                (chat_id, text, model, _utc_now_iso(), stored),
            )
            self._conn.commit()
            return cur.lastrowid

    # -- memory maintenance ------------------------------------------------
    def record_memory_revision(self, slug: str, kind: str, *, before: str | None = None,
                               after: str | None = None, chat_id: str | None = None,
                               detail: dict | None = None, scope: str | None = None) -> int:
        """Store a memory preimage, so every write behind a background pass is reversible.

        ``before`` is the note's whole previous file text (``None`` when the
        note did not exist) and ``after`` what replaced it; ``detail`` carries
        whatever the caller needs to describe the change to a person. ``scope``
        is a project id when the write belonged to a project's own memory.
        """
        if chat_id is not None and self.is_ephemeral(chat_id):
            raise ValueError("Incognito chats cannot record memories.")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO memory_revisions (slug, kind, before, after, chat_id, detail, scope, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (slug, kind, before, after, chat_id,
                 json.dumps(detail, ensure_ascii=False) if detail is not None else None,
                 scope, _utc_now_iso()),
            )
            self._conn.commit()
            return cur.lastrowid

    @_chat_scoped
    def chat_capabilities(self, chat_id: str) -> frozenset[str] | None:
        """The limit every turn in this chat runs under; None when no phone wrote in it."""
        with self._lock:
            row = self._conn.execute("SELECT capabilities FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if row is None or row["capabilities"] is None:
            return None
        return frozenset(json.loads(row["capabilities"]))

    @_chat_scoped
    def limit_chat(self, chat_id: str, capabilities) -> None:
        """Narrow the chat's limit to ``capabilities`` (a phone wrote in it); None is a no-op."""
        if capabilities is None:
            return
        with self._lock:
            row = self._conn.execute("SELECT capabilities FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if row is None:
                return
            limit = set(capabilities)
            if row["capabilities"] is not None:
                limit &= set(json.loads(row["capabilities"]))
            self._conn.execute("UPDATE chats SET capabilities = ? WHERE id = ?",
                               (json.dumps(sorted(limit)), chat_id))
            self._conn.commit()

    @staticmethod
    def _queued_row(row) -> dict:
        message = dict(row)
        stored = message.pop("capabilities")
        message["remote"] = stored is not None
        if stored is not None:
            message["capabilities"] = json.loads(stored)
        return message

    @_chat_scoped
    def queued_messages(self, chat_id: str) -> list[dict]:
        """The chat's queued messages, oldest first; ``remote`` marks a phone's."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, text, model, created, capabilities FROM queued_messages "
                "WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()
        return [{key: value for key, value in self._queued_row(row).items() if key != "capabilities"}
                for row in rows]

    @_chat_scoped
    def get_queued_message(self, chat_id: str, message_id: int) -> dict | None:
        """One queued message with its ``capabilities`` (a list) when a phone queued it."""
        with self._lock:
            row = self._conn.execute(
                "SELECT id, text, model, created, capabilities FROM queued_messages "
                "WHERE id = ? AND chat_id = ?", (message_id, chat_id)).fetchone()
        return self._queued_row(row) if row is not None else None

    @_chat_scoped
    def pop_queued_message(self, chat_id: str) -> dict | None:
        """Remove and return the oldest queued message, unless a phone queued it.

        A phone's message (``remote``) is returned but left in place: it runs
        only through ``take_queued_message``, bound to its own limits, so its
        text can never be resent as the caller's own.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT id, text, model, created, capabilities FROM queued_messages "
                "WHERE chat_id = ? ORDER BY id LIMIT 1", (chat_id,)).fetchone()
            if row is None:
                return None
            message = self._queued_row(row)
            if not message["remote"]:
                self._conn.execute("DELETE FROM queued_messages WHERE id = ?", (row["id"],))
                self._conn.commit()
        message.pop("capabilities", None)
        return message

    @_chat_scoped
    def take_queued_message(self, chat_id: str, message_id: int) -> bool:
        """Remove one queued message; False when it is already gone (sent twice)."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM queued_messages WHERE id = ? AND chat_id = ?",
                                     (message_id, chat_id))
            self._conn.commit()
            return cur.rowcount == 1

    @_chat_scoped
    def delete_queued_message(self, chat_id: str, message_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM queued_messages WHERE id = ? AND chat_id = ?",
                (message_id, chat_id))
            self._conn.commit()
            return cur.rowcount > 0

    @_chat_scoped
    def clear_queued(self, chat_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM queued_messages WHERE chat_id = ?", (chat_id,))
            self._conn.commit()

    # -- checkpoints ------------------------------------------------------
    def add_checkpoint(self, chat_id: str, root: str, files: dict, label: str | None = None) -> int:
        """Record one turn's changed files: path -> before/after digests and stats."""
        if self.is_ephemeral(chat_id):
            raise ValueError("Incognito chats cannot create checkpoints.")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO checkpoints (chat_id, created, label, root, files) VALUES (?, ?, ?, ?, ?)",
                (chat_id, _utc_now_iso(), label, root, json.dumps(files)),
            )
            self._conn.commit()
            return cur.lastrowid

    def _revision_row(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "slug": row["slug"],
            "kind": row["kind"],
            "before": row["before"],
            "after": row["after"],
            "chat_id": row["chat_id"],
            "detail": json.loads(row["detail"]) if row["detail"] else None,
            "scope": row["scope"],
            "undone": bool(row["undone"]),
            "created": row["created"],
        }

    def get_memory_revision(self, revision_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memory_revisions WHERE id = ?", (revision_id,)
            ).fetchone()
        return self._revision_row(row) if row is not None else None

    def memory_revisions(self, *, limit: int = 50, kind: str | None = None,
                         pending_only: bool = False) -> list[dict]:
        """Recent memory revisions, newest first; ``pending_only`` drops undone ones."""
        sql = "SELECT * FROM memory_revisions"
        conditions, params = [], []
        if kind is not None:
            conditions.append("kind = ?")
            params.append(kind)
        if pending_only:
            conditions.append("undone = 0")
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, limit))
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [self._revision_row(row) for row in rows]

    def mark_memory_revision_undone(self, revision_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE memory_revisions SET undone = 1 WHERE id = ?", (revision_id,))
            self._conn.commit()

    def add_memory_diary(self, kind: str, entry: str) -> int:
        """One human-readable line of what a background pass did, and why."""
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO memory_diary (kind, entry, created) VALUES (?, ?, ?)",
                (kind, entry, _utc_now_iso()),
            )
            self._conn.commit()
            return cur.lastrowid

    def _checkpoint(self, row: sqlite3.Row) -> dict:
        return {"id": row["id"], "chat_id": row["chat_id"], "created": row["created"],
                "label": row["label"], "root": row["root"], "files": json.loads(row["files"])}

    @_chat_scoped
    def list_checkpoints(self, chat_id: str) -> list[dict]:
        """One chat's checkpoints, newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, chat_id, created, label, root, files FROM checkpoints "
                "WHERE chat_id = ? ORDER BY id DESC", (chat_id,)).fetchall()
        return [self._checkpoint(row) for row in rows]

    @_chat_scoped
    def get_checkpoint(self, chat_id: str, checkpoint_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, chat_id, created, label, root, files FROM checkpoints "
                "WHERE chat_id = ? AND id = ?", (chat_id, checkpoint_id)).fetchone()
        return self._checkpoint(row) if row is not None else None

    @_chat_scoped
    def checkpoints_from(self, chat_id: str, checkpoint_id: int) -> list[dict]:
        """Checkpoints at or after one id, oldest first, for a restore plan."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, chat_id, created, label, root, files FROM checkpoints "
                "WHERE chat_id = ? AND id >= ? ORDER BY id", (chat_id, checkpoint_id)).fetchall()
        return [self._checkpoint(row) for row in rows]

    @_chat_scoped
    def delete_checkpoints(self, chat_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM checkpoints WHERE chat_id = ?", (chat_id,))
            self._conn.commit()

    def memory_diary(self, *, limit: int = 50, kind: str | None = None) -> list[dict]:
        """Recent diary entries, oldest first, so they read as a log."""
        sql = "SELECT id, kind, entry, created FROM memory_diary"
        params: list = []
        if kind is not None:
            sql += " WHERE kind = ?"
            params.append(kind)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, limit))
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [{"id": r["id"], "kind": r["kind"], "entry": r["entry"], "created": r["created"]}
                for r in reversed(rows)]

    def last_memory_diary(self, kind: str) -> dict | None:
        entries = self.memory_diary(limit=1, kind=kind)
        return entries[-1] if entries else None

    @_chat_scoped
    def memory_review_turns(self, chat_id: str) -> int:
        """How many user turns this chat had when it was last reviewed (0 if never)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT turns FROM memory_reviews WHERE chat_id = ?", (chat_id,)
            ).fetchone()
        return int(row["turns"]) if row is not None else 0

    @_chat_scoped
    def set_memory_review_turns(self, chat_id: str, turns: int) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO memory_reviews (chat_id, turns, created) VALUES (?, ?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET turns = excluded.turns, created = excluded.created",
                (chat_id, turns, _utc_now_iso()),
            )
            self._conn.commit()

    # -- reminders --------------------------------------------------------
    def add_reminder(self, when: datetime, text: str) -> int:
        if when.tzinfo is None:
            raise ValueError("reminder time must be timezone-aware")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reminders (reminder_at, text, done) VALUES (?, ?, 0)",
                (when.isoformat(), text),
            )
            self._conn.commit()
            return cur.lastrowid

    def _reminder_rows(self, include_done: bool) -> list[dict]:
        sql = "SELECT id, reminder_at, text, done FROM reminders WHERE kind = 'reminder'"
        if not include_done:
            sql += " AND done = 0"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        out = [
            {
                "id": r["id"],
                "when": r["reminder_at"],
                "text": r["text"],
                "done": bool(r["done"]),
            }
            for r in rows
        ]
        out.sort(key=lambda r: datetime.fromisoformat(r["when"]))
        return out

    def list_reminders(self, include_done: bool = False) -> list[dict]:
        return self._reminder_rows(include_done)

    def due_reminders(self, now: datetime) -> list[dict]:
        return [
            r
            for r in self._reminder_rows(False)
            if datetime.fromisoformat(r["when"]) <= now
        ]

    def mark_reminder_done(self, rid: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE reminders SET done = 1 WHERE id = ? AND kind = 'reminder'", (rid,))
            self._conn.commit()

    def delete_reminder(self, rid: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM reminders WHERE id = ? AND kind = 'reminder'", (rid,))
            self._conn.commit()
            return cur.rowcount > 0

    def clear_reminders(self) -> None:
        """Delete every one-shot reminder (used by a replacing import).

        Scheduled jobs are not part of a backup, so a restore never wipes them.
        """
        with self._lock:
            self._conn.execute("DELETE FROM reminders WHERE kind = 'reminder'")
            self._conn.commit()

    def import_reminder(self, when: str, text: str, done: bool = False) -> int:
        """Insert a reminder from a backup, keeping its done state."""
        stamp = datetime.fromisoformat(when)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reminders (reminder_at, text, done) VALUES (?, ?, ?)",
                (stamp.isoformat(), text, 1 if done else 0),
            )
            self._conn.commit()
            return cur.lastrowid

    # -- jobs (recurring, in the same table as reminders) ------------------
    def add_job(self, text: str, schedule: str, next_at: datetime, *,
                command: str | None = None, prompt: str | None = None,
                idle_only: bool = False) -> int:
        """Schedule one recurring job: a shell command, or a prompt for one turn."""
        if next_at.tzinfo is None:
            raise ValueError("job time must be timezone-aware")
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reminders (reminder_at, text, done, kind, schedule, command, prompt, idle_only)"
                " VALUES (?, ?, 0, 'job', ?, ?, ?, ?)",
                (next_at.isoformat(), text, schedule, command, prompt, 1 if idle_only else 0),
            )
            self._conn.commit()
            return cur.lastrowid

    def _job_rows(self, include_done: bool = False) -> list[dict]:
        sql = (
            "SELECT id, reminder_at, text, done, schedule, command, prompt, chat_id, idle_only, runs, last_run"
            " FROM reminders WHERE kind = 'job'"
        )
        if not include_done:
            sql += " AND done = 0"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        out = [
            {
                "id": r["id"],
                "next_run": r["reminder_at"],
                "text": r["text"],
                "done": bool(r["done"]),
                "schedule": r["schedule"] or "",
                "kind": "script" if r["command"] else "prompt",
                "command": r["command"],
                "prompt": r["prompt"],
                "chat_id": r["chat_id"],
                "idle_only": bool(r["idle_only"]),
                "runs": r["runs"],
                "last_run": r["last_run"],
            }
            for r in rows
        ]
        out.sort(key=lambda r: datetime.fromisoformat(r["next_run"]))
        return out

    def list_jobs(self, include_done: bool = False) -> list[dict]:
        return self._job_rows(include_done)

    def due_jobs(self, now: datetime) -> list[dict]:
        return [j for j in self._job_rows(False) if datetime.fromisoformat(j["next_run"]) <= now]

    def mark_job_run(self, jid: int, next_at: datetime | None) -> None:
        """Record one run: schedule the next one, or finish the job with ``None``."""
        if next_at is None:
            sql, params = "UPDATE reminders SET runs = runs + 1, last_run = ?, done = 1 WHERE id = ?", (_utc_now_iso(), jid)
        else:
            if next_at.tzinfo is None:
                raise ValueError("job time must be timezone-aware")
            sql, params = ("UPDATE reminders SET runs = runs + 1, last_run = ?, reminder_at = ? WHERE id = ?",
                           (_utc_now_iso(), next_at.isoformat(), jid))
        with self._lock:
            self._conn.execute(sql, params)
            self._conn.commit()

    def set_job_chat(self, jid: int, chat_id: str) -> None:
        """Remember the chat a prompt job runs in, so it keeps one thread."""
        with self._lock:
            self._conn.execute("UPDATE reminders SET chat_id = ? WHERE id = ? AND kind = 'job'", (chat_id, jid))
            self._conn.commit()

    def delete_job(self, jid: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM reminders WHERE id = ? AND kind = 'job'", (jid,))
            self._conn.commit()
            return cur.rowcount > 0
