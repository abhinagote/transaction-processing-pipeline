import json
import time
from abc import ABC, abstractmethod
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Any

from app.config import Settings, get_settings

CATEGORIES = [
    "Food",
    "Shopping",
    "Travel",
    "Transport",
    "Utilities",
    "Cash Withdrawal",
    "Entertainment",
    "Other",
]


class LLMError(RuntimeError):
    pass


class BaseLLMClient(ABC):
    @abstractmethod
    def classify(self, rows: list[dict[str, Any]]) -> dict[str, str]:
        pass

    @abstractmethod
    def summarize(self, payload: dict[str, Any]) -> dict[str, Any]:
        pass


def _extract_json(text: str) -> dict[str, Any]:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise LLMError("LLM response did not contain JSON")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"Invalid JSON from LLM: {exc}") from exc


def _category_from_merchant(merchant: str, notes: str | None = None) -> str:
    text = f"{merchant} {notes or ''}".lower()
    rules = {
        "Food": ["swiggy", "zomato", "restaurant", "cafe"],
        "Shopping": ["amazon", "flipkart", "myntra"],
        "Travel": ["irctc", "makemytrip", "hotel", "flight"],
        "Transport": ["ola", "uber", "metro", "fuel"],
        "Utilities": ["jio", "recharge", "electricity", "bill"],
        "Cash Withdrawal": ["atm", "cash"],
        "Entertainment": ["netflix", "bookmyshow", "spotify", "movie"],
    }
    for category, keywords in rules.items():
        if any(keyword in text for keyword in keywords):
            return category
    return "Other"


class FallbackLLMClient(BaseLLMClient):
    def classify(self, rows: list[dict[str, Any]]) -> dict[str, str]:
        return {str(row["row_key"]): _category_from_merchant(row.get("merchant", ""), row.get("notes")) for row in rows}

    def summarize(self, payload: dict[str, Any]) -> dict[str, Any]:
        anomaly_count = int(payload.get("anomaly_count", 0))
        total_rows = max(int(payload.get("transaction_count", 0)), 1)
        risk_level = "high" if anomaly_count / total_rows >= 0.15 else "medium" if anomaly_count else "low"
        top = payload.get("top_merchants", [])
        top_names = ", ".join(item["merchant"] for item in top[:3]) or "no merchants"
        return {
            "total_spend": payload.get("total_spend", {}),
            "top_merchants": top,
            "anomaly_count": anomaly_count,
            "narrative": f"Spending is concentrated around {top_names}. "
            f"{anomaly_count} anomalies were detected, so the current risk level is {risk_level}.",
            "risk_level": risk_level,
        }


class GeminiClient(BaseLLMClient):
    def __init__(self, settings: Settings):
        if not settings.gemini_api_key:
            raise LLMError("GEMINI_API_KEY is required for Gemini")
        self.settings = settings
        self.url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-1.5-flash:generateContent"
        )

    def _generate(self, prompt: str) -> dict[str, Any]:
        import httpx

        with httpx.Client(timeout=self.settings.request_timeout_seconds) as client:
            response = client.post(
                self.url,
                params={"key": self.settings.gemini_api_key},
                json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"response_mime_type": "application/json"}},
            )
            response.raise_for_status()
            text = response.json()["candidates"][0]["content"]["parts"][0]["text"]
            return _extract_json(text)

    def classify(self, rows: list[dict[str, Any]]) -> dict[str, str]:
        prompt = (
            "Classify each transaction into exactly one category from this list: "
            f"{CATEGORIES}. Return JSON as {{\"classifications\": {{\"row_key\": \"Category\"}}}}. "
            f"Transactions: {json.dumps(rows, default=str)}"
        )
        return self._generate(prompt).get("classifications", {})

    def summarize(self, payload: dict[str, Any]) -> dict[str, Any]:
        prompt = (
            "Return only JSON with keys total_spend, top_merchants, anomaly_count, narrative, risk_level. "
            "risk_level must be low, medium, or high. Payload: "
            f"{json.dumps(payload, default=str)}"
        )
        return self._generate(prompt)


