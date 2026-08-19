# Acme Robotics — Command Queue Prototype

> Governed prototype for PRD: *Command queue visibility and safe conflict handling*  
> Traceability: Product Signal → PRD → Prototype Task → this repository

---

## What this demonstrates

| PRD requirement | Implementation |
|---|---|
| Queue depth indicator | `GET /queue` → `queue_depth`, `long_queued_count` |
| Command acknowledgement states | `queued → processing → succeeded / failed` |
| Duplicate-submission prevention | 30-second window per robot + action |
| Conflict detection | Simultaneous route overrides for the same robot blocked |
| Supervisor priority routing | Queued with explicit confirmation required before override |
| Audit trail | Every state change logged with `command_id`, `event`, `detail`, `actor`, `timestamp` |

Operator UI at `http://localhost:8000/ui/`

---

## Quick start

```bash
cd command_queue
pip install -r requirements.txt
python main.py
```

Then open `http://localhost:8000/ui/` in a browser.

Interactive API docs: `http://localhost:8000/docs`

---

## Running tests

```bash
cd command_queue
pytest tests/ -v
```

---

## Key design decisions (per approval notes)

- **UI + service logic** — both layers included in this prototype.
- **Supervisor priority requires confirmation** — a supervisor-priority command that conflicts with an active command enters `awaiting_supervisor_confirmation` state and does **not** automatically override. A second explicit `POST /commands/{id}/confirm` call is required.
- **Duplicate window: 30 seconds** — hardcoded as `DUPLICATE_WINDOW_SECONDS = 30` in `service.py`.
- **Queued warning after 10 seconds** — `GET /queue` returns `long_queued_count` (commands in `queued` state for >10 s) and the threshold in `queued_warning_threshold_seconds`.
- **Audit fields** — `command_id`, `event`, `detail`, `actor`, `timestamp` on every state transition.

---

## File structure

```
command_queue/
  models.py          # RouteCommand, AuditEntry, CommandState, Priority
  service.py         # Core queue logic (thread-safe, in-memory for prototype)
  main.py            # FastAPI REST layer + static UI mount
  requirements.txt
  ui/
    index.html       # Operator UI (vanilla JS, polls /queue and /audit every 3 s)
  tests/
    test_service.py  # 22 pytest tests covering all PRD acceptance criteria
```

---

## Traceability

| Artefact | Link |
|---|---|
| Product Signal | https://app.dev.notion.com/p/4e8500f6a22a456f97aa7921cddad1e0 |
| PRD | https://app.dev.notion.com/p/b3a11fb926854b5395caf952a9b0693a |
| Prototype task | https://app.dev.notion.com/p/090775bfe000405894b566d40c4b9d05 |

Customer evidence: FleetOps Logistics and WareEx Distribution Gong calls + Jira tickets (see Signal and PRD pages).
