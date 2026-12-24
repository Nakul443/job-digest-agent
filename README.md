# job-digest-agent

A daily job digest agent that reads job-alert emails from Gmail, extracts and deduplicates jobs, scores them against user preferences, and sends an organized digest.

## Setup

1. **Create and activate a virtual environment:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   pip install -e .
   ```

   Install the Chromium browser for Playwright (used by the Phase 5B Job Detail Fetcher and Phase 6 Prefill Agent):
   ```bash
   playwright install chromium
   ```

3. **Configure environment:**
   Copy `.env.example` to `.env` and fill in your PostgreSQL database credentials and OAuth/encryption settings:
   ```bash
   cp .env.example .env
   ```
   Generate a Fernet encryption key:
   ```bash
   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
   Add the output to `TOKEN_ENCRYPTION_KEY` in `.env`.

4. **Run database migrations:**
   ```bash
   alembic upgrade head
   ```

5. **Create your user:**
   ```bash
   jobagent create-user --email you@example.com
   jobagent list-users
   ```
   *(Every user-scoped command accepts either `--user-id <USER_UUID>` or `--user-email <USER_EMAIL>`.)*

6. **Run tests:**
   ```bash
   pytest
   ```

## Gmail OAuth & Ingestion (Sub-phase 2A)

1. **Connect Gmail via OAuth:**
   ```bash
   python3 -m jobagent.cli auth --user-id <USER_UUID>
   ```

2. **Run Gmail Ingestor:**
   ```bash
   python3 -m jobagent.cli ingest --user-id <USER_UUID>
   ```

## Email Parsing (Sub-phase 2B)

Run the parser to extract jobs from unparsed emails:
```bash
python3 -m jobagent.cli parse --user-id <USER_UUID>
```

## Normalizing & Deduplicating (Sub-phase 2C)

Run normalizer and deduper on parsed jobs:
```bash
python3 -m jobagent.cli normalize --user-id <USER_UUID>
```

## User Profile Management (Sub-phase 3A)

Load or update user profile from a JSON file:
```bash
python3 -m jobagent.cli profile --user-id <USER_UUID> --file profile.json
```

## Job Detail Fetcher (Sub-phase 5B)

Fetch full job descriptions and final application links for normalized jobs (plain HTTP first, with headless Chromium Playwright fallback for company/ATS pages only):
```bash
python3 -m jobagent.cli fetch --user-id <USER_UUID>
```

## Rule-based & LLM Scoring (Sub-phase 3B / 4C)

Score detailed jobs against the current profile:
```bash
python3 -m jobagent.cli score --user-id <USER_UUID>
```
To rescore unsent jobs from the last N days:
```bash
python3 -m jobagent.cli score --user-id <USER_UUID> --rescore-days 14
```

## Excel Digest Builder (Sub-phase 3C)

Build daily Excel digest workbook:
```bash
python3 -m jobagent.cli digest --user-id <USER_UUID>
```

## Email Delivery (Sub-phase 3D)

Send daily digest email with Excel attachment:
```bash
python3 -m jobagent.cli send --user-id <USER_UUID>
```

## Manual Run Order

Stages can still be run by hand in this order:

1. **Ingest**: `python3 -m jobagent.cli ingest --user-id <USER_UUID>`
2. **Parse**: `python3 -m jobagent.cli parse --user-id <USER_UUID>`
3. **Normalize**: `python3 -m jobagent.cli normalize --user-id <USER_UUID>`
4. **Fetch**: `python3 -m jobagent.cli fetch --user-id <USER_UUID>`
5. **Score**: `python3 -m jobagent.cli score --user-id <USER_UUID>`
6. **Build Excel**: `python3 -m jobagent.cli digest --user-id <USER_UUID>`
7. **Send Email**: `python3 -m jobagent.cli send --user-id <USER_UUID>`

The standard and recommended way to run the entire pipeline is via the single `dispatch` command fired by the scheduler.

---

