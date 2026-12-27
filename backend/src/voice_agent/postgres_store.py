import importlib.util
import json
import os
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import uuid4

from voice_agent.domain import CallSession, KnowledgeHit, Ticket
from voice_agent.knowledge import TOKEN_RE, STOPWORDS, rank_document, tokenize
from voice_agent.storage import VALID_TICKET_PRIORITIES, VALID_TICKET_STATUSES, utc_now_iso
from voice_agent.vector_store import EmbeddingProvider, cosine_similarity, create_embedding_provider, format_pgvector_literal


def is_psycopg_installed() -> bool:
    return importlib.util.find_spec("psycopg") is not None


class PostgresStore:
    """Postgres (+ optional pgvector) storage backend matching the SQLiteStore interface."""

    def __init__(
        self,
        database_url: str | None = None,
        *,
        use_pgvector: bool = True,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self.database_url = (database_url or os.getenv("DATABASE_URL", "")).strip()
        if not self.database_url:
            raise ValueError("DATABASE_URL is required when DB_BACKEND=postgres.")
        self.use_pgvector = use_pgvector
        self.embedding_provider = embedding_provider or create_embedding_provider()
        self._pgvector_ready = False

    @contextmanager
    def _connect(self) -> Iterator[Any]:
        if not is_psycopg_installed():
            raise RuntimeError(
                "psycopg is not installed. Install optional Postgres deps with: pip install -e '.[postgres]'"
            )
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(self.database_url, row_factory=dict_row)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def migrate(self) -> None:
        dim = self.embedding_provider.dim
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS knowledge_documents (
                    id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    title TEXT,
                    category TEXT NOT NULL DEFAULT 'general',
                    text TEXT NOT NULL,
                    embedding_json TEXT,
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
                    confidence DOUBLE PRECISION,
                    summary TEXT,
                    metadata_json TEXT,
                    created_at TEXT,
                    ended_at TEXT
                );
                CREATE TABLE IF NOT EXISTS call_turns (
                    id BIGSERIAL PRIMARY KEY,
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
                    dry_run BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TEXT
                );
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    organization_id TEXT NOT NULL,
                    email TEXT UNIQUE NOT NULL,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_pg_knowledge_org ON knowledge_documents(organization_id);
                CREATE INDEX IF NOT EXISTS idx_pg_calls_org ON calls(organization_id);
                CREATE INDEX IF NOT EXISTS idx_pg_turns_call ON call_turns(call_id);
                CREATE INDEX IF NOT EXISTS idx_pg_tickets_org ON tickets(organization_id);
                CREATE INDEX IF NOT EXISTS idx_pg_whatsapp_org ON whatsapp_messages(organization_id);
                """
            )
            if self.use_pgvector:
                try:
                    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
                    conn.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS knowledge_vectors (
                            document_id TEXT PRIMARY KEY REFERENCES knowledge_documents(id) ON DELETE CASCADE,
                            organization_id TEXT NOT NULL,
                            embedding vector({int(dim)}) NOT NULL
                        )
                        """
                    )
                    self._pgvector_ready = True
                except Exception:
                    self._pgvector_ready = False

    def build_pgvector_query(self, organization_id: str, embedding: list[float], limit: int = 3) -> tuple[str, tuple[Any, ...]]:
        """Testable SQL builder for cosine distance search with pgvector."""
        literal = format_pgvector_literal(embedding)
        sql = (
            "SELECT d.id, d.title, d.category, d.text, (1 - (v.embedding <=> %s::vector)) AS score "
            "FROM knowledge_vectors v "
            "JOIN knowledge_documents d ON d.id = v.document_id "
            "WHERE v.organization_id = %s "
            "ORDER BY v.embedding <=> %s::vector ASC "
            "LIMIT %s"
        )
        return sql, (literal, organization_id, literal, limit)

    # ─── KNOWLEDGE ────────────────────────────────────────────────────

    def add_knowledge(self, organization_id: str, text: str, title: str | None = None, category: str = "general") -> str:
        document_id = f"DOC-{uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        vec = self.embedding_provider.embed(f"{title or ''} {text}".strip())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO knowledge_documents (id, organization_id, title, category, text, embedding_json, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (document_id, organization_id, title, category or "general", text, json.dumps(vec), now),
            )
            if self._pgvector_ready:
                conn.execute(
                    """
                    INSERT INTO knowledge_vectors (document_id, organization_id, embedding)
                    VALUES (%s, %s, %s::vector)
                    ON CONFLICT (document_id) DO UPDATE SET embedding = EXCLUDED.embedding
                    """,
                    (document_id, organization_id, format_pgvector_literal(vec)),
                )
        return document_id

    def update_knowledge(
        self,
        document_id: str,
        text: str | None = None,
        title: str | None = None,
        category: str | None = None,
    ) -> dict | None:
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM knowledge_documents WHERE id = %s",
                (document_id,),
            ).fetchone()
            if not existing:
                return None
            new_text = text if text is not None else existing["text"]
            new_title = title if title is not None else existing["title"]
            new_category = category if category is not None else existing["category"]
            vec = self.embedding_provider.embed(f"{new_title or ''} {new_text}".strip())
            conn.execute(
                "UPDATE knowledge_documents SET title=%s, category=%s, text=%s, embedding_json=%s WHERE id=%s",
                (new_title, new_category, new_text, json.dumps(vec), document_id),
            )
            if self._pgvector_ready:
                conn.execute(
                    "UPDATE knowledge_vectors SET embedding=%s::vector WHERE document_id=%s",
                    (format_pgvector_literal(vec), document_id),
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
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM knowledge_documents WHERE id = %s", (document_id,))
            return cur.rowcount > 0

    def list_knowledge(self, organization_id: str | None = None, query: str | None = None) -> list[dict]:
        with self._connect() as conn:
            if organization_id:
                rows = conn.execute(
                    "SELECT id, organization_id, title, category, text, created_at FROM knowledge_documents WHERE organization_id=%s ORDER BY created_at DESC",
                    (organization_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, organization_id, title, category, text, created_at FROM knowledge_documents ORDER BY created_at DESC"
                ).fetchall()
        docs = [dict(r) for r in rows]
        if query and query.strip():
            lowered = query.strip().lower()
            docs = [
                d for d in docs
                if lowered in d["text"].lower() or lowered in (d.get("title") or "").lower() or lowered in (d.get("category") or "").lower()
            ]
        return docs

    def search_knowledge(self, organization_id: str, query: str, limit: int = 3) -> list[KnowledgeHit]:
        q_vec = self.embedding_provider.embed(query)
        if self._pgvector_ready:
            sql, params = self.build_pgvector_query(organization_id, q_vec, limit=limit)
            with self._connect() as conn:
                rows = conn.execute(sql, params).fetchall()
            return [
                KnowledgeHit(
                    document_id=r["id"],
                    text=r["text"],
                    score=round(max(0.0, min(1.0, float(r["score"]))), 4),
                    title=r["title"],
                    category=r["category"] or "general",
                )
                for r in rows
                if float(r["score"]) > 0.1
            ]

        query_tokens = tokenize(query)
        raw_query_tokens = {tok.lower() for tok in TOKEN_RE.findall(query) if tok.lower() not in STOPWORDS}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title, category, text, embedding_json FROM knowledge_documents WHERE organization_id=%s",
                (organization_id,),
            ).fetchall()
        ranked: list[tuple[float, KnowledgeHit]] = []
        for row in rows:
            lex_score, lex_rank = rank_document(query_tokens, row["text"], row["title"], raw_query_tokens)
            vec_score = 0.0
            if row.get("embedding_json"):
                vec_score = cosine_similarity(q_vec, json.loads(row["embedding_json"]))
            combined = 0.55 * lex_rank + 0.45 * vec_score
            if combined > 0.12:
                ranked.append(
                    (
                        combined,
                        KnowledgeHit(
                            document_id=row["id"],
                            text=row["text"],
                            score=round(min(1.0, max(lex_score, combined)), 4),
                            title=row["title"],
                            category=row["category"] or "general",
                        ),
                    )
                )
        ranked.sort(key=lambda item: item[0], reverse=True)
        return [hit for _rank, hit in ranked[:limit]]

    # ─── CALLS ────────────────────────────────────────────────────────

    def get_call(self, call_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM calls WHERE id=%s", (call_id,)).fetchone()
        if not row:
            return None
        return self._row_to_call(row)

    def _row_to_call(self, row: dict) -> dict:
        meta = json.loads(row["metadata_json"]) if row.get("metadata_json") else {}
        return {
            "id": row["id"],
            "organization_id": row["organization_id"],
            "caller_phone": row["caller_phone"],
            "mode": row["mode"],
            "language": row["language"],
            "status": row.get("status") or "active",
            "intent": row.get("intent"),
            "sentiment": row.get("sentiment") or "neutral",
            "confidence": row.get("confidence"),
            "summary": row.get("summary"),
            "metadata": meta,
            "created_at": row.get("created_at"),
            "ended_at": row.get("ended_at"),
            "turns": self.get_call_transcript(row["id"]),
        }

    def save_call_session(self, session: CallSession) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO calls (id, organization_id, caller_phone, mode, language, status, metadata_json, created_at)
                VALUES (%s, %s, %s, %s, %s, 'active', %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    organization_id = EXCLUDED.organization_id,
                    caller_phone = EXCLUDED.caller_phone,
                    mode = EXCLUDED.mode,
                    language = EXCLUDED.language,
                    metadata_json = EXCLUDED.metadata_json
                """,
                (
                    session.id,
                    session.organization_id,
                    session.caller_phone,
                    session.mode.value,
                    session.language,
                    json.dumps(session.metadata or {}),
                    utc_now_iso(),
                ),
            )

    def update_call_outcome(self, call_id: str, **kwargs: Any) -> None:
        mapping = {
            "language": "language",
            "intent": "intent",
            "sentiment": "sentiment",
            "confidence": "confidence",
            "summary": "summary",
            "status": "status",
            "ended_at": "ended_at",
        }
        updates: list[str] = []
        values: list[Any] = []
        for k, col in mapping.items():
            if kwargs.get(k) is not None:
                updates.append(f"{col}=%s")
                values.append(kwargs[k])
        if kwargs.get("metadata") is not None:
            updates.append("metadata_json=%s")
            values.append(json.dumps(kwargs["metadata"]))
        if not updates:
            return
        values.append(call_id)
        with self._connect() as conn:
            conn.execute(f"UPDATE calls SET {', '.join(updates)} WHERE id=%s", tuple(values))

    def append_call_turn(self, call_id: str, speaker: str, text: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO call_turns (call_id, speaker, text, created_at) VALUES (%s, %s, %s, %s)",
                (call_id, speaker, text, utc_now_iso()),
            )

    def get_call_transcript(self, call_id: str) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT speaker, text FROM call_turns WHERE call_id=%s ORDER BY id",
                (call_id,),
            ).fetchall()
        return [f"{r['speaker']}: {r['text']}" for r in rows]

    def list_calls(self, organization_id: str | None = None) -> list[dict]:
        with self._connect() as conn:
            if organization_id:
                rows = conn.execute(
                    "SELECT * FROM calls WHERE organization_id=%s ORDER BY created_at DESC",
                    (organization_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM calls ORDER BY created_at DESC").fetchall()
        return [self._row_to_call(r) for r in rows]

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
        ticket = Ticket(
            id=f"TCK-{uuid4().hex[:8].upper()}",
            organization_id=organization_id,
            caller_phone=caller_phone,
            call_id=call_id,
            title=title,
            description=description,
            status=status if status in VALID_TICKET_STATUSES else "open",
            priority=priority if priority in VALID_TICKET_PRIORITIES else "medium",
            created_at=now,
            updated_at=now,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tickets (id, organization_id, caller_phone, title, description, call_id, status, priority, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    ticket.id, ticket.organization_id, ticket.caller_phone, ticket.title,
                    ticket.description, ticket.call_id, ticket.status, ticket.priority, now, now,
                ),
            )
        return ticket

    def get_ticket_for_call(self, call_id: str) -> Ticket | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tickets WHERE call_id=%s ORDER BY created_at DESC LIMIT 1",
                (call_id,),
            ).fetchone()
        return Ticket(**{k: row[k] for k in Ticket.__dataclass_fields__}) if row else None

    def update_ticket(self, ticket_id: str, **kwargs: Any) -> Ticket | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tickets WHERE id=%s", (ticket_id,)).fetchone()
            if not row:
                return None
            new_status = kwargs.get("status") if kwargs.get("status") is not None else row["status"]
            new_priority = kwargs.get("priority") if kwargs.get("priority") is not None else row["priority"]
            if new_status not in VALID_TICKET_STATUSES:
                raise ValueError(f"Invalid ticket status: {new_status}")
            if new_priority not in VALID_TICKET_PRIORITIES:
                raise ValueError(f"Invalid ticket priority: {new_priority}")
            new_title = kwargs.get("title") if kwargs.get("title") is not None else row["title"]
            new_desc = kwargs.get("description") if kwargs.get("description") is not None else row["description"]
            now = utc_now_iso()
            conn.execute(
                "UPDATE tickets SET status=%s, priority=%s, title=%s, description=%s, updated_at=%s WHERE id=%s",
                (new_status, new_priority, new_title, new_desc, now, ticket_id),
            )
        return Ticket(
            id=row["id"], organization_id=row["organization_id"], caller_phone=row["caller_phone"],
            title=new_title, description=new_desc, call_id=row["call_id"],
            status=new_status, priority=new_priority, created_at=row["created_at"], updated_at=now,
        )

    def delete_ticket(self, ticket_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM tickets WHERE id=%s", (ticket_id,))
            return cur.rowcount > 0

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
            clauses.append("organization_id=%s")
            params.append(organization_id)
        if status:
            clauses.append("status=%s")
            params.append(status)
        if priority:
            clauses.append("priority=%s")
            params.append(priority)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM tickets {where_sql} ORDER BY created_at DESC", tuple(params)).fetchall()
        tickets = [Ticket(**{k: r[k] for k in Ticket.__dataclass_fields__}) for r in rows]
        if query and query.strip():
            lowered = query.strip().lower()
            tickets = [
                t for t in tickets
                if lowered in t.id.lower() or lowered in t.title.lower() or lowered in t.description.lower()
            ]
        return tickets

    # ─── WHATSAPP & USERS & ANALYTICS ─────────────────────────────────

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
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO whatsapp_messages (id, organization_id, call_id, ticket_id, to_phone, body, dry_run, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (msg_id, organization_id, call_id, ticket_id, to_phone, body, dry_run, now),
            )
        return {
            "id": msg_id, "organization_id": organization_id, "call_id": call_id,
            "ticket_id": ticket_id, "to_phone": to_phone, "body": body, "dry_run": dry_run, "created_at": now,
        }

    def list_whatsapp_messages(self, organization_id: str | None = None) -> list[dict]:
        with self._connect() as conn:
            if organization_id:
                rows = conn.execute(
                    "SELECT * FROM whatsapp_messages WHERE organization_id=%s ORDER BY created_at DESC",
                    (organization_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM whatsapp_messages ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def create_user(self, organization_id: str, email: str, name: str, role: str, password_hash: str) -> dict:
        user_id = f"USR-{uuid4().hex[:8].upper()}"
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO users (id, organization_id, email, name, role, password_hash, is_active, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, TRUE, %s)
                """,
                (user_id, organization_id, email.lower(), name, role, password_hash, now),
            )
        return {
            "id": user_id, "organization_id": organization_id, "email": email.lower(),
            "name": name, "role": role, "is_active": True, "created_at": now,
        }

    def get_user_by_email(self, email: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE email=%s", (email.lower(),)).fetchone()
        return dict(row) if row else None

    def get_user_by_id(self, user_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT id, organization_id, email, name, role, is_active, created_at FROM users WHERE id=%s", (user_id,)).fetchone()
        return dict(row) if row else None

    def list_users(self, organization_id: str | None = None) -> list[dict]:
        with self._connect() as conn:
            if organization_id:
                rows = conn.execute(
                    "SELECT id, organization_id, email, name, role, is_active, created_at FROM users WHERE organization_id=%s ORDER BY created_at DESC",
                    (organization_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, organization_id, email, name, role, is_active, created_at FROM users ORDER BY created_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def count_users(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        return int(row["cnt"]) if row else 0

    def update_user(self, user_id: str, *, role: str | None = None, is_active: bool | None = None, name: str | None = None) -> dict | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id=%s", (user_id,)).fetchone()
            if not row:
                return None
            new_role = role if role is not None else row["role"]
            new_active = is_active if is_active is not None else row["is_active"]
            new_name = name if name is not None else row["name"]
            conn.execute(
                "UPDATE users SET role=%s, is_active=%s, name=%s WHERE id=%s",
                (new_role, new_active, new_name, user_id),
            )
        return self.get_user_by_id(user_id)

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
            intent_counts[call.get("intent") or "unknown"] = intent_counts.get(call.get("intent") or "unknown", 0) + 1
            sentiment_counts[call.get("sentiment") or "neutral"] = sentiment_counts.get(call.get("sentiment") or "neutral", 0) + 1
        statuses = {s: 0 for s in VALID_TICKET_STATUSES}
        priorities = {p: 0 for p in VALID_TICKET_PRIORITIES}
        for t in tickets:
            statuses[t.status] = statuses.get(t.status, 0) + 1
            priorities[t.priority] = priorities.get(t.priority, 0) + 1
        resolved = statuses["resolved"] + statuses["closed"]
        return {
            "organization_id": organization_id or "all",
            "total_calls": len(calls),
            "active_calls": active_calls,
            "completed_calls": len(calls) - active_calls,
            "avg_turns_per_call": round(total_turns / len(calls), 1) if calls else 0.0,
            "total_tickets": len(tickets),
            "open_tickets": statuses["open"],
            "in_progress_tickets": statuses["in_progress"],
            "resolved_tickets": resolved,
            "resolution_rate_pct": round((resolved / len(tickets)) * 100, 1) if tickets else 0.0,
            "knowledge_docs": len(docs),
            "whatsapp_messages": len(wa_logs),
            "intents": intent_counts,
            "sentiments": sentiment_counts,
            "ticket_statuses": statuses,
            "ticket_priorities": priorities,
        }
