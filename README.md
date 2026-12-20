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

5. **Run tests:**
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

## Rule-based Scoring (Sub-phase 3B)

Score normalized jobs against the current profile:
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

Until the Scheduler is introduced, run pipeline stages in this order:

1. **Ingest**: `python3 -m jobagent.cli ingest --user-id <USER_UUID>`
2. **Parse**: `python3 -m jobagent.cli parse --user-id <USER_UUID>`
3. **Normalize**: `python3 -m jobagent.cli normalize --user-id <USER_UUID>`
4. **Score**: `python3 -m jobagent.cli score --user-id <USER_UUID>`
5. **Build Excel**: `python3 -m jobagent.cli digest --user-id <USER_UUID>`
6. **Send Email**: `python3 -m jobagent.cli send --user-id <USER_UUID>`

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