## Phase 5A: Automation & Scheduler

### 1. Activating and Managing Users
Only `active` users are processed by the daily dispatcher. Before activation, `activate-user` runs the readiness check to verify that a confirmed profile, target title terms, Gmail OAuth connection, healthy LLM, and recipient email are all in place:
```bash
# Activate user (verifies readiness check first)
python3 -m jobagent.cli activate-user user@example.com

# Deactivate user (pauses daily processing)
python3 -m jobagent.cli deactivate-user user@example.com
```

### 2. Setting Daily Run Time
You can specify a daily run time in 24-hour machine local time (`HH:MM`). If unset, the user is due at any time of day:
```bash
# Set daily run time (e.g. 08:00 AM)
python3 -m jobagent.cli set-run-time --email user@example.com --time 08:00

# Clear run time (due at any time)
python3 -m jobagent.cli set-run-time --email user@example.com --clear
```

### 3. Running Dispatch
The dispatcher evaluates due users, acquires a per-user PostgreSQL advisory lock, and runs the pipeline steps in order (`ingest -> parse -> normalize -> fetch -> score -> build_excel -> send -> cleanup`):
```bash
# Dispatch all active due users
python3 -m jobagent.cli dispatch

# Dispatch a specific user
python3 -m jobagent.cli dispatch --user-email user@example.com
```

### 4. Viewing Run History
Inspect recent runs, stage outcomes, email/job counts, attempts, and authentication status:
```bash
python3 -m jobagent.cli history --email user@example.com --days 7
```

### 5. Trigger Setup in WSL (Windows Subsystem for Linux)

Because the dispatcher is idempotent and safe to fire repeatedly (it skips users who are not yet due or whose run for today is already `completed` or `partial`), we recommend triggering **at login/startup and hourly**.

#### Option A: WSL Crontab (Inside WSL)
Edit your WSL user crontab:
```bash
crontab -e
```
Add the following line to fire hourly and on reboot:
```cron
@reboot cd /home/me/projects/job-agent && /home/me/projects/job-agent/.venv/bin/python3 -m jobagent.cli dispatch >> /home/me/projects/job-agent/logs/cron.log 2>&1
0 * * * * cd /home/me/projects/job-agent && /home/me/projects/job-agent/.venv/bin/python3 -m jobagent.cli dispatch >> /home/me/projects/job-agent/logs/cron.log 2>&1
```

#### Option B: Windows Task Scheduler (Invoking WSL)
You can trigger the job directly from Windows Task Scheduler so it runs even if a WSL terminal is not actively open:
1. Open **Task Scheduler** on Windows (`taskschd.msc`).
2. Click **Create Task...**
3. On the **General** tab:
   - Name: `JobDigestAgentDispatch`
   - Check `Run only when user is logged on` (or `Run whether user is logged on or not`).
4. On the **Triggers** tab:
   - Trigger 1: **At log on**
   - Trigger 2: **Daily** at your desired time (e.g., 08:00 AM), repeating every 1 hour for a duration of 1 day.
5. On the **Actions** tab:
   - Action: `Start a program`
   - Program/script: `wsl.exe`
   - Add arguments: `-e bash -lc "cd /home/me/projects/job-agent && /home/me/projects/job-agent/.venv/bin/python3 -m jobagent.cli dispatch"`
6. Click **OK** to save the task.

## Phase 4: Intelligence & LLM Setup

### 1. LLM Provider Setup & Health Check

The system supports swappable backends: **Ollama** (local) and **Google Gemini** (hosted).

- **Ollama Setup:**
  Ensure Ollama is running (`ollama serve`) and pull your desired model (e.g. `qwen2.5:7b`):
  ```bash
  ollama pull qwen2.5:7b
  ```

- **Gemini Key Storage:**
  Store your Google AI Studio API key securely (stored encrypted in `connections` table, never printed):
  ```bash
  python3 -m jobagent.cli set-llm-key --user-id <USER_UUID> --provider gemini
  ```

