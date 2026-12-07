<div align="center">

# 🤖 Agentic PM Bot for Telegram

**An autonomous Project Manager that lives in your Telegram group, DMs your team, pulls status proactively, escalates ignored nudges, and posts daily digests.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![python-telegram-bot](https://img.shields.io/badge/PTB-v21%2B-26A5E4?logo=telegram&logoColor=white)](https://python-telegram-bot.org/)
[![CrewAI](https://img.shields.io/badge/LLM-CrewAI-FF6F61)](https://www.crewai.com/)
[![SQLite WAL](https://img.shields.io/badge/DB-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/wal.html)
[![Ruff](https://img.shields.io/badge/lint-ruff-D7FF64?logo=ruff&logoColor=black)](https://docs.astral.sh/ruff/)
[![Tests](https://img.shields.io/badge/tests-31%20passed-2EA44F)](#testing--simulation)

</div>

---

## 🎯 Engineering Highlights & Impact

Most "AI PM bots" are fragile LLM wrappers that hallucinate state, spam channels, or break under concurrent updates. **Agentic PM Bot** is built with production-grade separation of concerns:

- **Deterministic Control, Thin LLM Brain:** Pure Python owns the state machine, timing, daily caps, and permissions. CrewAI only parses natural language into validated Pydantic schemas (`FakeBrain` included for 100% offline CI).
- **Zero-Waste Token & Anti-Spam Design:** Unaddressed group chatter costs **0 LLM tokens**. Proactive nudges are batched into one message, respect local quiet hours and daily caps, and stop automatically at Level 4 (`stale_flag=True`).
- **Concurrency & Restart Safety:** SQLite WAL mode with optimistic locking (`version` column), per-chat `asyncio.Lock`, `ProcessedUpdate` deduplication, and `NudgeLog` idempotency keys.
- **Trust & Verification Model:** Tracks reopened `done` claims and non-substantive updates (`"still working"`), dynamically raising the review bar for flagged members.
- **Security by Default:** Untrusted user input cannot mutate roles or bypass `/undo` audit logs; prompt-injection attempts are safely refused.

---

## 🏗️ Architecture

```mermaid
flowchart LR
    TG["Telegram Group & DMs"] -->|"Updates / Callbacks"| H["Telegram Handlers<br/>(Dedupe + Per-Chat Lock)"]
    H -->|"Addressed NL"| B["Brain Protocol<br/>(CrewAIBrain / FakeBrain)"]
    B -->|"Structured Intent"| S["Services Layer<br/>(Task, Trust, Digest, Nudge)"]
    H -->|"Slash Commands & Buttons"| S
    SCH["Scheduler<br/>(Tick / Check-in / Digest)"] -->|"Injected Clock"| S
    S -->|"State Machine Validation"| SM["Pure Domain Logic<br/>(Transition Table)"]
    S -->|"Optimistic Locking"| DB[("SQLite WAL<br/>SQLAlchemy 2.x")]
```

---

## 🔄 Task Lifecycle & State Machine

Every status transition is enforced by a pure transition table in `app/domain/state_machine.py`:

```mermaid
stateDiagram-v2
    [*] --> todo
    todo --> in_progress : Accept / Substantive Update
    todo --> cancelled
    in_progress --> blocked : /blocked or blocker intent
    in_progress --> in_review : Done claim
    in_progress --> cancelled
    blocked --> in_progress : Unblocked
    blocked --> cancelled
    in_review --> done : Approved
    in_review --> in_progress : Rejected
    done --> in_progress : Reopen (Audit-logged)
```

> **Verification rule:** A `done` claim moves to `in_review` by default. It goes straight to `done` **only** if `priority == low` AND `claimant == owner` AND `member.flagged == False`.

---

## 📣 Proactive Nudge & Escalation Ladder

The scheduler evaluates `nudge_policy` using an injectable clock, respecting local **quiet hours**, **daily proactive caps (default 3)**, and **recent-update cooldowns (6h)**.

```mermaid
flowchart TD
    T["Task Triggered<br/>(Check-in / Due Soon / Overdue / Stale)"] --> Q{"Quiet Hours or<br/>Daily Cap Reached?"}
    Q -- Yes --> SKIP["Skip"]
    Q -- No --> L1["Level 1: Batched DM + Buttons"]
    L1 -->|No reply ~4h| L2["Level 2: Shorter DM naming task"]
    L2 -->|No reply ~24h| L3["Level 3: Group Mention"]
    L3 -->|No reply ~24h| L4["Level 4: Flag Creator + Mark Stale<br/>STOP Nudging"]
    L1 & L2 & L3 -->|Any Response| RESET["Reset Ladder & Update Trust"]
```

---

## 🚀 Quickstart

### 1. Local Setup (Offline / `FAKE_LLM=1` Ready)

```bash
git clone https://github.com/mselvavijay/TelegramBOT.git
cd TelegramBOT

python -m venv .venv
# Windows: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate

pip install -e ".[dev]"
cp .env.example .env
```

### 2. Configure Telegram (`@BotFather`)
1. Message `@BotFather` → `/newbot` → paste token into `.env` as `TELEGRAM_BOT_TOKEN`.
2. **Disable Privacy Mode** (`/setprivacy` → Disable) so the bot can hear natural-language tasks in the group (if enabled, it still responds to `@mentions`, replies, and `/commands`).
3. Add the bot to your group, set `ALLOWED_CHAT_IDS`, and set `ADMIN_USER_ID`.

### 3. Run

```bash
# Run locally
make run

# Or with Docker
docker compose up --build
```

---

## 🧪 Testing & Simulation

Run the full offline test suite (31 tests using `FakeBrain` + in-memory SQLite) and linter:

```bash
make test
make lint
```

Fast-forward multi-day check-ins, ignored-nudge escalation, and the **"Mobile App Beta Launch"** (`priya_raj_beta`) scenario in seconds:

```bash
python -m scripts.simulate
```

For a live <10-minute Telegram demo with minute-based timings, copy `.env.demo` to `.env` and follow [docs/DEMO.md](docs/DEMO.md).

---

## 💬 Command Cheat-Sheet

| Command | Description |
|---|---|
| `/start` | Enable private DMs with the bot |
| `/task <title>` | Create a new task |
| `/assign <id> @user` | Assign a task to a team member |
| `/done <id> [proof]` | Claim task done (routes to `in_review` or `done`) |
| `/blocked <id> <reason>` | Mark task blocked (auto-transitions `todo → in_progress → blocked`) |
| `/mytasks` | List your open tasks |
| `/status` | Post the current HTML project digest |
| `/undo` | Revert the bot's last action |
| `/debug` | Admin-only status check |
| `/admin_state` | Admin-only dump of open tasks, ladder levels, ignored counts, and trust scores |

---

## 📁 Project Structure

```text
app/
  main.py              # Wiring, startup, graceful shutdown
  config.py            # Pydantic settings (.env)
  clock.py             # Injectable SystemClock / FakeClock
  agent/               # CrewAIBrain, FakeBrain, prompts, tools, schemas
  domain/              # Enums & pure state machine
  services/            # task_service, nudge_policy, digest_service, trust_service
  scheduler/           # Periodic check-ins, escalation ticks, digests
  storage/             # SQLAlchemy 2.x models (SQLite WAL), repos, optimistic locking
  telegram/            # Handlers, commands, idempotent callbacks
scripts/
  simulate.py          # Multi-day fast-forward simulation
tests/                 # Unit + end-to-end handler tests
docs/DEMO.md           # Scripted demo walkthrough
```

---

## 🧠 Design Note

- **Memory:** All state lives in SQLite WAL (`Task`, `Member`, `Update`, `NudgeLog`, `AuditLog`, `PendingClarification`, `ProcessedUpdate`). The LLM receives only a compact snapshot of open tasks.
- **Recovery:**
  - *Ignored:* 4-level escalation stops at `stale_flag=True` so the bot never nags forever.
  - *Wrong:* Low-confidence parses create a `PendingClarification` instead of mutating state; `/undo` reverts the last `AuditLog` entry.
  - *Lied to:* `trust_service` tracks reopened `done` claims and stale `in_progress` tasks, lowering `trust_score` and forcing all future `done` claims into `in_review`.

---

## 📋 Implemented vs. Stubbed

| Feature | Status | Notes |
|---|---|---|
| Task CRUD, state machine, optimistic locking | Implemented | Pure transition table in `app/domain/state_machine.py` |
| CrewAI Brain + `FakeBrain` fallback | Implemented | `FAKE_LLM=1` uses rule-based `FakeBrain` |
| Proactive nudge policy & 4-level escalation | Implemented | Quiet hours, daily cap, batching, idempotency keys |
| Blockers, completion verification, trust signals | Implemented | Reopen & stale `in_progress` lower `trust_score` |
| Daily HTML digest (hash-deduped) & `/undo` | Implemented | Skips posting if digest hash is unchanged |
| Weekly summary builder | Implemented | `build_weekly_summary_html` in `digest_service.py` |
| Multi-group tenant isolation | Stubbed / Minimal | Single-bot instance with `ALLOWED_CHAT_IDS` |

## ⚖️ Key Design Decisions & Tradeoffs
- **SQLite WAL + `create_all` over Postgres/Alembic:** Zero-friction local and Docker setup for a take-home assignment, at the cost of single-node writes.
- **Deterministic state machine + thin CrewAI brain:** Prevents LLM hallucinations from corrupting task statuses or spamming users, at the cost of requiring explicit schema aliases for new intents.
- **Unaddressed group chatter skipped:** Saves ~1,300 tokens per casual message on free-tier LLMs; relies on `@mention` or reply-to-bot in groups.

## 🔭 What I'd Build Next (With Another Week)
- Wire `build_weekly_summary_html` to a Monday cron job and add `/weekly` command.
- Add Alembic migrations and Postgres support for multi-instance deployment.
- Add interactive task-disambiguation buttons when free-text updates match multiple open tasks.
