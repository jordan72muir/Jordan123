"""
Acme command queue service — core logic.

Approval-confirmed defaults:
  - Duplicate window:       30 seconds
  - Queued-warning delay:   10 seconds (returned in API responses)
  - Supervisor priority:    requires explicit confirmation before override
  - Audit fields:           command_id, event, detail, actor, timestamp
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Dict, List, Optional

from models import AuditEntry, CommandState, Priority, RouteCommand

# ---------------------------------------------------------------------------
# Constants (from approval notes)
# ---------------------------------------------------------------------------
DUPLICATE_WINDOW_SECONDS = 30
QUEUED_WARNING_THRESHOLD_SECONDS = 10


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class CommandQueueService:
    """
    In-process command queue for the Acme prototype.

    Thread-safe for the demo scenario; a production implementation would
    replace the in-memory store with a durable backend.
    """

    def __init__(self) -> None:
        self._commands: Dict[str, RouteCommand] = {}
        self._audit: List[AuditEntry] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def submit_command(
        self,
        robot_id: str,
        route_action: str,
        operator_id: str,
        priority: Priority = Priority.NORMAL,
    ) -> dict:
        """
        Submit a new route command.

        Returns a dict describing the outcome: accepted, duplicate_warning,
        conflict_detected, or awaiting_supervisor_confirmation.
        """
        with self._lock:
            now = _utcnow()

            # 1. Duplicate detection: same robot + route_action within 30 s
            duplicate = self._find_duplicate(robot_id, route_action, now)
            if duplicate:
                cmd = RouteCommand(
                    robot_id=robot_id,
                    route_action=route_action,
                    operator_id=operator_id,
                    priority=priority,
                    state=CommandState.BLOCKED_DUPLICATE,
                    duplicate_of=duplicate.command_id,
                    note=(
                        f"Duplicate of command {duplicate.command_id} submitted "
                        f"{int((now - duplicate.submitted_at).total_seconds())}s ago."
                    ),
                )
                self._commands[cmd.command_id] = cmd
                self._audit_event(
                    cmd.command_id,
                    "duplicate_blocked",
                    f"Matches {duplicate.command_id} within {DUPLICATE_WINDOW_SECONDS}s window",
                    operator_id,
                )
                return {
                    "status": "duplicate_warning",
                    "command": cmd.to_dict(),
                    "message": (
                        f"A command for robot {robot_id} with action '{route_action}' "
                        f"was already submitted {int((now - duplicate.submitted_at).total_seconds())}s ago "
                        f"and is still active. Submission blocked to prevent duplicate execution."
                    ),
                }

            # 2. Conflict detection: another active command targets the same robot
            #    with a *different* route action (simultaneous override conflict)
            conflict = self._find_conflict(robot_id, route_action)
            if conflict:
                if priority == Priority.SUPERVISOR:
                    # Supervisor priority: queue but require confirmation before override
                    cmd = RouteCommand(
                        robot_id=robot_id,
                        route_action=route_action,
                        operator_id=operator_id,
                        priority=priority,
                        state=CommandState.AWAITING_SUPERVISOR_CONFIRMATION,
                        conflict_with=conflict.command_id,
                        note=(
                            f"Supervisor override of conflicting command {conflict.command_id} "
                            f"(action: {conflict.route_action}). Awaiting confirmation."
                        ),
                    )
                    self._commands[cmd.command_id] = cmd
                    self._audit_event(
                        cmd.command_id,
                        "supervisor_confirmation_required",
                        f"Conflicts with {conflict.command_id}; supervisor must confirm override",
                        operator_id,
                    )
                    return {
                        "status": "awaiting_supervisor_confirmation",
                        "command": cmd.to_dict(),
                        "message": (
                            f"Supervisor-priority command queued for robot {robot_id}. "
                            f"It conflicts with an active command ({conflict.route_action}). "
                            "Please confirm the override to proceed."
                        ),
                    }
                else:
                    # Normal priority: block on conflict
                    cmd = RouteCommand(
                        robot_id=robot_id,
                        route_action=route_action,
                        operator_id=operator_id,
                        priority=priority,
                        state=CommandState.BLOCKED_CONFLICT,
                        conflict_with=conflict.command_id,
                        note=(
                            f"Conflicts with active command {conflict.command_id} "
                            f"(action: {conflict.route_action}, operator: {conflict.operator_id})."
                        ),
                    )
                    self._commands[cmd.command_id] = cmd
                    self._audit_event(
                        cmd.command_id,
                        "conflict_detected",
                        f"Conflicts with {conflict.command_id} ({conflict.route_action})",
                        operator_id,
                    )
                    return {
                        "status": "conflict_detected",
                        "command": cmd.to_dict(),
                        "message": (
                            f"Conflict detected: robot {robot_id} already has an active "
                            f"route override '{conflict.route_action}' by operator "
                            f"{conflict.operator_id}. Resolve the conflict before submitting."
                        ),
                    }

            # 3. Accept the command
            cmd = RouteCommand(
                robot_id=robot_id,
                route_action=route_action,
                operator_id=operator_id,
                priority=priority,
                state=CommandState.QUEUED,
            )
            self._commands[cmd.command_id] = cmd
            self._audit_event(cmd.command_id, "submitted", "Command accepted into queue", operator_id)
            return {
                "status": "accepted",
                "command": cmd.to_dict(),
                "message": f"Command queued for robot {robot_id}.",
                "queue_depth": self._active_queue_depth(),
                "queued_warning_threshold_seconds": QUEUED_WARNING_THRESHOLD_SECONDS,
            }

    def confirm_supervisor_override(self, command_id: str, confirming_operator_id: str) -> dict:
        """
        Confirm a supervisor-priority command that was awaiting confirmation.
        The conflicting lower-priority command is cancelled.
        """
        with self._lock:
            cmd = self._commands.get(command_id)
            if not cmd:
                return {"status": "error", "message": f"Command {command_id} not found."}
            if cmd.state != CommandState.AWAITING_SUPERVISOR_CONFIRMATION:
                return {
                    "status": "error",
                    "message": f"Command {command_id} is not awaiting confirmation (state: {cmd.state.value}).",
                }
            if cmd.priority != Priority.SUPERVISOR:
                return {"status": "error", "message": "Only supervisor-priority commands can be confirmed this way."}

            # Cancel the conflicting command
            if cmd.conflict_with and cmd.conflict_with in self._commands:
                conflicting = self._commands[cmd.conflict_with]
                self._set_state(conflicting, CommandState.FAILED, confirming_operator_id,
                                f"Superseded by supervisor command {command_id}")

            # Promote supervisor command to QUEUED
            self._set_state(cmd, CommandState.QUEUED, confirming_operator_id,
                            f"Supervisor override confirmed by {confirming_operator_id}")
            cmd.conflict_with = None
            cmd.note = f"Supervisor override confirmed by {confirming_operator_id}."

            return {
                "status": "confirmed",
                "command": cmd.to_dict(),
                "message": f"Supervisor command {command_id} confirmed and queued.",
            }

    def advance_command(self, command_id: str, actor: str = "system") -> dict:
        """
        Advance a QUEUED command to PROCESSING, then to SUCCEEDED.
        In production this would be driven by robot telemetry callbacks.
        """
        with self._lock:
            cmd = self._commands.get(command_id)
            if not cmd:
                return {"status": "error", "message": f"Command {command_id} not found."}

            transitions = {
                CommandState.QUEUED: CommandState.PROCESSING,
                CommandState.PROCESSING: CommandState.SUCCEEDED,
            }
            next_state = transitions.get(cmd.state)
            if not next_state:
                return {
                    "status": "error",
                    "message": f"Cannot advance command in state {cmd.state.value}.",
                }
            self._set_state(cmd, next_state, actor, f"Advanced to {next_state.value}")
            return {"status": "ok", "command": cmd.to_dict()}

    def fail_command(self, command_id: str, reason: str, actor: str = "system") -> dict:
        """Mark a command as FAILED."""
        with self._lock:
            cmd = self._commands.get(command_id)
            if not cmd:
                return {"status": "error", "message": f"Command {command_id} not found."}
            self._set_state(cmd, CommandState.FAILED, actor, reason)
            cmd.note = reason
            return {"status": "ok", "command": cmd.to_dict()}

    def get_queue(self) -> dict:
        """Return current queue state and depth."""
        with self._lock:
            now = _utcnow()
            commands = [c.to_dict() for c in self._commands.values()]
            active = [
                c for c in self._commands.values()
                if c.state in (CommandState.QUEUED, CommandState.PROCESSING,
                               CommandState.AWAITING_SUPERVISOR_CONFIRMATION)
            ]
            long_queued = [
                c for c in active
                if c.state == CommandState.QUEUED
                and (now - c.submitted_at).total_seconds() > QUEUED_WARNING_THRESHOLD_SECONDS
            ]
            return {
                "queue_depth": len(active),
                "long_queued_count": len(long_queued),
                "queued_warning_threshold_seconds": QUEUED_WARNING_THRESHOLD_SECONDS,
                "commands": commands,
            }

    def get_audit_log(self) -> list:
        with self._lock:
            return [e.to_dict() for e in self._audit]

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _find_duplicate(
        self, robot_id: str, route_action: str, now: datetime
    ) -> Optional[RouteCommand]:
        """
        Find an active command for the same robot + action submitted within
        the duplicate window.
        """
        active_states = {CommandState.QUEUED, CommandState.PROCESSING}
        for cmd in self._commands.values():
            if (
                cmd.robot_id == robot_id
                and cmd.route_action == route_action
                and cmd.state in active_states
                and (now - cmd.submitted_at).total_seconds() <= DUPLICATE_WINDOW_SECONDS
            ):
                return cmd
        return None

    def _find_conflict(self, robot_id: str, route_action: str) -> Optional[RouteCommand]:
        """
        Find an active command for the same robot with a *different* route
        action (simultaneous route override conflict).
        """
        active_states = {CommandState.QUEUED, CommandState.PROCESSING,
                         CommandState.AWAITING_SUPERVISOR_CONFIRMATION}
        for cmd in self._commands.values():
            if (
                cmd.robot_id == robot_id
                and cmd.route_action != route_action
                and cmd.state in active_states
            ):
                return cmd
        return None

    def _active_queue_depth(self) -> int:
        active_states = {CommandState.QUEUED, CommandState.PROCESSING,
                         CommandState.AWAITING_SUPERVISOR_CONFIRMATION}
        return sum(1 for c in self._commands.values() if c.state in active_states)

    def _set_state(
        self, cmd: RouteCommand, new_state: CommandState, actor: str, detail: str
    ) -> None:
        old_state = cmd.state
        cmd.state = new_state
        cmd.updated_at = _utcnow()
        self._audit_event(
            cmd.command_id,
            "state_changed",
            f"{old_state.value} → {new_state.value}: {detail}",
            actor,
        )

    def _audit_event(self, command_id: str, event: str, detail: str, actor: str) -> None:
        self._audit.append(AuditEntry(
            command_id=command_id,
            event=event,
            detail=detail,
            actor=actor,
        ))