- **Configure Provider Settings:**
  Set primary and optional fallback providers:
  ```bash
  python3 -m jobagent.cli set-llm-settings --user-id <USER_UUID> --provider ollama --model qwen2.5:7b --fallback-provider gemini --fallback-model gemini-2.0-flash
  ```

- **Run LLM Health Check:**
  Verify that the provider and model are reachable:
  ```bash
  python3 -m jobagent.cli llm-check --user-id <USER_UUID>
  python3 -m jobagent.cli llm-check --user-id <USER_UUID> --fallback
  ```

### 2. Resume Parsing & Onboarding (Sub-phase 4D)

- **Run Onboarding with Resume PDF:**
  Extracts structured skills and work history from a text-based PDF into `profile_draft.json`:
  ```bash
  python3 -m jobagent.cli onboard --user-id <USER_UUID> --resume-file /path/to/resume.pdf
  ```
  *(If using a hosted provider like Gemini, add `--confirm-hosted` or confirm interactively).*

- **Check Readiness:**
  Inspect onboarding checklist (confirmed profile, target titles, Gmail OAuth, LLM health, recipient email):
  ```bash
  python3 -m jobagent.cli onboard --user-id <USER_UUID> --readiness-only
  ```

- **Review and Confirm Profile:**
  Open and edit `profile_draft.json` if needed, then confirm as active profile version:
  ```bash
  python3 -m jobagent.cli confirm-profile --user-id <USER_UUID> --file profile_draft.json
  ```

---

## Phase 6: Applying (Prefill Agent)

The Prefill Agent opens a single-page **Greenhouse** or **Lever** application form in a **visible Chromium browser**, fills in fields from your stored answers bank and resume, and **stops**. **The agent is incapable of submitting — you always review the form and submit manually yourself.** Unsupported platforms automatically open a self-contained HTML cheat sheet instead.

### 1. Set Up Your Answers Bank
```bash
# Interactive starter walkthrough (safe to rerun, press Enter to skip or keep)
python3 -m jobagent.cli answers-init --user-email <USER_EMAIL>

# List stored answers grouped by standard and sensitive
python3 -m jobagent.cli answers-list --user-email <USER_EMAIL>

# Add/update or delete an entry
python3 -m jobagent.cli answers-set --user-email <USER_EMAIL> --key <KEY> --patterns "pat1,pat2" --answer "<VALUE>" --category standard
python3 -m jobagent.cli answers-delete --user-email <USER_EMAIL> --key <KEY>
```

### 2. Pick a Job and Run `prefill`
```bash
# List recent scored jobs (optionally filter by platform)
python3 -m jobagent.cli list-jobs --user-email <USER_EMAIL> --platform greenhouse

# Run Prefill Agent by job ID or apply link (never submits)
python3 -m jobagent.cli prefill --user-email <USER_EMAIL> --job-id <JOB_UUID>
python3 -m jobagent.cli prefill --user-email <USER_EMAIL> --link <APPLY_URL>

# Generate a cheat sheet directly for any job
python3 -m jobagent.cli cheat-sheet --user-email <USER_EMAIL> --job-id <JOB_UUID>
```

### 3. Reading the Prefill Report
After filling, a full-page screenshot and a Markdown report are saved under `output/prefill/<USER_UUID>/`. The report lists:
- `llm_mapped` (double-check) and `ai_draft` (marked with `[AI DRAFT - review and edit before submitting]` inside the field) first
- Blank fields (`blank_sensitive_no_answer`, `blank_no_answer`, `blank_low_confidence`, `blank_ambiguous`, `blank_unsupported`) and any `fill_failed` fields next
- Deterministically filled fields (`bank_exact`, `resume_upload`, `already_filled`)

### 4. Mark Application Status
Because the agent never submits, mark the outcome yourself after applying:
```bash
python3 -m jobagent.cli mark --user-email <USER_EMAIL> --job-id <JOB_UUID> --status applied --note "Submitted manually"
```

