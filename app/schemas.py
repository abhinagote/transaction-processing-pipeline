from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.models import JobStatus


class SummaryBrief(BaseModel):
    total_spend: dict
    top_merchants: list
    anomaly_count: int
    risk_level: str

    model_config = ConfigDict(from_attributes=True)


class JobCreated(BaseModel):
    job_id: UUID
    status: JobStatus


class JobStatusResponse(BaseModel):
    job_id: UUID
    status: JobStatus
    filename: str
    row_count_raw: int
    row_count_clean: int
    error_message: str | None = None
    summary: SummaryBrief | None = None


class JobListItem(BaseModel):
    id: UUID
    status: JobStatus
    filename: str
    row_count_raw: int
    row_count_clean: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TransactionOut(BaseModel):
    txn_id: str | None
    date: date | None
    merchant: str
    amount: Decimal
    currency: str
    status: str
    category: str
    account_id: str
    notes: str | None
    is_anomaly: bool
    anomaly_reason: str | None
    llm_category: str | None
    llm_failed: bool

    model_config = ConfigDict(from_attributes=True)


class JobResults(BaseModel):
    job_id: UUID
    status: JobStatus
    cleaned_transactions: list[TransactionOut]
    flagged_anomalies: list[TransactionOut]
    per_category_spend: dict
    llm_summary: dict | None
