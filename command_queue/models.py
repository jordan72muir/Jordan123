"""
Data models for the Acme command queue prototype.

Scope: queue visibility, duplicate prevention, conflict detection,
supervisor priority routing, and lightweight audit trail.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class CommandState(str, Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED_DUPLICATE = "blocked_duplicate"
    BLOCKED_CONFLICT = "blocked_conflict"
    AWAITING_SUPERVISOR_CONFIRMATION = "awaiting_supervisor_confirmation"


class Priority(str, Enum):
    NORMAL = "normal"
    SUPERVISOR = "supervisor"


@dataclass
class RouteCommand:
    robot_id: str
    route_action: str          # e.g. "reroute_to_zone_A", "return_to_dock"
    operator_id: str
    priority: Priority = Priority.NORMAL
    command_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    state: CommandState = CommandState.QUEUED
    submitted_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    conflict_with: Optional[str] = None    # command_id of the conflicting command
    duplicate_of: Optional[str] = None    # command_id of the original submission
    note: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "command_id": self.command_id,
            "robot_id": self.robot_id,
            "route_action": self.route_action,
            "operator_id": self.operator_id,
            "priority": self.priority.value,
            "state": self.state.value,
            "submitted_at": self.submitted_at.isoformat() + "Z",
            "updated_at": self.updated_at.isoformat() + "Z",
            "conflict_with": self.conflict_with,
            "duplicate_of": self.duplicate_of,
            "note": self.note,
        }


@dataclass
class AuditEntry:
    command_id: str
    event: str              # e.g. "submitted", "state_changed", "conflict_detected"
    detail: str
    actor: str
    timestamp: datetime = field(default_factory=datetime.utcnow)

    def to_dict(self) -> dict:
        return {
            "command_id": self.command_id,
            "event": self.event,
            "detail": self.detail,
            "actor": self.actor,
            "timestamp": self.timestamp.isoformat() + "Z",
        }
