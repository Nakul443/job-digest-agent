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
   Copy `.env.example` to `.env` and fill in your PostgreSQL database credentials:
   ```bash
   cp .env.example .env
   ```

4. **Run database migrations:**
   ```bash
   alembic upgrade head
   ```

5. **Run tests:**
   ```bash
   pytest
   ```
