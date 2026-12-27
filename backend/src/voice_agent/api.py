import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from voice_agent.platform import PlatformService
from voice_agent.storage import SQLiteStore


class KnowledgeRequest(BaseModel):
    organization_id: str
    text: str
    title: str | None = None
    category: str = "general"


class TurnRequest(BaseModel):
    organization_id: str
    caller_phone: str
    text: str
    language: str = "unknown"
    call_id: str | None = None


class TicketUpdateRequest(BaseModel):
    status: str | None = None
    priority: str | None = None
    title: str | None = None
    description: str | None = None


def create_app(db_path: str | None = None) -> FastAPI:
    app = FastAPI(title="VoxDesk", version="0.2.0")
    resolved_db = db_path or os.getenv("DATABASE_PATH") or os.getenv("VOICE_AGENT_DB_PATH") or "data/voice_agent.db"
    service = PlatformService.local(store=SQLiteStore(Path(resolved_db)))

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/analytics")
    def analytics(organization_id: str | None = None) -> dict:
        return service.get_analytics(organization_id)

    @app.post("/knowledge")
    def add_knowledge(request: KnowledgeRequest) -> dict:
        return service.add_knowledge(
            organization_id=request.organization_id,
            text=request.text,
            title=request.title,
            category=request.category,
        )

    @app.get("/knowledge")
    def list_knowledge(organization_id: str | None = None, q: str | None = None) -> dict:
        return {"knowledge": service.list_knowledge(organization_id, query=q)}

    @app.post("/calls/turn")
    def calls_turn(request: TurnRequest) -> dict:
        return service.handle_support_turn(
            organization_id=request.organization_id,
            caller_phone=request.caller_phone,
            text=request.text,
            language=request.language,
            call_id=request.call_id,
        )

    @app.post("/simulate/turn")
    def simulate_turn(request: TurnRequest) -> dict:
        return calls_turn(request)

    @app.post("/calls/{call_id}/end")
    def end_call(call_id: str) -> dict:
        ended = service.end_call(call_id)
        if not ended:
            raise HTTPException(status_code=404, detail="call_not_found")
        return ended

    @app.get("/tickets")
    def list_tickets(organization_id: str | None = None, status: str | None = None, priority: str | None = None) -> dict:
        return {"tickets": service.list_tickets(organization_id=organization_id, status=status, priority=priority)}

    @app.patch("/tickets/{ticket_id}")
    def update_ticket(ticket_id: str, request: TicketUpdateRequest) -> dict:
        try:
            updated = service.update_ticket(
                ticket_id,
                status=request.status,
                priority=request.priority,
                title=request.title,
                description=request.description,
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if not updated:
            raise HTTPException(status_code=404, detail="ticket_not_found")
        return updated

    return app


app = create_app()
