from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, select

from app.celery_app import celery_app
from app.db import SessionLocal, init_db
from app.models import Job, JobStatus, JobSummary, Transaction
from app.processing import build_summary, classify_missing_categories, clean_rows, detect_anomalies, read_rows


def _json_safe(value):
    if isinstance(value, Decimal):
        return float(value)
    return value


@celery_app.task(name="app.tasks.process_job")
def process_job(job_id: str) -> None:
    init_db()
    db = SessionLocal()
    try:
        job = db.get(Job, UUID(job_id))
        if job is None:
            return

        job.status = JobStatus.processing
        db.commit()

        raw_rows = read_rows(job.upload_path)
        cleaned_rows, rows_needing_category = clean_rows(raw_rows)
        classify_missing_categories(rows_needing_category)
        detect_anomalies(cleaned_rows)
        summary = build_summary(cleaned_rows)

        db.execute(delete(Transaction).where(Transaction.job_id == job.id))
        db.execute(delete(JobSummary).where(JobSummary.job_id == job.id))

        for row in cleaned_rows:
            db.add(
                Transaction(
                    job_id=job.id,
                    txn_id=row["txn_id"],
                    date=row["date"],
                    merchant=row["merchant"],
                    amount=row["amount"],
                    currency=row["currency"],
                    status=row["status"],
                    category=row["category"],
                    account_id=row["account_id"],
                    notes=row["notes"],
                    is_anomaly=row["is_anomaly"],
                    anomaly_reason=row["anomaly_reason"],
                    llm_category=row["llm_category"],
                    llm_raw_response=row["llm_raw_response"],
                    llm_failed=row["llm_failed"],
                )
            )

        db.add(
            JobSummary(
                job_id=job.id,
                total_spend=summary["total_spend"],
                top_merchants=summary["top_merchants"],
                per_category_spend=summary["per_category_spend"],
                anomaly_count=summary["anomaly_count"],
                narrative=summary["narrative"],
                risk_level=summary["risk_level"],
                raw_llm_response=summary["raw_llm_response"],
            )
        )
        job.row_count_raw = len(raw_rows)
        job.row_count_clean = len(cleaned_rows)
        job.status = JobStatus.completed
        job.completed_at = datetime.now(UTC)
        job.error_message = None
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        job = db.scalar(select(Job).where(Job.id == UUID(job_id)))
        if job:
            job.status = JobStatus.failed
            job.error_message = str(exc)
            job.completed_at = datetime.now(UTC)
            db.commit()
    finally:
        db.close()
