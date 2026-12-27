import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from voice_agent.domain import ActionType, CallMode, CallSession
from voice_agent.llm import LLMClient, active_llm_runtime_name, create_llm_client
from voice_agent.security import VALID_ROLES, hash_password, verify_password
from voice_agent.storage import SQLiteStore, utc_now_iso
from voice_agent.stt import is_faster_whisper_installed
from voice_agent.vector_store import ChromaVectorStore, EmbeddingProvider, create_embedding_provider

DEMO_POLICIES = [
    {
        "title": "Payment deducted, order missing",
        "category": "payments",
        "text": (
            "If payment is deducted via UPI, card, or net banking but the order is not visible, "
            "create a priority support ticket, collect the order ID or payment reference (UTR/TXN), "
            "and assure the customer that reconciliation completes within 3-5 business days."
        ),
    },
    {
        "title": "Refund timeline policy",
        "category": "refunds",
        "text": (
            "Approved refunds are initiated within 24 hours. UPI refunds reflect in 2-3 business days, "
            "while credit/debit card refunds take 5-7 business days depending on the bank."
        ),
    },
    {
        "title": "Order cancellation window",
        "category": "orders",
        "text": (
            "Customers can cancel any order free of charge before it is dispatched. Once dispatched, "
            "they can refuse delivery at the doorstep for a full automatic refund."
        ),
    },
    {
        "title": "Login & OTP troubleshooting",
        "category": "account",
        "text": (
            "If OTP is not received within 60 seconds, ask the customer to verify network signal, "
            "check spam/SMS blocked list, and open a ticket if the account remains locked after 3 tries."
        ),
    },
    {
        "title": "Human agent escalation SLA",
        "category": "general",
        "text": (
            "Urgent complaints, repeated payment failures, or customers requesting a human manager "
            "receive an urgent callback within 30 minutes during 9 AM - 9 PM IST support hours."
        ),
    },
]


def create_configured_store(db_path: str | Path | None = None, embedding_provider: EmbeddingProvider | None = None) -> Any:
    backend = os.getenv("DB_BACKEND", "sqlite").strip().lower()
    embedder = embedding_provider or create_embedding_provider()
    if backend == "postgres":
        from voice_agent.postgres_store import PostgresStore

        use_pgvector = os.getenv("VECTOR_BACKEND", "pgvector").strip().lower() == "pgvector"
        return PostgresStore(use_pgvector=use_pgvector, embedding_provider=embedder)
    resolved = db_path or os.getenv("DATABASE_PATH") or os.getenv("VOICE_AGENT_DB_PATH") or "data/voice_agent.db"
    return SQLiteStore(Path(resolved), embedding_provider=embedder)


