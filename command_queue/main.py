"""
Acme command queue — FastAPI REST layer.

Endpoints:
  POST   /commands                        Submit a route command
  POST   /commands/{id}/confirm           Confirm a supervisor override
  POST   /commands/{id}/advance           Advance command state (demo helper)
  POST   /commands/{id}/fail              Fail a command (demo helper)
  GET    /queue                           Queue state + depth
  GET    /audit                           Audit log
  GET    /health                          Health check
"""

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from typing import Optional
import uvicorn

from models import Priority
from service import CommandQueueService

app = FastAPI(
    title="Acme Command Queue Prototype",
    description=(
        "Demonstrates queue visibility, duplicate prevention, conflict detection, "
        "and supervisor priority routing for warehouse robot route commands."
    ),
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

svc = CommandQueueService()


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class SubmitCommandRequest(BaseModel):
    robot_id: str
    route_action: str
    operator_id: str
    priority: Optional[str] = "normal"


class ConfirmRequest(BaseModel):
    confirming_operator_id: str


class FailRequest(BaseModel):
    reason: str
    actor: Optional[str] = "system"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/commands", summary="Submit a route command")
def submit_command(body: SubmitCommandRequest):
    try:
        priority = Priority(body.priority)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid priority '{body.priority}'. Use 'normal' or 'supervisor'.")
    result = svc.submit_command(
        robot_id=body.robot_id,
        route_action=body.route_action,
        operator_id=body.operator_id,
        priority=priority,
    )
    return result


@app.post("/commands/{command_id}/confirm", summary="Confirm a supervisor override")
def confirm_override(command_id: str, body: ConfirmRequest):
    result = svc.confirm_supervisor_override(command_id, body.confirming_operator_id)
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@app.post("/commands/{command_id}/advance", summary="Advance command state (demo helper)")
def advance_command(command_id: str, actor: Optional[str] = "system"):
    result = svc.advance_command(command_id, actor)
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@app.post("/commands/{command_id}/fail", summary="Fail a command (demo helper)")
def fail_command(command_id: str, body: FailRequest):
    result = svc.fail_command(command_id, body.reason, body.actor or "system")
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@app.get("/queue", summary="Get current queue state")
def get_queue():
    return svc.get_queue()


@app.get("/audit", summary="Get audit log")
def get_audit():
    return svc.get_audit_log()


# ---------------------------------------------------------------------------
# Static UI
# ---------------------------------------------------------------------------
app.mount("/ui", StaticFiles(directory="ui", html=True), name="ui")


if __name__ == "__main__":
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
