# Demo Walkthrough

## 1. Offline Fast-Forward Simulation (`scripts/simulate.py`)
Run the multi-day simulation without a Telegram token or LLM API key:
```bash
python -m scripts.simulate
```
This fast-forwards `FakeClock` across 3 days, demonstrating:
- Day 1 09:00: Batched DM check-in
- Day 2 10:00: Ignored nudge escalation to Level 2 (shorter DM)
- Day 3 11:00: Ignored nudge escalation to Level 3 (group mention)
- Day 3 17:30: Daily HTML group digest

## 2. Live Telegram Scenario
1. **Natural-language capture**: In the group, send `@YourBot Sam to finish the API by Friday`. The bot creates `#1` and posts `#1 finish the API · Sam · due Fri`.
2. **Duplicate check**: Send `@YourBot Sam to finish the API`. The bot asks `This looks like #1. Same task or new?` with inline buttons.
3. **DM Check-in**: Member runs `/start` in DM with the bot. At `CHECKIN_TIME`, the bot sends a single consolidated DM with `On track / Blocked / Done` buttons.
4. **Blocker**: Send `/blocked 1 waiting on DB credentials`. The bot marks `#1` blocked and asks who can unblock it and when.
5. **Completion & Verification**: Send `/done 1`. Normal/high priority tasks move to `in_review` and request 1-line proof; high-priority tasks send `Approve / Reject` buttons to the creator.
6. **Digest & `/status`**: Run `/status` or wait for `DIGEST_TIME` (skipped automatically if nothing changed).
7. **Undo**: Run `/undo` to revert the last task creation, assignment, or status change.
8. **Restart Safety**: Restart the container/process; SQLite WAL persists all tasks, clarifications, `AuditLog`, and `NudgeLog` idempotency keys, and `schedule_jobs` rebuilds periodic jobs on startup.
