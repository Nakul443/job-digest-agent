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
