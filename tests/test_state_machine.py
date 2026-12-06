from __future__ import annotations

import pytest

from app.domain.enums import TaskPriority, TaskStatus
from app.domain.state_machine import (
    ALLOWED_TRANSITIONS,
    InvalidTransitionError,
    can_transition,
    resolve_done_claim_target,
    validate_transition,
)
from app.storage.db import Database


def test_every_allowed_transition_succeeds() -> None:
    for current, targets in ALLOWED_TRANSITIONS.items():
        for target in targets:
            assert can_transition(current, target) is True
            assert validate_transition(current, target) == target


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (TaskStatus.TODO, TaskStatus.DONE),
        (TaskStatus.TODO, TaskStatus.BLOCKED),
        (TaskStatus.TODO, TaskStatus.IN_REVIEW),
        (TaskStatus.IN_PROGRESS, TaskStatus.DONE),
        (TaskStatus.IN_PROGRESS, TaskStatus.TODO),
        (TaskStatus.BLOCKED, TaskStatus.DONE),
        (TaskStatus.BLOCKED, TaskStatus.IN_REVIEW),
        (TaskStatus.IN_REVIEW, TaskStatus.BLOCKED),
        (TaskStatus.IN_REVIEW, TaskStatus.CANCELLED),
        (TaskStatus.DONE, TaskStatus.CANCELLED),
        (TaskStatus.DONE, TaskStatus.BLOCKED),
        (TaskStatus.CANCELLED, TaskStatus.TODO),
        (TaskStatus.CANCELLED, TaskStatus.IN_PROGRESS),
    ],
)
def test_disallowed_transitions_raise(current: TaskStatus, target: TaskStatus) -> None:
    assert can_transition(current, target) is False
    with pytest.raises(InvalidTransitionError):
        validate_transition(current, target)


def test_done_claim_target_low_priority_owner_unflagged_goes_straight_to_done() -> None:
    target = resolve_done_claim_target(
        priority=TaskPriority.LOW,
        claimant_id=101,
        assignee_id=101,
        member_flagged=False,
    )
    assert target == TaskStatus.DONE


@pytest.mark.parametrize(
    ("priority", "claimant_id", "assignee_id", "member_flagged"),
    [
        (TaskPriority.NORMAL, 101, 101, False),
        (TaskPriority.HIGH, 101, 101, False),
        (TaskPriority.LOW, 102, 101, False),
        (TaskPriority.LOW, 101, None, False),
        (TaskPriority.LOW, 101, 101, True),
    ],
)
def test_done_claim_target_requires_review_otherwise(
    priority: TaskPriority,
    claimant_id: int,
    assignee_id: int | None,
    member_flagged: bool,
) -> None:
    target = resolve_done_claim_target(
        priority=priority,
        claimant_id=claimant_id,
        assignee_id=assignee_id,
        member_flagged=member_flagged,
    )
    assert target == TaskStatus.IN_REVIEW


def test_in_memory_db_initializes() -> None:
    db = Database("sqlite:///:memory:")
    db.init()
    with db.session() as session:
        assert session is not None
