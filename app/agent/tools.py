from __future__ import annotations

from crewai.tools import tool

from app.clock import Clock
from app.domain.enums import TaskPriority, TaskStatus
from app.services import task_service
from app.storage.db import Database
from app.storage.models import Task
from app.storage.repos import list_member_open_tasks, list_open_tasks


def build_pm_tools(db: Database, clock: Clock, chat_id: int, actor_id: int) -> list[object]:
    """Create validated, idempotent CrewAI tools bound to a DB session factory."""

    @tool("list_tasks")
    def list_tasks_tool() -> str:
        """List open tasks in the current project chat."""
        with db.session() as session:
            tasks = list_open_tasks(session, chat_id=chat_id)
            if not tasks:
                return "No open tasks."
            return "\n".join(
                f"#{t.id} [{t.status}] {t.title} (assignee={t.assignee_id}, priority={t.priority})"
                for t in tasks
            )

    @tool("get_member_load")
    def get_member_load_tool(member_id: int) -> str:
        """Return the number of open tasks assigned to a member."""
        with db.session() as session:
            tasks = list_member_open_tasks(session, member_id)
            return f"Member {member_id} has {len(tasks)} open task(s)."

    @tool("create_task")
    def create_task_tool(title: str, priority: str = "normal") -> str:
        """Create a new task with validated title and priority."""
        clean_title = title.strip()
        if not clean_title:
            return "Error: title cannot be empty."
        prio = TaskPriority(priority) if priority in {"low", "normal", "high"} else TaskPriority.NORMAL
        with db.session() as session:
            task = task_service.create_task(
                session,
                clock=clock,
                chat_id=chat_id,
                title=clean_title,
                created_by=actor_id,
                priority=prio,
                source="agent_tool",
            )
            return f"Created #{task.id}: {task.title}"

    @tool("assign_task")
    def assign_task_tool(task_id: int, assignee_id: int) -> str:
        """Assign an existing task to a member."""
        with db.session() as session:
            task = session.get(Task, task_id)
            if task is None or task.chat_id != chat_id:
                return f"Error: task #{task_id} not found."
            task_service.assign_task(
                session, clock=clock, task=task, assignee_id=assignee_id, actor_id=actor_id
            )
            return f"Assigned #{task.id} to {assignee_id}."

    @tool("update_task_status")
    def update_task_status_tool(task_id: int, status: str) -> str:
        """Move a task to a new valid status."""
        if status not in {s.value for s in TaskStatus}:
            return f"Error: invalid status '{status}'."
        with db.session() as session:
            task = session.get(Task, task_id)
            if task is None or task.chat_id != chat_id:
                return f"Error: task #{task_id} not found."
            task_service.transition_task_status(
                session,
                clock=clock,
                task=task,
                target=TaskStatus(status),
                actor_id=actor_id,
                source="agent_tool",
            )
            return f"Updated #{task.id} to {status}."

    @tool("add_blocker")
    def add_blocker_tool(task_id: int, reason: str) -> str:
        """Mark a task as blocked with a reason."""
        with db.session() as session:
            task = session.get(Task, task_id)
            if task is None or task.chat_id != chat_id:
                return f"Error: task #{task_id} not found."
            task_service.transition_task_status(
                session,
                clock=clock,
                task=task,
                target=TaskStatus.BLOCKED,
                actor_id=actor_id,
                blocker_reason=reason.strip() or "Blocked",
                source="agent_tool",
            )
            return f"Marked #{task.id} as blocked."

    @tool("close_task")
    def close_task_tool(task_id: int) -> str:
        """Submit a done claim for a task."""
        with db.session() as session:
            task = session.get(Task, task_id)
            if task is None or task.chat_id != chat_id:
                return f"Error: task #{task_id} not found."
            updated = task_service.handle_done_claim(
                session, clock=clock, task=task, claimant_id=actor_id, source="agent_tool"
            )
            return f"Task #{updated.id} is now {updated.status}."

    return [
        list_tasks_tool,
        get_member_load_tool,
        create_task_tool,
        assign_task_tool,
        update_task_status_tool,
        add_blocker_tool,
        close_task_tool,
    ]
