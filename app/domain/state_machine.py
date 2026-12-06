from __future__ import annotations

from app.domain.enums import TaskPriority, TaskStatus

ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.TODO: frozenset({TaskStatus.IN_PROGRESS, TaskStatus.CANCELLED}),
    TaskStatus.IN_PROGRESS: frozenset(
        {TaskStatus.BLOCKED, TaskStatus.IN_REVIEW, TaskStatus.CANCELLED}
    ),
    TaskStatus.BLOCKED: frozenset({TaskStatus.IN_PROGRESS, TaskStatus.CANCELLED}),
    TaskStatus.IN_REVIEW: frozenset({TaskStatus.DONE, TaskStatus.IN_PROGRESS}),
    TaskStatus.DONE: frozenset({TaskStatus.IN_PROGRESS}),
    TaskStatus.CANCELLED: frozenset(),
}


class InvalidTransitionError(ValueError):
    """Raised when a task status transition is not allowed."""

    def __init__(self, current: TaskStatus, target: TaskStatus) -> None:
        self.current = current
        self.target = target
        allowed = ", ".join(sorted(s.value for s in ALLOWED_TRANSITIONS[current])) or "none"
        super().__init__(
            f"Cannot move task from '{current.value}' to '{target.value}'. "
            f"Allowed next statuses: {allowed}."
        )


def can_transition(current: TaskStatus, target: TaskStatus) -> bool:
    """Return True if transitioning from current to target is allowed."""
    return target in ALLOWED_TRANSITIONS[current]


def validate_transition(current: TaskStatus, target: TaskStatus) -> TaskStatus:
    """Validate a transition and return target, or raise InvalidTransitionError."""
    if not can_transition(current, target):
        raise InvalidTransitionError(current, target)
    return target


def resolve_done_claim_target(
    *,
    priority: TaskPriority,
    claimant_id: int,
    assignee_id: int | None,
    member_flagged: bool,
) -> TaskStatus:
    """Determine whether a done claim goes straight to DONE or to IN_REVIEW.

    Section 6.1: A 'done' claim moves the task to in_review. It goes straight
    to done ONLY if priority is low AND the claimant is the owner AND the
    member's trust_score is not flagged.
    """
    if (
        priority == TaskPriority.LOW
        and assignee_id is not None
        and claimant_id == assignee_id
        and not member_flagged
    ):
        return TaskStatus.DONE
    return TaskStatus.IN_REVIEW
