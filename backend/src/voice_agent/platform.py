import os
from pathlib import Path
from uuid import uuid4

from voice_agent.domain import ActionType, CallMode, CallSession
from voice_agent.llm import LLMClient, active_llm_runtime_name, create_llm_client
from voice_agent.storage import SQLiteStore, utc_now_iso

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


class PlatformService:
    def __init__(self, store: SQLiteStore, llm_client: LLMClient) -> None:
        self.store = store
        self.llm_client = llm_client
        self.store.migrate()

    @classmethod
    def local(cls, store: SQLiteStore | None = None, llm_client: LLMClient | None = None) -> "PlatformService":
        default_store = store or SQLiteStore(Path("data") / "voice_agent.db")
        return cls(store=default_store, llm_client=llm_client or create_llm_client())

    def runtime_info(self, tts_provider: str = "unknown") -> dict:
        return {
            "version": "0.2.0",
            "llm_runtime": active_llm_runtime_name(self.llm_client),
            "tts_provider": tts_provider,
            "whatsapp_dry_run": os.getenv("WHATSAPP_DRY_RUN", "true").lower() != "false",
            "exotel_dry_run": os.getenv("EXOTEL_DRY_RUN", "true").lower() != "false",
            "storage": "sqlite",
        }

    # ─── KNOWLEDGE ────────────────────────────────────────────────────

    def add_knowledge(
        self,
        organization_id: str,
        text: str,
        title: str | None = None,
        category: str = "general",
    ) -> dict:
        document_id = self.store.add_knowledge(organization_id, text, title=title, category=category)
        return {
            "status": "stored",
            "document_id": document_id,
            "title": title,
            "category": category or "general",
        }

    def update_knowledge(
        self,
        document_id: str,
        text: str | None = None,
        title: str | None = None,
        category: str | None = None,
    ) -> dict | None:
        return self.store.update_knowledge(document_id, text=text, title=title, category=category)

    def delete_knowledge(self, document_id: str) -> bool:
        return self.store.delete_knowledge(document_id)

    def list_knowledge(self, organization_id: str | None = None, query: str | None = None) -> list[dict]:
        return self.store.list_knowledge(organization_id, query=query)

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
