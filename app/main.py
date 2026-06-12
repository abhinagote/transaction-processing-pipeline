from pathlib import Path
from uuid import UUID

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.db import get_db, init_db
from app.models import Job, JobStatus, JobSummary, Transaction
from app.schemas import JobCreated, JobListItem, JobResults, JobStatusResponse, SummaryBrief
from app.tasks import process_job

UPLOAD_DIR = Path("/tmp/transaction_uploads")

app = FastAPI(title="AI Transaction Processing Pipeline", version="1.0.0")


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/jobs/upload", response_model=JobCreated, status_code=status.HTTP_202_ACCEPTED)
async def upload_job(file: UploadFile = File(...), db: Session = Depends(get_db)) -> JobCreated:
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Only CSV uploads are supported")

    content = await file.read()
    if not content.strip():
        raise HTTPException(status_code=400, detail="Uploaded CSV is empty")

    job = Job(filename=file.filename, upload_path="")
    db.add(job)
    db.flush()

    path = UPLOAD_DIR / f"{job.id}.csv"
    path.write_bytes(content)
    job.upload_path = str(path)
    db.commit()
    db.refresh(job)

    process_job.delay(str(job.id))
    return JobCreated(job_id=job.id, status=job.status)


@app.get("/jobs/{job_id}/status", response_model=JobStatusResponse)
def get_job_status(job_id: UUID, db: Session = Depends(get_db)) -> JobStatusResponse:
    job = db.scalar(select(Job).where(Job.id == job_id).options(selectinload(Job.summary)))
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    brief = None
    if job.summary:
        brief = SummaryBrief(
            total_spend=job.summary.total_spend,
            top_merchants=job.summary.top_merchants,
            anomaly_count=job.summary.anomaly_count,
            risk_level=job.summary.risk_level,
        )
    return JobStatusResponse(
        job_id=job.id,
        status=job.status,
        filename=job.filename,
        row_count_raw=job.row_count_raw,
        row_count_clean=job.row_count_clean,
        error_message=job.error_message,
        summary=brief,
    )


@app.get("/jobs/{job_id}/results", response_model=JobResults)
def get_job_results(job_id: UUID, db: Session = Depends(get_db)) -> JobResults:
    job = db.scalar(select(Job).where(Job.id == job_id).options(selectinload(Job.summary)))
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status != JobStatus.completed:
        raise HTTPException(status_code=409, detail=f"Job is {job.status.value}; results are not ready")

    transactions = list(db.scalars(select(Transaction).where(Transaction.job_id == job.id).order_by(Transaction.id)))
    anomalies = [txn for txn in transactions if txn.is_anomaly]
    return JobResults(
        job_id=job.id,
        status=job.status,
        cleaned_transactions=transactions,
        flagged_anomalies=anomalies,
        per_category_spend=job.summary.per_category_spend if job.summary else {},
        llm_summary={
            "total_spend": job.summary.total_spend,
            "top_merchants": job.summary.top_merchants,
            "anomaly_count": job.summary.anomaly_count,
            "narrative": job.summary.narrative,
            "risk_level": job.summary.risk_level,
            "raw_llm_response": job.summary.raw_llm_response,
        }
        if job.summary
        else None,
    )


@app.get("/jobs", response_model=list[JobListItem])
def list_jobs(status_filter: JobStatus | None = Query(default=None, alias="status"), db: Session = Depends(get_db)) -> list[Job]:
    stmt = select(Job).order_by(Job.created_at.desc())
    if status_filter:
        stmt = stmt.where(Job.status == status_filter)
    return list(db.scalars(stmt))
