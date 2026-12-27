import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from voice_agent.domain import CallSession, KnowledgeHit, Ticket
from voice_agent.knowledge import STOPWORDS, TOKEN_RE, rank_document, tokenize
from voice_agent.vector_store import EmbeddingProvider, cosine_similarity, create_embedding_provider

VALID_TICKET_STATUSES = ("open", "in_progress", "resolved", "closed")
VALID_TICKET_PRIORITIES = ("low", "medium", "high", "urgent")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SQLiteStore:
    def __init__(self, db_path: str | Path, embedding_provider: EmbeddingProvider | None = None) -> None:
        self.db_path = Path(db_path)
        self.embedding_provider = embedding_provider or create_embedding_provider()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.db_path, timeout=15.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _ensure_column(self, connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        existing = {
            row["name"]
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in existing:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def migrate(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS knowledge_documents (
                    id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    title TEXT,
                    category TEXT NOT NULL DEFAULT 'general',
                    text TEXT NOT NULL,
                    created_at TEXT
                );

                CREATE TABLE IF NOT EXISTS calls (
                    id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    caller_phone TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    language TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    intent TEXT,
                    sentiment TEXT DEFAULT 'neutral',
                    confidence REAL,
                    summary TEXT,
                    metadata_json TEXT,
                    created_at TEXT,
                    ended_at TEXT
                );

                CREATE TABLE IF NOT EXISTS call_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id TEXT NOT NULL,
                    speaker TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at TEXT
                );

                CREATE TABLE IF NOT EXISTS tickets (
                    id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    caller_phone TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    call_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    priority TEXT NOT NULL DEFAULT 'medium',
                    created_at TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS whatsapp_messages (
                    id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    call_id TEXT,
                    ticket_id TEXT,
                    to_phone TEXT NOT NULL,
                    body TEXT NOT NULL,
                    dry_run INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT
                );

                CREATE TABLE IF NOT EXISTS knowledge_embeddings (
                    document_id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    embedding_json TEXT NOT NULL,
                    model TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_knowledge_org ON knowledge_documents(organization_id);
                CREATE INDEX IF NOT EXISTS idx_knowledge_emb_org ON knowledge_embeddings(organization_id);
                CREATE INDEX IF NOT EXISTS idx_calls_org ON calls(organization_id);
                CREATE INDEX IF NOT EXISTS idx_turns_call ON call_turns(call_id);
                CREATE INDEX IF NOT EXISTS idx_tickets_org ON tickets(organization_id);
                CREATE INDEX IF NOT EXISTS idx_whatsapp_org ON whatsapp_messages(organization_id);
                CREATE INDEX IF NOT EXISTS idx_users_org ON users(organization_id);
                """
            )
            # Upgrade legacy SQLite databases created before v0.2 columns existed.
            self._ensure_column(connection, "knowledge_documents", "title", "TEXT")
            self._ensure_column(connection, "knowledge_documents", "category", "TEXT NOT NULL DEFAULT 'general'")
            self._ensure_column(connection, "knowledge_documents", "created_at", "TEXT")

            self._ensure_column(connection, "calls", "status", "TEXT NOT NULL DEFAULT 'active'")
            self._ensure_column(connection, "calls", "intent", "TEXT")
            self._ensure_column(connection, "calls", "sentiment", "TEXT DEFAULT 'neutral'")
            self._ensure_column(connection, "calls", "confidence", "REAL")
            self._ensure_column(connection, "calls", "summary", "TEXT")
            self._ensure_column(connection, "calls", "metadata_json", "TEXT")
            self._ensure_column(connection, "calls", "created_at", "TEXT")
            self._ensure_column(connection, "calls", "ended_at", "TEXT")

            self._ensure_column(connection, "call_turns", "created_at", "TEXT")

            self._ensure_column(connection, "tickets", "status", "TEXT NOT NULL DEFAULT 'open'")
            self._ensure_column(connection, "tickets", "priority", "TEXT NOT NULL DEFAULT 'medium'")
            self._ensure_column(connection, "tickets", "created_at", "TEXT")
            self._ensure_column(connection, "tickets", "updated_at", "TEXT")

    # ─── KNOWLEDGE ────────────────────────────────────────────────────

    def add_knowledge(
        self,
        organization_id: str,
        text: str,
        title: str | None = None,
        category: str = "general",
    ) -> str:
        document_id = f"DOC-{uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        vec = self.embedding_provider.embed(f"{title or ''} {text}".strip())
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO knowledge_documents (id, organization_id, title, category, text, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (document_id, organization_id, title, category or "general", text, now),
            )
            connection.execute(
                """
                INSERT OR REPLACE INTO knowledge_embeddings (document_id, organization_id, embedding_json, model)
                VALUES (?, ?, ?, ?)
                """,
                (document_id, organization_id, json.dumps(vec), type(self.embedding_provider).__name__),
            )
        return document_id

    def update_knowledge(
        self,
        document_id: str,
        text: str | None = None,
        title: str | None = None,
        category: str | None = None,
    ) -> dict | None:
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT id, organization_id, title, category, text, created_at FROM knowledge_documents WHERE id = ?",
                (document_id,),
            ).fetchone()
            if not existing:
                return None
            new_text = text if text is not None else existing["text"]
            new_title = title if title is not None else existing["title"]
            new_category = category if category is not None else existing["category"]
            vec = self.embedding_provider.embed(f"{new_title or ''} {new_text}".strip())
            connection.execute(
                "UPDATE knowledge_documents SET title = ?, category = ?, text = ? WHERE id = ?",
                (new_title, new_category, new_text, document_id),
            )
            connection.execute(
                """
                INSERT OR REPLACE INTO knowledge_embeddings (document_id, organization_id, embedding_json, model)
                VALUES (?, ?, ?, ?)
                """,
                (document_id, existing["organization_id"], json.dumps(vec), type(self.embedding_provider).__name__),
            )
        return {
            "id": document_id,
            "organization_id": existing["organization_id"],
            "title": new_title,
            "category": new_category,
            "text": new_text,
            "created_at": existing["created_at"],
        }

    def delete_knowledge(self, document_id: str) -> bool:
        with self._connect() as connection:
            connection.execute("DELETE FROM knowledge_embeddings WHERE document_id = ?", (document_id,))
            cursor = connection.execute(
                "DELETE FROM knowledge_documents WHERE id = ?",
                (document_id,),
            )
            return cursor.rowcount > 0

    def list_knowledge(
        self,
        organization_id: str | None = None,
        query: str | None = None,
    ) -> list[dict]:
        with self._connect() as connection:
            if organization_id:
                rows = connection.execute(
                    """
                    SELECT id, organization_id, title, category, text, created_at
                    FROM knowledge_documents
                    WHERE organization_id = ?
                    ORDER BY rowid DESC
                    """,
                    (organization_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT id, organization_id, title, category, text, created_at
                    FROM knowledge_documents
                    ORDER BY rowid DESC
                    """
                ).fetchall()
        docs = [
            {
                "id": row["id"],
                "organization_id": row["organization_id"],
                "title": row["title"],
                "category": row["category"] or "general",
                "text": row["text"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
        if query and query.strip():
            lowered = query.strip().lower()
            docs = [
                doc
                for doc in docs
                if lowered in doc["text"].lower()
                or lowered in (doc["title"] or "").lower()
                or lowered in doc["category"].lower()
            ]
        return docs

    def search_knowledge(self, organization_id: str, query: str, limit: int = 3) -> list[KnowledgeHit]:
        query_tokens = tokenize(query)
        raw_query_tokens = {tok.lower() for tok in TOKEN_RE.findall(query) if tok.lower() not in STOPWORDS}
        q_vec = self.embedding_provider.embed(query) if query.strip() else []

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT d.id, d.title, d.category, d.text, e.embedding_json
                FROM knowledge_documents d
                LEFT JOIN knowledge_embeddings e ON e.document_id = d.id
                WHERE d.organization_id = ?
                """,
                (organization_id,),
            ).fetchall()

        ranked: list[tuple[float, KnowledgeHit]] = []
        for row in rows:
            lex_score, lex_rank = rank_document(query_tokens, row["text"], row["title"], raw_query_tokens)
            vec_score = 0.0
            if q_vec:
                emb_raw = row["embedding_json"]
                if emb_raw:
                    try:
                        vec_score = cosine_similarity(q_vec, json.loads(emb_raw))
                    except Exception:
                        vec_score = 0.0
                else:
                    doc_vec = self.embedding_provider.embed(f"{row['title'] or ''} {row['text']}".strip())
                    vec_score = cosine_similarity(q_vec, doc_vec)
            # Hybrid ranking: lexical/synonym precision + semantic vector similarity
            if lex_rank > 0:
                combined = 0.65 * lex_rank + 0.35 * vec_score
                display = round(min(1.0, max(lex_score, combined)), 4)
            elif vec_score >= 0.42:
                combined = vec_score * 0.7
                display = round(combined, 4)
            else:
                continue
            ranked.append(
                (
                    combined,
                    KnowledgeHit(
                        document_id=row["id"],
                        text=row["text"],
                        score=display,
                        title=row["title"],
                        category=row["category"] or "general",
                    ),
                )
            )
        ranked.sort(key=lambda item: item[0], reverse=True)
        return [hit for _rank, hit in ranked[:limit]]

    # ─── CALLS ────────────────────────────────────────────────────────

    def get_call(self, call_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT id, organization_id, caller_phone, mode, language, status,
                       intent, sentiment, confidence, summary, metadata_json, created_at, ended_at
                FROM calls WHERE id = ?
                """,
                (call_id,),
            ).fetchone()
        if not row:
            return None
        return self._row_to_call(row, include_turns=True)

    def _row_to_call(self, row: sqlite3.Row, include_turns: bool = True) -> dict:
        metadata: dict[str, Any] = {}
        if row["metadata_json"]:
            try:
                metadata = json.loads(row["metadata_json"])
            except json.JSONDecodeError:
                metadata = {}
        item = {
            "id": row["id"],
            "organization_id": row["organization_id"],
            "caller_phone": row["caller_phone"],
            "mode": row["mode"],
            "language": row["language"],
            "status": row["status"] or "active",
            "intent": row["intent"],
            "sentiment": row["sentiment"] or "neutral",
            "confidence": row["confidence"],
            "summary": row["summary"],
            "metadata": metadata,
            "created_at": row["created_at"],
            "ended_at": row["ended_at"],
        }
        if include_turns:
            item["turns"] = self.get_call_transcript(row["id"])
        return item

    def save_call_session(self, session: CallSession) -> None:
        now = utc_now_iso()
        metadata_json = json.dumps(session.metadata or {})
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT id, created_at, status FROM calls WHERE id = ?",
                (session.id,),
            ).fetchone()
            if existing:
                connection.execute(
                    """
                    UPDATE calls
                    SET organization_id = ?, caller_phone = ?, mode = ?, language = ?, metadata_json = ?
                    WHERE id = ?
                    """,
                    (
                        session.organization_id,
                        session.caller_phone,
                        session.mode.value,
                        session.language,
                        metadata_json,
                        session.id,
                    ),
                )
            else:
                connection.execute(
                    """
                    INSERT INTO calls (id, organization_id, caller_phone, mode, language, status, metadata_json, created_at)
                    VALUES (?, ?, ?, ?, ?, 'active', ?, ?)
                    """,
                    (
                        session.id,
                        session.organization_id,
                        session.caller_phone,
                        session.mode.value,
                        session.language,
                        metadata_json,
                        now,
                    ),
                )

    def update_call_outcome(
        self,
        call_id: str,
        *,
        language: str | None = None,
        intent: str | None = None,
        sentiment: str | None = None,
        confidence: float | None = None,
        summary: str | None = None,
        status: str | None = None,
        metadata: dict[str, Any] | None = None,
        ended_at: str | None = None,
    ) -> None:
        updates: list[str] = []
        values: list[Any] = []
        if language is not None:
            updates.append("language = ?")
            values.append(language)
        if intent is not None:
            updates.append("intent = ?")
            values.append(intent)
        if sentiment is not None:
            updates.append("sentiment = ?")
            values.append(sentiment)
        if confidence is not None:
            updates.append("confidence = ?")
            values.append(confidence)
        if summary is not None:
            updates.append("summary = ?")
            values.append(summary)
        if status is not None:
            updates.append("status = ?")
            values.append(status)
        if metadata is not None:
            updates.append("metadata_json = ?")
            values.append(json.dumps(metadata))
        if ended_at is not None:
            updates.append("ended_at = ?")
            values.append(ended_at)
        if not updates:
            return
        values.append(call_id)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE calls SET {', '.join(updates)} WHERE id = ?",
                tuple(values),
            )

    def append_call_turn(self, call_id: str, speaker: str, text: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO call_turns (call_id, speaker, text, created_at) VALUES (?, ?, ?, ?)",
                (call_id, speaker, text, utc_now_iso()),
            )

    def get_call_transcript(self, call_id: str) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT speaker, text FROM call_turns WHERE call_id = ? ORDER BY id",
                (call_id,),
            ).fetchall()
        return [f"{row['speaker']}: {row['text']}" for row in rows]

    def list_calls(self, organization_id: str | None = None) -> list[dict]:
        with self._connect() as connection:
            if organization_id:
                rows = connection.execute(
                    """
                    SELECT id, organization_id, caller_phone, mode, language, status,
                           intent, sentiment, confidence, summary, metadata_json, created_at, ended_at
                    FROM calls WHERE organization_id = ? ORDER BY rowid DESC
                    """,
                    (organization_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT id, organization_id, caller_phone, mode, language, status,
                           intent, sentiment, confidence, summary, metadata_json, created_at, ended_at
                    FROM calls ORDER BY rowid DESC
                    """
                ).fetchall()
        return [self._row_to_call(row, include_turns=True) for row in rows]

    # ─── TICKETS ──────────────────────────────────────────────────────

    def create_ticket(
        self,
        organization_id: str,
        caller_phone: str,
        call_id: str,
        title: str,
        description: str,
        priority: str = "medium",
        status: str = "open",
    ) -> Ticket:
        now = utc_now_iso()
        normalized_priority = priority if priority in VALID_TICKET_PRIORITIES else "medium"
        normalized_status = status if status in VALID_TICKET_STATUSES else "open"
        ticket = Ticket(
            id=f"TCK-{uuid4().hex[:8].upper()}",
            organization_id=organization_id,
            caller_phone=caller_phone,
            call_id=call_id,
            title=title,
            description=description,
            status=normalized_status,
            priority=normalized_priority,
            created_at=now,
            updated_at=now,
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO tickets (id, organization_id, caller_phone, title, description, call_id, status, priority, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticket.id,
                    ticket.organization_id,
                    ticket.caller_phone,
                    ticket.title,
                    ticket.description,
                    ticket.call_id,
                    ticket.status,
                    ticket.priority,
                    ticket.created_at,
                    ticket.updated_at,
                ),
            )
        return ticket

    def get_ticket_for_call(self, call_id: str) -> Ticket | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT id, organization_id, caller_phone, title, description, call_id, status, priority, created_at, updated_at
                FROM tickets WHERE call_id = ? ORDER BY rowid DESC LIMIT 1
                """,
                (call_id,),
            ).fetchone()
        return self._row_to_ticket(row) if row else None

    def update_ticket(
        self,
        ticket_id: str,
        *,
        status: str | None = None,
        priority: str | None = None,
        title: str | None = None,
        description: str | None = None,
    ) -> Ticket | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT id, organization_id, caller_phone, title, description, call_id, status, priority, created_at, updated_at
                FROM tickets WHERE id = ?
                """,
                (ticket_id,),
            ).fetchone()
            if not row:
                return None
            new_status = status if status is not None else (row["status"] or "open")
            new_priority = priority if priority is not None else (row["priority"] or "medium")
            if new_status not in VALID_TICKET_STATUSES:
                raise ValueError(f"Invalid ticket status: {new_status}")
            if new_priority not in VALID_TICKET_PRIORITIES:
                raise ValueError(f"Invalid ticket priority: {new_priority}")
            new_title = title if title is not None else row["title"]
            new_description = description if description is not None else row["description"]
            now = utc_now_iso()
            connection.execute(
                """
                UPDATE tickets
                SET status = ?, priority = ?, title = ?, description = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_status, new_priority, new_title, new_description, now, ticket_id),
            )
        return Ticket(
            id=row["id"],
            organization_id=row["organization_id"],
            caller_phone=row["caller_phone"],
            title=new_title,
            description=new_description,
            call_id=row["call_id"],
            status=new_status,
            priority=new_priority,
            created_at=row["created_at"],
            updated_at=now,
        )

    def delete_ticket(self, ticket_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute("DELETE FROM tickets WHERE id = ?", (ticket_id,))
            return cursor.rowcount > 0

    def _row_to_ticket(self, row: sqlite3.Row) -> Ticket:
        return Ticket(
            id=row["id"],
            organization_id=row["organization_id"],
            caller_phone=row["caller_phone"],
            title=row["title"],
            description=row["description"],
            call_id=row["call_id"],
            status=row["status"] or "open",
            priority=row["priority"] or "medium",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_tickets(
        self,
        organization_id: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        query: str | None = None,
    ) -> list[Ticket]:
        clauses: list[str] = []
        params: list[Any] = []
        if organization_id:
            clauses.append("organization_id = ?")
            params.append(organization_id)
        if status:
            clauses.append("status = ?")
            params.append(status)
        if priority:
            clauses.append("priority = ?")
            params.append(priority)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT id, organization_id, caller_phone, title, description, call_id, status, priority, created_at, updated_at
                FROM tickets {where_sql} ORDER BY rowid DESC
                """,
                tuple(params),
            ).fetchall()
        tickets = [self._row_to_ticket(row) for row in rows]
        if query and query.strip():
            lowered = query.strip().lower()
            tickets = [
                t
                for t in tickets
                if lowered in t.id.lower()
                or lowered in t.title.lower()
                or lowered in t.description.lower()
                or lowered in t.caller_phone.lower()
            ]
        return tickets

    # ─── WHATSAPP OUTBOX ──────────────────────────────────────────────

    def log_whatsapp_message(
        self,
        organization_id: str,
        to_phone: str,
        body: str,
        call_id: str | None = None,
        ticket_id: str | None = None,
        dry_run: bool = True,
    ) -> dict:
        msg_id = f"WA-{uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO whatsapp_messages (id, organization_id, call_id, ticket_id, to_phone, body, dry_run, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (msg_id, organization_id, call_id, ticket_id, to_phone, body, 1 if dry_run else 0, now),
            )
        return {
            "id": msg_id,
            "organization_id": organization_id,
            "call_id": call_id,
            "ticket_id": ticket_id,
            "to_phone": to_phone,
            "body": body,
            "dry_run": dry_run,
            "created_at": now,
        }

    def list_whatsapp_messages(self, organization_id: str | None = None) -> list[dict]:
        with self._connect() as connection:
            if organization_id:
                rows = connection.execute(
                    """
                    SELECT id, organization_id, call_id, ticket_id, to_phone, body, dry_run, created_at
                    FROM whatsapp_messages WHERE organization_id = ? ORDER BY rowid DESC
                    """,
                    (organization_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT id, organization_id, call_id, ticket_id, to_phone, body, dry_run, created_at
                    FROM whatsapp_messages ORDER BY rowid DESC
                    """
                ).fetchall()
        return [
            {
                "id": row["id"],
                "organization_id": row["organization_id"],
                "call_id": row["call_id"],
                "ticket_id": row["ticket_id"],
                "to_phone": row["to_phone"],
                "body": row["body"],
                "dry_run": bool(row["dry_run"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # ─── USERS & RBAC ─────────────────────────────────────────────────

    def create_user(
        self,
        organization_id: str,
        email: str,
        name: str,
        role: str,
        password_hash: str,
    ) -> dict:
        user_id = f"USR-{uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO users (id, organization_id, email, name, role, password_hash, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (user_id, organization_id, email.lower(), name, role, password_hash, now),
            )
        return {
            "id": user_id,
            "organization_id": organization_id,
            "email": email.lower(),
            "name": name,
            "role": role,
            "is_active": True,
            "created_at": now,
        }

    def get_user_by_email(self, email: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id, organization_id, email, name, role, password_hash, is_active, created_at FROM users WHERE email = ?",
                (email.lower(),),
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "organization_id": row["organization_id"],
            "email": row["email"],
            "name": row["name"],
            "role": row["role"],
            "password_hash": row["password_hash"],
            "is_active": bool(row["is_active"]),
            "created_at": row["created_at"],
        }

    def get_user_by_id(self, user_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT id, organization_id, email, name, role, is_active, created_at FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "organization_id": row["organization_id"],
            "email": row["email"],
            "name": row["name"],
            "role": row["role"],
            "is_active": bool(row["is_active"]),
            "created_at": row["created_at"],
        }

    def list_users(self, organization_id: str | None = None) -> list[dict]:
        with self._connect() as connection:
            if organization_id:
                rows = connection.execute(
                    "SELECT id, organization_id, email, name, role, is_active, created_at FROM users WHERE organization_id = ? ORDER BY rowid DESC",
                    (organization_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT id, organization_id, email, name, role, is_active, created_at FROM users ORDER BY rowid DESC"
                ).fetchall()
        return [
            {
                "id": row["id"],
                "organization_id": row["organization_id"],
                "email": row["email"],
                "name": row["name"],
                "role": row["role"],
                "is_active": bool(row["is_active"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def count_users(self) -> int:
        with self._connect() as connection:
            row = connection.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        return int(row["cnt"]) if row else 0

    def update_user(
        self,
        user_id: str,
        *,
        role: str | None = None,
        is_active: bool | None = None,
        name: str | None = None,
    ) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                return None
            new_role = role if role is not None else row["role"]
            new_active = (1 if is_active else 0) if is_active is not None else row["is_active"]
            new_name = name if name is not None else row["name"]
            connection.execute(
                "UPDATE users SET role = ?, is_active = ?, name = ? WHERE id = ?",
                (new_role, new_active, new_name, user_id),
            )
        return self.get_user_by_id(user_id)

    # ─── ANALYTICS ────────────────────────────────────────────────────

    def get_analytics(self, organization_id: str | None = None) -> dict:
        calls = self.list_calls(organization_id)
        tickets = self.list_tickets(organization_id)
        docs = self.list_knowledge(organization_id)
        wa_logs = self.list_whatsapp_messages(organization_id)

        intent_counts: dict[str, int] = {}
        sentiment_counts: dict[str, int] = {}
        total_turns = 0
        active_calls = 0
        for call in calls:
            total_turns += len(call.get("turns") or [])
            if (call.get("status") or "active") == "active":
                active_calls += 1
            intent = call.get("intent") or "unknown"
            intent_counts[intent] = intent_counts.get(intent, 0) + 1
            sentiment = call.get("sentiment") or "neutral"
            sentiment_counts[sentiment] = sentiment_counts.get(sentiment, 0) + 1

        ticket_status_counts: dict[str, int] = {status: 0 for status in VALID_TICKET_STATUSES}
        ticket_priority_counts: dict[str, int] = {priority: 0 for priority in VALID_TICKET_PRIORITIES}
        for ticket in tickets:
            ticket_status_counts[ticket.status] = ticket_status_counts.get(ticket.status, 0) + 1
            ticket_priority_counts[ticket.priority] = ticket_priority_counts.get(ticket.priority, 0) + 1

        resolved = ticket_status_counts.get("resolved", 0) + ticket_status_counts.get("closed", 0)
        resolution_rate = round((resolved / len(tickets)) * 100, 1) if tickets else 0.0
        avg_turns = round(total_turns / len(calls), 1) if calls else 0.0

        return {
            "organization_id": organization_id or "all",
            "total_calls": len(calls),
            "active_calls": active_calls,
            "completed_calls": len(calls) - active_calls,
            "avg_turns_per_call": avg_turns,
            "total_tickets": len(tickets),
            "open_tickets": ticket_status_counts.get("open", 0),
            "in_progress_tickets": ticket_status_counts.get("in_progress", 0),
            "resolved_tickets": resolved,
            "resolution_rate_pct": resolution_rate,
            "knowledge_docs": len(docs),
            "whatsapp_messages": len(wa_logs),
            "intents": intent_counts,
            "sentiments": sentiment_counts,
            "ticket_statuses": ticket_status_counts,
            "ticket_priorities": ticket_priority_counts,
        }
