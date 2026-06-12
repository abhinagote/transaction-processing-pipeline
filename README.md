# AI-Powered Transaction Processing Pipeline

FastAPI + PostgreSQL + Redis + Celery backend for asynchronously processing dirty transaction CSV uploads.

## Stack

- API: FastAPI
- Database: PostgreSQL
- Queue: Celery + Redis
- LLM: provider adapter for Gemini, OpenAI, Ollama, plus a deterministic fallback so `docker compose up` works without paid credentials
- Containerisation: Docker Compose

## Run

```bash
cp .env.example .env
docker compose up --build
```

The API will be available at `http://localhost:8000`.

## LLM Configuration

By default `.env` uses `LLM_PROVIDER=fallback`, which keeps the assignment runnable with no manual setup. To use a real LLM provider, set one of:

```bash
LLM_PROVIDER=gemini
GEMINI_API_KEY=...
```

```bash
LLM_PROVIDER=openai
OPENAI_API_KEY=...
```

```bash
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://host.docker.internal:11434
OLLAMA_MODEL=llama3.1
```

LLM calls are batched for category classification and retried up to three times with exponential backoff. If all retries fail, those rows are marked `llm_failed` and the job continues.

## API Examples

Upload a CSV:

```bash
curl -F "file=@transactions.csv" http://localhost:8000/jobs/upload
```

Check status:

```bash
curl http://localhost:8000/jobs/{job_id}/status
```

Fetch results:

```bash
curl http://localhost:8000/jobs/{job_id}/results
```

List all jobs:

```bash
curl http://localhost:8000/jobs
curl "http://localhost:8000/jobs?status=completed"
```

Health check:

```bash
curl http://localhost:8000/health
```

## Pipeline

1. Upload creates a `pending` job and saves the CSV to a shared upload volume.
2. Celery worker marks the job `processing`.
3. Rows are cleaned: dates become ISO-ready date objects, `$` is stripped from amounts, status and currency are uppercased, missing categories become `Uncategorised`, and exact duplicates are removed.
4. Missing original categories are classified in batches.
5. Anomalies are flagged when amount exceeds 3x the account median, domestic-only merchants appear with USD, or notes explicitly say suspicious.
6. A structured summary is generated with total spend by currency, top merchants, anomaly count, narrative, risk level, and per-category spend.
7. Results are persisted and exposed through polling endpoints.

## Design Notes For Review Video

Request lifecycle: client uploads CSV to FastAPI, FastAPI persists a `Job` row and file, Celery receives the job id through Redis, the worker reads the shared upload file, writes cleaned transactions and summary to PostgreSQL, then the client polls FastAPI for status and results.

At 100x traffic, the first pressure points are API upload I/O, worker concurrency, Postgres connection count, and LLM rate limits. A production iteration would move uploaded files to object storage, add Alembic migrations, use separate read/write DB pools, horizontally scale workers, apply per-provider LLM rate limiting, add idempotency keys, and emit metrics/traces for queue latency and job failures.
