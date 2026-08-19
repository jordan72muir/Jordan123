"""
Tests for the Acme command queue service.

Covers the five PRD-required behaviours:
  1. Command acknowledgement states (queued → processing → succeeded/failed)
  2. Queue depth
  3. Duplicate-submission prevention (30-second window)
  4. Conflict detection (simultaneous route overrides for same robot)
  5. Supervisor priority routing (requires confirmation)
  6. Audit trail
"""

import sys
import os
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from models import CommandState, Priority
from service import CommandQueueService, DUPLICATE_WINDOW_SECONDS


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_svc():
    return CommandQueueService()


# ---------------------------------------------------------------------------
# 1. Command state transitions
# ---------------------------------------------------------------------------

class TestCommandStates:
    def test_submit_creates_queued_command(self):
        svc = make_svc()
        result = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        assert result["status"] == "accepted"
        assert result["command"]["state"] == CommandState.QUEUED.value

    def test_advance_queued_to_processing(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        cid = r["command"]["command_id"]
        result = svc.advance_command(cid)
        assert result["command"]["state"] == CommandState.PROCESSING.value

    def test_advance_processing_to_succeeded(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        cid = r["command"]["command_id"]
        svc.advance_command(cid)                 # → processing
        result = svc.advance_command(cid)        # → succeeded
        assert result["command"]["state"] == CommandState.SUCCEEDED.value

    def test_fail_command(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        cid = r["command"]["command_id"]
        result = svc.fail_command(cid, "Robot unreachable")
        assert result["command"]["state"] == CommandState.FAILED.value

    def test_cannot_advance_succeeded_command(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        cid = r["command"]["command_id"]
        svc.advance_command(cid)
        svc.advance_command(cid)
        result = svc.advance_command(cid)        # already succeeded
        assert result["status"] == "error"


# ---------------------------------------------------------------------------
# 2. Queue depth
# ---------------------------------------------------------------------------

class TestQueueDepth:
    def test_depth_increments_on_submit(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        svc.submit_command("R2", "reroute_to_zone_B", "op2")
        q = svc.get_queue()
        assert q["queue_depth"] == 2

    def test_depth_does_not_count_terminal_states(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        cid = r["command"]["command_id"]
        svc.advance_command(cid)
        svc.advance_command(cid)   # → succeeded
        q = svc.get_queue()
        assert q["queue_depth"] == 0


# ---------------------------------------------------------------------------
# 3. Duplicate-submission prevention
# ---------------------------------------------------------------------------

class TestDuplicatePrevention:
    def test_same_robot_same_action_blocked(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        result = svc.submit_command("R1", "reroute_to_zone_A", "op2")
        assert result["status"] == "duplicate_warning"
        assert result["command"]["state"] == CommandState.BLOCKED_DUPLICATE.value
        assert result["command"]["duplicate_of"] is not None

    def test_same_robot_different_action_not_duplicate(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        result = svc.submit_command("R1", "reroute_to_zone_B", "op2")
        # Different action → conflict, not duplicate
        assert result["status"] != "duplicate_warning"

    def test_different_robot_same_action_not_duplicate(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        result = svc.submit_command("R2", "reroute_to_zone_A", "op1")
        assert result["status"] == "accepted"

    def test_duplicate_after_completion_is_allowed(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        cid = r["command"]["command_id"]
        svc.advance_command(cid)   # → processing
        svc.advance_command(cid)   # → succeeded
        result = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        assert result["status"] == "accepted"


# ---------------------------------------------------------------------------
# 4. Conflict detection
# ---------------------------------------------------------------------------

class TestConflictDetection:
    def test_conflicting_route_override_blocked(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        result = svc.submit_command("R1", "reroute_to_zone_B", "op2")
        assert result["status"] == "conflict_detected"
        assert result["command"]["state"] == CommandState.BLOCKED_CONFLICT.value
        assert result["command"]["conflict_with"] is not None

    def test_conflict_message_names_original_operator(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op-alice")
        result = svc.submit_command("R1", "reroute_to_zone_B", "op-bob")
        assert "op-alice" in result["message"]

    def test_no_conflict_after_first_command_succeeds(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        cid = r["command"]["command_id"]
        svc.advance_command(cid)
        svc.advance_command(cid)   # → succeeded
        result = svc.submit_command("R1", "reroute_to_zone_B", "op2")
        assert result["status"] == "accepted"


# ---------------------------------------------------------------------------
# 5. Supervisor priority routing
# ---------------------------------------------------------------------------

class TestSupervisorPriority:
    def test_supervisor_command_on_conflict_awaits_confirmation(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        result = svc.submit_command("R1", "reroute_to_zone_B", "op-sup", priority=Priority.SUPERVISOR)
        assert result["status"] == "awaiting_supervisor_confirmation"
        assert result["command"]["state"] == CommandState.AWAITING_SUPERVISOR_CONFIRMATION.value
        assert result["command"]["priority"] == Priority.SUPERVISOR.value

    def test_confirm_supervisor_override_cancels_conflict(self):
        svc = make_svc()
        r1 = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        r2 = svc.submit_command("R1", "reroute_to_zone_B", "op-sup", priority=Priority.SUPERVISOR)
        sup_id = r2["command"]["command_id"]
        orig_id = r1["command"]["command_id"]

        confirm = svc.confirm_supervisor_override(sup_id, "supervisor-1")
        assert confirm["status"] == "confirmed"
        assert confirm["command"]["state"] == CommandState.QUEUED.value

        # Original command must be failed/cancelled
        q = svc.get_queue()
        orig = next(c for c in q["commands"] if c["command_id"] == orig_id)
        assert orig["state"] == CommandState.FAILED.value

    def test_supervisor_command_no_conflict_queued_directly(self):
        svc = make_svc()
        result = svc.submit_command("R1", "reroute_to_zone_A", "op-sup", priority=Priority.SUPERVISOR)
        assert result["status"] == "accepted"
        assert result["command"]["state"] == CommandState.QUEUED.value

    def test_normal_priority_cannot_use_confirm_endpoint(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        result = svc.confirm_supervisor_override(r["command"]["command_id"], "supervisor-1")
        assert result["status"] == "error"


# ---------------------------------------------------------------------------
# 6. Audit trail
# ---------------------------------------------------------------------------

class TestAuditTrail:
    def test_submit_creates_audit_entry(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        log = svc.get_audit_log()
        assert any(e["event"] == "submitted" for e in log)

    def test_advance_creates_state_change_audit(self):
        svc = make_svc()
        r = svc.submit_command("R1", "reroute_to_zone_A", "op1")
        svc.advance_command(r["command"]["command_id"])
        log = svc.get_audit_log()
        assert any(e["event"] == "state_changed" for e in log)

    def test_duplicate_creates_audit_entry(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        svc.submit_command("R1", "reroute_to_zone_A", "op2")
        log = svc.get_audit_log()
        assert any(e["event"] == "duplicate_blocked" for e in log)

    def test_conflict_creates_audit_entry(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        svc.submit_command("R1", "reroute_to_zone_B", "op2")
        log = svc.get_audit_log()
        assert any(e["event"] == "conflict_detected" for e in log)

    def test_supervisor_confirmation_creates_audit_entry(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        r2 = svc.submit_command("R1", "reroute_to_zone_B", "op-sup", priority=Priority.SUPERVISOR)
        svc.confirm_supervisor_override(r2["command"]["command_id"], "supervisor-1")
        log = svc.get_audit_log()
        assert any(e["event"] == "supervisor_confirmation_required" for e in log)
        assert any("confirmed" in e["detail"] for e in log)

    def test_audit_entries_have_required_fields(self):
        svc = make_svc()
        svc.submit_command("R1", "reroute_to_zone_A", "op1")
        for entry in svc.get_audit_log():
            assert "command_id" in entry
            assert "event" in entry
            assert "detail" in entry
            assert "actor" in entry
            assert "timestamp" in entry