class PlatformService:
    def __init__(
        self,
        store: Any,
        llm_client: LLMClient,
        *,
        chroma_store: ChromaVectorStore | None = None,
    ) -> None:
        self.store = store
        self.llm_client = llm_client
        self.chroma_store = chroma_store
        self.vector_backend = os.getenv("VECTOR_BACKEND", "sqlite").strip().lower()
        if self.chroma_store is None and self.vector_backend == "chroma":
            self.chroma_store = ChromaVectorStore()
        self.store.migrate()
        self._bootstrap_admin_from_env()

    @classmethod
    def local(
        cls,
        store: Any | None = None,
        llm_client: LLMClient | None = None,
        chroma_store: ChromaVectorStore | None = None,
    ) -> "PlatformService":
        default_store = store or create_configured_store()
        return cls(
            store=default_store,
            llm_client=llm_client or create_llm_client(),
            chroma_store=chroma_store,
        )

    def _bootstrap_admin_from_env(self) -> None:
        admin_email = os.getenv("ADMIN_EMAIL", "").strip().lower()
        admin_password = os.getenv("ADMIN_PASSWORD", "").strip()
        admin_org = os.getenv("ADMIN_ORG_ID", "demo-org").strip() or "demo-org"
        if admin_email and admin_password and self.store.count_users() == 0:
            self.store.create_user(
                organization_id=admin_org,
                email=admin_email,
                name=os.getenv("ADMIN_NAME", "VoxDesk Admin"),
                role="admin",
                password_hash=hash_password(admin_password),
            )

    def _active_db_backend(self) -> str:
        return "postgres" if type(self.store).__name__ == "PostgresStore" else "sqlite"

    def _active_vector_mode(self) -> str:
        if self.chroma_store is not None:
            return "chroma"
        if self._active_db_backend() == "postgres" and getattr(self.store, "_pgvector_ready", False):
            return "pgvector"
        return "hybrid_sqlite"

    def runtime_info(self, tts_provider: str = "unknown") -> dict:
        return {
            "version": "0.3.0",
            "llm_runtime": active_llm_runtime_name(self.llm_client),
            "tts_provider": tts_provider,
            "stt_provider": os.getenv("STT_PROVIDER", "faster_whisper"),
            "stt_available": is_faster_whisper_installed(),
            "storage": self._active_db_backend(),
            "vector_backend": self._active_vector_mode(),
            "embedding_provider": os.getenv("EMBEDDING_PROVIDER", "hash"),
            "auth_required": os.getenv("AUTH_REQUIRED", "false").lower() == "true",
            "whatsapp_dry_run": os.getenv("WHATSAPP_DRY_RUN", "true").lower() != "false",
            "exotel_dry_run": os.getenv("EXOTEL_DRY_RUN", "true").lower() != "false",
            "plivo_dry_run": os.getenv("PLIVO_DRY_RUN", "true").lower() != "false",
            "telephony_ws_endpoints": ["/ws/telephony/exotel", "/ws/telephony/plivo"],
            "user_count": self.store.count_users(),
        }

    # ─── USERS / AUTH ─────────────────────────────────────────────────

    def register_user(
        self,
        *,
        organization_id: str,
        email: str,
        name: str,
        password: str,
        role: str = "agent",
    ) -> dict:
        normalized_email = email.strip().lower()
        if "@" not in normalized_email:
            raise ValueError("Valid email address is required.")
        if role not in VALID_ROLES:
            raise ValueError(f"Invalid role: {role}")
        if self.store.get_user_by_email(normalized_email):
            raise ValueError("A user with this email already exists.")
        return self.store.create_user(
            organization_id=organization_id.strip() or "demo-org",
            email=normalized_email,
            name=name.strip() or normalized_email.split("@", 1)[0],
            role=role,
            password_hash=hash_password(password),
        )

    def authenticate_user(self, email: str, password: str) -> dict | None:
        user = self.store.get_user_by_email(email.strip().lower())
        if not user or not user.get("is_active"):
            return None
        if not verify_password(password, user["password_hash"]):
            return None
        return {k: v for k, v in user.items() if k != "password_hash"}

    def count_users(self) -> int:
        return self.store.count_users()

    def get_user(self, user_id: str) -> dict | None:
        return self.store.get_user_by_id(user_id)

    def list_users(self, organization_id: str | None = None) -> list[dict]:
        return self.store.list_users(organization_id)

    def update_user(
        self,
        user_id: str,
        *,
        role: str | None = None,
        is_active: bool | None = None,
        name: str | None = None,
    ) -> dict | None:
        if role is not None and role not in VALID_ROLES:
            raise ValueError(f"Invalid role: {role}")
        return self.store.update_user(user_id, role=role, is_active=is_active, name=name)

    # ─── KNOWLEDGE ────────────────────────────────────────────────────

    def _sync_chroma_upsert(self, doc_id: str, org_id: str, text: str, title: str | None, category: str) -> None:
        if self.chroma_store is None:
            return
        try:
            embedder = getattr(self.store, "embedding_provider", None) or create_embedding_provider()
            vec = embedder.embed(f"{title or ''} {text}".strip())
            self.chroma_store.upsert(
                document_id=doc_id,
                organization_id=org_id,
                text=text,
                embedding=vec,
                title=title,
                category=category,
            )
        except Exception as error:
            print(f"Chroma upsert fallback ({doc_id}): {error}")

    def _sync_chroma_delete(self, doc_id: str) -> None:
        if self.chroma_store is None:
            return
        try:
            self.chroma_store.delete(doc_id)
        except Exception as error:
            print(f"Chroma delete fallback ({doc_id}): {error}")

    def add_knowledge(
        self,
        organization_id: str,
        text: str,
        title: str | None = None,
        category: str = "general",
    ) -> dict:
        cat = category or "general"
        document_id = self.store.add_knowledge(organization_id, text, title=title, category=cat)
        self._sync_chroma_upsert(document_id, organization_id, text, title, cat)
        return {
            "status": "stored",
            "document_id": document_id,
            "title": title,
            "category": cat,
        }

    def update_knowledge(
        self,
        document_id: str,
        text: str | None = None,
        title: str | None = None,
        category: str | None = None,
    ) -> dict | None:
        updated = self.store.update_knowledge(document_id, text=text, title=title, category=category)
        if updated:
            self._sync_chroma_upsert(
                updated["id"], updated["organization_id"], updated["text"], updated.get("title"), updated.get("category", "general")
            )
        return updated

    def delete_knowledge(self, document_id: str) -> bool:
        deleted = self.store.delete_knowledge(document_id)
        if deleted:
            self._sync_chroma_delete(document_id)
        return deleted

    def list_knowledge(self, organization_id: str | None = None, query: str | None = None) -> list[dict]:
        return self.store.list_knowledge(organization_id, query=query)

    def search_knowledge(self, organization_id: str, query: str, limit: int = 3) -> dict:
        hits = []
        mode = self._active_vector_mode()
        if self.chroma_store is not None:
            try:
                embedder = getattr(self.store, "embedding_provider", None) or create_embedding_provider()
                hits = self.chroma_store.query(
                    organization_id=organization_id,
                    embedding=embedder.embed(query),
                    limit=limit,
                )
            except Exception as error:
                print(f"Chroma query fallback: {error}")
                hits = []
                mode = "hybrid_sqlite"
        if not hits:
            hits = self.store.search_knowledge(organization_id, query, limit=limit)
        return {
            "retrieval_mode": mode,
            "hits": [
                {
                    "document_id": hit.document_id,
                    "title": hit.title,
                    "category": hit.category,
                    "score": hit.score,
                    "text": hit.text,
                }
                for hit in hits
            ],
        }

    def seed_demo_knowledge(self, organization_id: str) -> dict:
        existing = self.store.list_knowledge(organization_id)
        existing_titles = {(doc.get("title") or "").lower() for doc in existing}
        added: list[str] = []
        for item in DEMO_POLICIES:
            if item["title"].lower() in existing_titles:
                continue
            doc_id = self.store.add_knowledge(
                organization_id=organization_id,
                title=item["title"],
                category=item["category"],
                text=item["text"],
            )
            self._sync_chroma_upsert(doc_id, organization_id, item["text"], item["title"], item["category"])
            added.append(doc_id)
        return {"status": "seeded", "added_count": len(added), "document_ids": added}

    # ─── CALLS & TURNS ────────────────────────────────────────────────

    def handle_support_turn(
        self,
        organization_id: str,
        caller_phone: str,
        text: str,
        language: str = "unknown",
        call_id: str | None = None,
    ) -> dict:
        existing_call = self.store.get_call(call_id) if call_id else None
        resolved_call_id = call_id if call_id else f"CALL-{uuid4().hex[:8].upper()}"
        existing_turns = list(existing_call.get("turns") or []) if existing_call else []
        merged_metadata = dict(existing_call.get("metadata") or {}) if existing_call else {}

        existing_ticket = self.store.get_ticket_for_call(resolved_call_id) if existing_call else None
        if existing_ticket:
            merged_metadata["ticket_id"] = existing_ticket.id

        session = CallSession(
            id=resolved_call_id,
            organization_id=organization_id,
            caller_phone=caller_phone,
            mode=CallMode.SUPPORT,
            language=language,
            transcript=existing_turns,
            metadata=merged_metadata,
        )
        self.store.save_call_session(session)
        self.store.append_call_turn(session.id, "customer", text)
        session.transcript.append(f"customer: {text}")

        knowledge = self.store.search_knowledge(organization_id, text)
        decision = self.llm_client.decide(session, text, knowledge)
        self.store.append_call_turn(session.id, "agent", decision.reply)
        session.transcript.append(f"agent: {decision.reply}")

        merged_entities = dict(merged_metadata.get("entities") or {})
        merged_entities.update(decision.entities or {})
        merged_metadata["entities"] = merged_entities
        if decision.citations:
            merged_citations = list(dict.fromkeys(list(merged_metadata.get("citations") or []) + decision.citations))
            merged_metadata["citations"] = merged_citations

        ticket = None
        ticket_updated = False
        actions_executed: list[ActionType] = [ActionType.REPLY]

        if ActionType.CREATE_TICKET in decision.actions:
            if existing_ticket:
                combined_desc = existing_ticket.description
                addition = decision.ticket_description or text
                if addition not in combined_desc:
                    combined_desc = f"{combined_desc}\n---\n{addition}"
                ticket = self.store.update_ticket(
                    existing_ticket.id,
                    description=combined_desc,
                    priority=decision.priority if decision.priority in ("high", "urgent") else existing_ticket.priority,
                )
                ticket_updated = True
            else:
                ticket = self.store.create_ticket(
                    organization_id=organization_id,
                    caller_phone=caller_phone,
                    call_id=session.id,
                    title=decision.ticket_title or "Support ticket from AI call",
                    description=decision.ticket_description or text,
                    priority=decision.priority,
                )
                merged_metadata["ticket_id"] = ticket.id
            actions_executed.append(ActionType.CREATE_TICKET)

        whatsapp_logged = False
        if ActionType.SEND_WHATSAPP in decision.actions:
            wa_body = decision.whatsapp_summary or f"Update on your VoxDesk support call {session.id}."
            if ticket and ticket.id not in wa_body:
                wa_body = f"{wa_body} Ticket ID: {ticket.id}."
            dry_run = os.getenv("WHATSAPP_DRY_RUN", "true").lower() != "false"
            self.store.log_whatsapp_message(
                organization_id=organization_id,
                to_phone=caller_phone,
                body=wa_body,
                call_id=session.id,
                ticket_id=ticket.id if ticket else (existing_ticket.id if existing_ticket else None),
                dry_run=dry_run,
            )
            whatsapp_logged = True
            actions_executed.append(ActionType.SEND_WHATSAPP)

        for action in decision.actions:
            if action not in actions_executed:
                actions_executed.append(action)

        self.store.update_call_outcome(
            session.id,
            language=decision.language,
            intent=decision.intent,
            sentiment=decision.sentiment,
            confidence=decision.confidence,
            metadata=merged_metadata,
        )

        active_ticket_id = ticket.id if ticket else (existing_ticket.id if existing_ticket else None)
        return {
            "call_id": session.id,
            "reply": decision.reply,
            "language": decision.language,
            "intent": decision.intent,
            "topic": decision.topic,
            "status": decision.status,
            "actions": [action.value for action in actions_executed],
            "ticket_id": active_ticket_id,
            "ticket_updated": ticket_updated,
            "whatsapp_logged": whatsapp_logged,
            "confidence": decision.confidence,
            "sentiment": decision.sentiment,
            "priority": decision.priority,
            "entities": merged_entities,
            "citations": decision.citations,
            "turn_count": len(session.transcript),
        }

    def end_call(self, call_id: str) -> dict | None:
        call = self.store.get_call(call_id)
        if not call:
            return None
        turns = call.get("turns") or []
        customer_turns = [t.split(": ", 1)[1] for t in turns if t.startswith("customer: ")]
        ticket = self.store.get_ticket_for_call(call_id)
        entities = (call.get("metadata") or {}).get("entities") or {}
        intent = call.get("intent") or "general"
        sentiment = call.get("sentiment") or "neutral"

        summary_parts = [f"Intent: {intent}", f"Sentiment: {sentiment}", f"Turns: {len(turns)}"]
        if entities:
            summary_parts.append("Captured: " + ", ".join(f"{k}={v}" for k, v in entities.items()))
        if ticket:
            summary_parts.append(f"Ticket: {ticket.id} ({ticket.priority}, {ticket.status})")
        elif customer_turns:
            summary_parts.append("Resolved without ticket")
        summary = " | ".join(summary_parts)

        self.store.update_call_outcome(
            call_id,
            status="completed",
            summary=summary,
            ended_at=utc_now_iso(),
        )
        return self.store.get_call(call_id)

    def get_call(self, call_id: str) -> dict | None:
        return self.store.get_call(call_id)

    def list_calls(self, organization_id: str | None = None) -> list[dict]:
        return self.store.list_calls(organization_id)

    def get_call_transcript(self, call_id: str) -> list[str]:
        return self.store.get_call_transcript(call_id)

    # ─── TICKETS ──────────────────────────────────────────────────────

    def list_tickets(
        self,
        organization_id: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        query: str | None = None,
    ) -> list[dict]:
        return [
            ticket.__dict__
            for ticket in self.store.list_tickets(
                organization_id=organization_id,
                status=status,
                priority=priority,
                query=query,
            )
        ]

    def update_ticket(
        self,
        ticket_id: str,
        *,
        status: str | None = None,
        priority: str | None = None,
        title: str | None = None,
        description: str | None = None,
    ) -> dict | None:
        updated = self.store.update_ticket(
            ticket_id,
            status=status,
            priority=priority,
            title=title,
            description=description,
        )
        return updated.__dict__ if updated else None

    def delete_ticket(self, ticket_id: str) -> bool:
        return self.store.delete_ticket(ticket_id)

    # ─── WHATSAPP & ANALYTICS ─────────────────────────────────────────

    def list_whatsapp_messages(self, organization_id: str | None = None) -> list[dict]:
        return self.store.list_whatsapp_messages(organization_id)

    def get_analytics(self, organization_id: str | None = None) -> dict:
        return self.store.get_analytics(organization_id)
