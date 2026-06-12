import csv
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import median
from typing import Any

from app.llm import CATEGORIES, aggregate_summary_payload, get_llm_client, with_retries

DOMESTIC_ONLY_USD_MERCHANTS = {"swiggy", "ola", "irctc"}


def _parse_date(value: str) -> date | None:
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%d-%m-%Y", "%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    return None


def _parse_amount(value: str) -> Decimal:
    cleaned = (value or "0").replace("$", "").replace(",", "").strip()
    try:
        return Decimal(cleaned).quantize(Decimal("0.01"))
    except InvalidOperation:
        return Decimal("0.00")


def read_rows(path: str) -> list[dict[str, str]]:
    with Path(path).open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def clean_rows(raw_rows: list[dict[str, str]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    seen: set[tuple] = set()
    cleaned: list[dict[str, Any]] = []
    missing_category_rows: list[dict[str, Any]] = []

    for index, row in enumerate(raw_rows):
        category = (row.get("category") or "").strip()
        had_missing_category = not category
        normalized = {
            "row_key": str(index),
            "txn_id": (row.get("txn_id") or "").strip() or None,
            "date": _parse_date(row.get("date", "")),
            "merchant": (row.get("merchant") or "Unknown").strip(),
            "amount": _parse_amount(row.get("amount", "")),
            "currency": (row.get("currency") or "INR").strip().upper(),
            "status": (row.get("status") or "UNKNOWN").strip().upper(),
            "category": category or "Uncategorised",
            "account_id": (row.get("account_id") or "UNKNOWN").strip(),
            "notes": (row.get("notes") or "").strip() or None,
            "is_anomaly": False,
            "anomaly_reason": None,
            "llm_category": None,
            "llm_raw_response": None,
            "llm_failed": False,
        }
        dedupe_key = (
            normalized["txn_id"],
            normalized["date"],
            normalized["merchant"].lower(),
            normalized["amount"],
            normalized["currency"],
            normalized["status"],
            normalized["category"].lower(),
            normalized["account_id"],
            (normalized["notes"] or "").lower(),
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        cleaned.append(normalized)
        if had_missing_category:
            missing_category_rows.append(normalized)

    return cleaned, missing_category_rows


def classify_missing_categories(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return

    client = get_llm_client()
    batch_size = 20
    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        request_rows = [
            {
                "row_key": row["row_key"],
                "merchant": row["merchant"],
                "amount": str(row["amount"]),
                "currency": row["currency"],
                "notes": row["notes"],
            }
            for row in batch
        ]
        try:
            classifications = with_retries(client.classify, request_rows)
            for row in batch:
                category = classifications.get(str(row["row_key"]), "Other")
                if category not in CATEGORIES:
                    category = "Other"
                row["category"] = category
                row["llm_category"] = category
                row["llm_raw_response"] = {"classification": category}
        except Exception as exc:  # noqa: BLE001
            for row in batch:
                row["llm_failed"] = True
                row["llm_raw_response"] = {"error": str(exc)}


def detect_anomalies(rows: list[dict[str, Any]]) -> None:
    amounts_by_account: defaultdict[str, list[Decimal]] = defaultdict(list)
    for row in rows:
        amounts_by_account[row["account_id"]].append(row["amount"])

    medians = {account_id: median(amounts) for account_id, amounts in amounts_by_account.items() if amounts}

    for row in rows:
        reasons: list[str] = []
        account_median = medians.get(row["account_id"], Decimal("0.00"))
        if account_median > 0 and row["amount"] > account_median * 3:
            reasons.append(f"Amount exceeds 3x account median ({account_median})")

        if row["currency"] == "USD" and row["merchant"].strip().lower() in DOMESTIC_ONLY_USD_MERCHANTS:
            reasons.append("USD used with domestic-only merchant")

        note = (row["notes"] or "").lower()
        if "suspicious" in note:
            reasons.append("Notes mark transaction as suspicious")

        if reasons:
            row["is_anomaly"] = True
            row["anomaly_reason"] = "; ".join(reasons)


def build_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    client = get_llm_client()
    anomaly_count = sum(1 for row in rows if row["is_anomaly"])
    payload = aggregate_summary_payload(rows, anomaly_count)
    try:
        llm_summary = with_retries(client.summarize, payload)
    except Exception as exc:  # noqa: BLE001
        llm_summary = {
            "total_spend": payload["total_spend"],
            "top_merchants": payload["top_merchants"],
            "anomaly_count": anomaly_count,
            "narrative": f"LLM summary failed, but processing completed. Error: {exc}",
            "risk_level": "high" if anomaly_count else "low",
            "llm_failed": True,
        }

    return {
        "total_spend": llm_summary.get("total_spend", payload["total_spend"]),
        "top_merchants": llm_summary.get("top_merchants", payload["top_merchants"]),
        "per_category_spend": payload["per_category_spend"],
        "anomaly_count": int(llm_summary.get("anomaly_count", anomaly_count)),
        "narrative": llm_summary.get("narrative", ""),
        "risk_level": llm_summary.get("risk_level", "medium"),
        "raw_llm_response": llm_summary,
    }