class OpenAIClient(BaseLLMClient):
    def __init__(self, settings: Settings):
        if not settings.openai_api_key:
            raise LLMError("OPENAI_API_KEY is required for OpenAI")
        self.settings = settings

    def _generate(self, prompt: str) -> dict[str, Any]:
        import httpx

        with httpx.Client(timeout=self.settings.request_timeout_seconds) as client:
            response = client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                json={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                },
            )
            response.raise_for_status()
            return _extract_json(response.json()["choices"][0]["message"]["content"])

    def classify(self, rows: list[dict[str, Any]]) -> dict[str, str]:
        prompt = (
            "Classify each transaction into exactly one category from this list: "
            f"{CATEGORIES}. Return JSON as {{\"classifications\": {{\"row_key\": \"Category\"}}}}. "
            f"Transactions: {json.dumps(rows, default=str)}"
        )
        return self._generate(prompt).get("classifications", {})

    def summarize(self, payload: dict[str, Any]) -> dict[str, Any]:
        prompt = (
            "Return only JSON with keys total_spend, top_merchants, anomaly_count, narrative, risk_level. "
            "risk_level must be low, medium, or high. Payload: "
            f"{json.dumps(payload, default=str)}"
        )
        return self._generate(prompt)


class OllamaClient(BaseLLMClient):
    def __init__(self, settings: Settings):
        self.settings = settings

    def _generate(self, prompt: str) -> dict[str, Any]:
        import httpx

        with httpx.Client(timeout=self.settings.request_timeout_seconds) as client:
            response = client.post(
                f"{self.settings.ollama_base_url.rstrip('/')}/api/generate",
                json={"model": self.settings.ollama_model, "prompt": prompt, "stream": False, "format": "json"},
            )
            response.raise_for_status()
            return _extract_json(response.json()["response"])

    def classify(self, rows: list[dict[str, Any]]) -> dict[str, str]:
        prompt = (
            "Classify each transaction into exactly one category from this list: "
            f"{CATEGORIES}. Return JSON as {{\"classifications\": {{\"row_key\": \"Category\"}}}}. "
            f"Transactions: {json.dumps(rows, default=str)}"
        )
        return self._generate(prompt).get("classifications", {})

    def summarize(self, payload: dict[str, Any]) -> dict[str, Any]:
        prompt = (
            "Return only JSON with keys total_spend, top_merchants, anomaly_count, narrative, risk_level. "
            "risk_level must be low, medium, or high. Payload: "
            f"{json.dumps(payload, default=str)}"
        )
        return self._generate(prompt)


def get_llm_client() -> BaseLLMClient:
    settings = get_settings()
    if settings.llm_provider == "gemini":
        return GeminiClient(settings)
    if settings.llm_provider == "openai":
        return OpenAIClient(settings)
    if settings.llm_provider == "ollama":
        return OllamaClient(settings)
    return FallbackLLMClient()


def with_retries(callable_obj, *args):
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            return callable_obj(*args)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            time.sleep(2**attempt)
    raise LLMError(str(last_error))


def aggregate_summary_payload(transactions: list[dict[str, Any]], anomaly_count: int) -> dict[str, Any]:
    totals: defaultdict[str, Decimal] = defaultdict(Decimal)
    merchant_totals: Counter[str] = Counter()
    category_totals: defaultdict[str, Decimal] = defaultdict(Decimal)

    for txn in transactions:
        amount = Decimal(str(txn["amount"]))
        totals[txn["currency"]] += amount
        merchant_totals[txn["merchant"]] += float(amount)
        category_totals[txn["category"]] += amount

    return {
        "transaction_count": len(transactions),
        "total_spend": {currency: float(total) for currency, total in totals.items()},
        "top_merchants": [
            {"merchant": merchant, "amount": round(amount, 2)} for merchant, amount in merchant_totals.most_common(3)
        ],
        "per_category_spend": {category: float(total) for category, total in category_totals.items()},
        "anomaly_count": anomaly_count,
    }
