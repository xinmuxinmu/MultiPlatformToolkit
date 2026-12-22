"""Local, content-free gateway usage records and reference pricing.

Token counts use upstream usage whenever available. Text estimates are deliberately
labelled and are never a billing measurement. Cache and reasoning counts are subsets
of input and output respectively.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import re
import sqlite3
import threading
import time
import uuid

from .base import GatewayError


SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")
TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens", "cache_read_tokens",
                "cache_creation_tokens", "reasoning_tokens")
PRICE_FIELDS = ("input", "output", "cache_read", "cache_creation")
# Reject implausible upstream counters before SQLite integer aggregation. This
# still permits a trillion tokens in one request and millions of maximal records.
MAX_COUNT = 10**12
MODEL_PATTERN = re.compile(r"[a-zA-Z0-9_-]{1,64}/[^\x00-\x1f\x7f]{1,256}\Z")
_CURRENT_PRICE = object()
_USAGE_FIELDS = frozenset({"prompt_tokens", "input_tokens", "completion_tokens", "output_tokens", "total_tokens",
                          "cache_read_input_tokens", "cache_read_tokens", "cache_creation_input_tokens",
                          "cache_creation_tokens", "reasoning_tokens", "prompt_tokens_details", "input_tokens_details",
                          "completion_tokens_details", "output_tokens_details", "cache_creation"})
_DETAIL_FIELDS = frozenset({"cached_tokens", "cache_read_tokens", "cache_creation_tokens", "reasoning_tokens",
                           "ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens"})


def valid_model(model):
    return (isinstance(model, str) and model == model.strip()
            and MODEL_PATTERN.fullmatch(model) is not None
            and model.split("/", 1)[1].strip() != "")


def _count(value):
    return value if type(value) is int and 0 <= value <= MAX_COUNT else None


def _first_count(*values):
    return next((count for value in values if (count := _count(value)) is not None), None)


def normalize_usage(usage):
    """Return complete, non-overlapping counts, or None for missing/invalid usage."""
    if not isinstance(usage, Mapping):
        return None
    for name in _USAGE_FIELDS:
        value = usage.get(name)
        if value is None:
            continue
        if name.endswith("_details") or name == "cache_creation":
            if not isinstance(value, Mapping):
                return None
            if any(key in value and value[key] is not None and _count(value[key]) is None for key in _DETAIL_FIELDS):
                return None
        elif _count(value) is None:
            return None
    prompt = _first_count(usage.get("prompt_tokens"), usage.get("input_tokens"))
    output = _first_count(usage.get("completion_tokens"), usage.get("output_tokens"))
    if prompt is None or output is None:
        return None
    prompt_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    output_details = usage.get("completion_tokens_details") or usage.get("output_tokens_details") or {}
    prompt_details = prompt_details if isinstance(prompt_details, Mapping) else {}
    output_details = output_details if isinstance(output_details, Mapping) else {}
    cache_read = _first_count(usage.get("cache_read_input_tokens"), usage.get("cache_read_tokens"),
                              prompt_details.get("cached_tokens"), prompt_details.get("cache_read_tokens"), 0)
    creation_details = usage.get("cache_creation")
    creation_details = creation_details if isinstance(creation_details, Mapping) else {}
    creation_parts = [_count(creation_details.get(name)) for name in
                      ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")]
    creation_sum = sum(value or 0 for value in creation_parts) if any(value is not None for value in creation_parts) else None
    cache_creation = _first_count(usage.get("cache_creation_input_tokens"), usage.get("cache_creation_tokens"),
                                  prompt_details.get("cache_creation_tokens"), creation_sum, 0)
    reasoning = _first_count(usage.get("reasoning_tokens"), output_details.get("reasoning_tokens"), 0)
    # Anthropic input_tokens excludes cache reads and writes. OpenAI input includes them.
    if "prompt_tokens" not in usage and any(key in usage for key in
                                             ("cache_read_input_tokens", "cache_creation_input_tokens", "cache_creation")):
        prompt += cache_read + cache_creation
    if (prompt + output > MAX_COUNT or cache_read + cache_creation > prompt
            or reasoning > output):
        return None
    return dict(input_tokens=prompt, output_tokens=output, total_tokens=prompt + output,
                cache_read_tokens=cache_read, cache_creation_tokens=cache_creation, reasoning_tokens=reasoning)


class UsageCapture:
    """Accumulate counts and text byte lengths in memory, without retaining content."""
    def __init__(self, payload):
        self.raw_usage = {}
        self.started_upstream = False
        self.input_bytes = 0
        self.output_bytes = 0
        self.estimable = not bool(payload.get("tools") or payload.get("functions") or payload.get("audio")
                                 or payload.get("modalities"))
        messages = payload.get("messages")
        if not isinstance(messages, list) or not messages:
            self.estimable = False
        else:
            for message in messages:
                if (not isinstance(message, Mapping)
                        or message.get("role") not in ("system", "developer", "user", "assistant")
                        or message.get("tool_calls") or message.get("function_call")
                        or message.get("audio") or message.get("images") or message.get("attachments")
                        or not isinstance(message.get("content"), str)):
                    self.estimable = False
                    continue
                self.input_bytes += len(message["content"].encode("utf-8", errors="replace"))

    def add(self, chunk):
        usage = chunk.get("usage")
        if isinstance(usage, Mapping):
            for name, value in usage.items():
                if name not in _USAGE_FIELDS or value is None:
                    continue
                if isinstance(value, Mapping):
                    value = {key: count for key, count in value.items() if key in _DETAIL_FIELDS and count is not None}
                if isinstance(value, Mapping) and isinstance(self.raw_usage.get(name), dict):
                    self.raw_usage[name].update(value)
                elif isinstance(value, Mapping):
                    self.raw_usage[name] = dict(value)
                else:
                    self.raw_usage[name] = value
        for choice in chunk.get("choices", []):
            delta = choice.get("delta") or {}
            if not isinstance(delta, Mapping):
                self.estimable = False
                continue
            if delta.get("tool_calls") or delta.get("function_call"):
                self.estimable = False
            for field in ("content", "reasoning_content", "refusal"):
                value = delta.get(field)
                if isinstance(value, str):
                    self.output_bytes += len(value.encode("utf-8", errors="replace"))
                elif value is not None:
                    self.estimable = False

    def result(self):
        measured = normalize_usage(self.raw_usage)
        if measured is not None:
            return {"usage_source": "upstream", **measured}
        empty = dict.fromkeys(TOKEN_FIELDS, 0)
        if self.started_upstream and self.estimable:
            prompt = math.ceil(self.input_bytes / 4)
            output = math.ceil(self.output_bytes / 4)
            return {**empty, "usage_source": "estimated", "input_tokens": prompt,
                    "output_tokens": output, "total_tokens": prompt + output}
        return {**empty, "usage_source": "unknown"}


class UsageStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None and str(path) != ":memory:" else None
        self.lock = threading.RLock()
        self._connection = None

    def _db(self):
        if self._connection is None:
            if self.path is not None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(str(self.path) if self.path is not None else ":memory:",
                                         timeout=5, check_same_thread=False)
            connection.row_factory = sqlite3.Row
            try:
                connection.executescript("""
                    CREATE TABLE IF NOT EXISTS requests (
                        id TEXT PRIMARY KEY, started_at REAL NOT NULL, duration_ms REAL NOT NULL,
                        provider TEXT NOT NULL, model TEXT NOT NULL, account_id TEXT, status TEXT NOT NULL,
                        usage_source TEXT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
                        total_tokens INTEGER NOT NULL, cache_read_tokens INTEGER NOT NULL,
                        cache_creation_tokens INTEGER NOT NULL, reasoning_tokens INTEGER NOT NULL, cost_usd REAL
                    );
                    CREATE INDEX IF NOT EXISTS requests_time ON requests(started_at);
                    CREATE INDEX IF NOT EXISTS requests_model_time ON requests(model, started_at);
                    CREATE TABLE IF NOT EXISTS pricing (
                        model TEXT PRIMARY KEY, input REAL, output REAL, cache_read REAL, cache_creation REAL
                    );
                """)
            except Exception:
                connection.close()
                raise
            self._connection = connection
        return self._connection

    def close(self):
        with self.lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def pricing(self):
        with self.lock:
            rows = self._db().execute("SELECT * FROM pricing ORDER BY model").fetchall()
            return {"currency": "USD", "unit": "per_million_tokens", "models": [dict(row) for row in rows]}

    def price_snapshot(self, model):
        with self.lock:
            row = self._db().execute("SELECT * FROM pricing WHERE model=?", (model,)).fetchone()
            return dict(row) if row is not None else None

    def set_pricing(self, model, input=None, output=None, cache_read=None, cache_creation=None):
        if not valid_model(model):
            raise GatewayError("model 必须是完整的平台/模型 ID", 400, "invalid_model")
        prices = dict(input=input, output=output, cache_read=cache_read, cache_creation=cache_creation)
        for name, value in prices.items():
            try:
                valid = value is None or (type(value) in (int, float) and math.isfinite(value) and value >= 0)
            except (OverflowError, TypeError, ValueError):
                valid = False
            if not valid:
                raise GatewayError("参考单价必须是非负有限数字或 null", 400, "invalid_pricing")
            prices[name] = float(value) if value is not None else None
        with self.lock:
            database = self._db()
            with database:
                database.execute("INSERT INTO pricing(model,input,output,cache_read,cache_creation) VALUES (?,?,?,?,?) "
                                 "ON CONFLICT(model) DO UPDATE SET input=excluded.input,output=excluded.output,"
                                 "cache_read=excluded.cache_read,cache_creation=excluded.cache_creation",
                                 (model, *(prices[name] for name in PRICE_FIELDS)))
            return self.pricing()

    @staticmethod
    def _cost(counts, source, prices):
        if source == "unknown" or prices is None:
            return None
        amounts = {"input": counts["input_tokens"] - counts["cache_read_tokens"] - counts["cache_creation_tokens"],
                   "output": counts["output_tokens"], "cache_read": counts["cache_read_tokens"],
                   "cache_creation": counts["cache_creation_tokens"]}
        if any(amount > 0 and prices[name] is None for name, amount in amounts.items()):
            return None
        result = sum(amount * (prices[name] or 0) / 1_000_000 for name, amount in amounts.items())
        return result if math.isfinite(result) else None

    def record(self, *, started_at, duration_ms, provider, model, account_id=None, status="success",
               usage_source="unknown", input_tokens=0, output_tokens=0, total_tokens=0,
               cache_read_tokens=0, cache_creation_tokens=0, reasoning_tokens=0, id=None,
               pricing_snapshot=_CURRENT_PRICE):
        if status not in ("success", "failed", "cancelled") or usage_source not in ("upstream", "estimated", "unknown"):
            raise ValueError("Invalid usage record classification")
        counts = dict(input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=total_tokens,
                      cache_read_tokens=cache_read_tokens, cache_creation_tokens=cache_creation_tokens,
                      reasoning_tokens=reasoning_tokens)
        if (any(_count(value) is None for value in counts.values())
                or input_tokens + output_tokens > MAX_COUNT
                or input_tokens + output_tokens != total_tokens
                or cache_read_tokens + cache_creation_tokens > input_tokens or reasoning_tokens > output_tokens):
            raise ValueError("Invalid normalized usage counts")
        if isinstance(started_at, str):
            started_at = datetime.fromisoformat(started_at)
        if isinstance(started_at, datetime):
            if started_at.tzinfo is None:
                raise ValueError("Usage timestamps must include a timezone")
            started_at = started_at.timestamp()
        if (type(started_at) not in (int, float) or not math.isfinite(started_at)
                or type(duration_ms) not in (int, float) or not math.isfinite(duration_ms) or duration_ms < 0):
            raise ValueError("Invalid usage timing")
        request_id = str(id or uuid.uuid4().hex)
        with self.lock:
            database = self._db()
            prices = (database.execute("SELECT * FROM pricing WHERE model=?", (model,)).fetchone()
                      if pricing_snapshot is _CURRENT_PRICE else pricing_snapshot)
            cost = self._cost(counts, usage_source, prices)
            with database:
                database.execute("INSERT OR IGNORE INTO requests VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (request_id, started_at, duration_ms, provider, model, account_id, status,
                                  usage_source, *(counts[name] for name in TOKEN_FIELDS), cost))
        return request_id

    @staticmethod
    def _metrics(row):
        result = {name: row[name] or 0 for name in ("requests", "successful_requests", "failed_requests",
                  "cancelled_requests", *TOKEN_FIELDS, "measured_requests", "estimated_requests",
                  "unknown_requests", "priced_requests", "unpriced_requests")}
        result["cost_usd"] = row["cost_usd"] if result["requests"] and not result["unpriced_requests"] else None
        result["avg_duration_ms"] = row["avg_duration_ms"] or 0
        result["cache_hit_rate"] = (result["cache_read_tokens"] / result["input_tokens"]
                                    if result["input_tokens"] else 0)
        return result

    @staticmethod
    def _aggregate_sql():
        return ",".join(["COUNT(*) AS requests",
            "SUM(status='success') AS successful_requests", "SUM(status='failed') AS failed_requests",
            "SUM(status='cancelled') AS cancelled_requests",
            *(f"SUM({name}) AS {name}" for name in TOKEN_FIELDS),
            "SUM(usage_source='upstream') AS measured_requests",
            "SUM(usage_source='estimated') AS estimated_requests", "SUM(usage_source='unknown') AS unknown_requests",
            "SUM(cost_usd IS NOT NULL) AS priced_requests", "SUM(cost_usd IS NULL) AS unpriced_requests",
            "SUM(cost_usd) AS cost_usd", "AVG(duration_ms) AS avg_duration_ms"])

    def summary(self, days=7, granularity="day", provider=None, model=None):
        if type(days) is not int or not 1 <= days <= 90:
            raise GatewayError("统计天数必须是 1 到 90 的整数", 400, "invalid_range")
        if granularity not in ("day", "hour"):
            raise GatewayError("统计粒度必须是 day 或 hour", 400, "invalid_granularity")
        if provider is not None and (not isinstance(provider, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", provider)):
            raise GatewayError("平台筛选无效", 400, "invalid_provider")
        if model is not None and not valid_model(model):
            raise GatewayError("模型筛选需要完整平台/模型 ID", 400, "invalid_model")
        now = time.time()
        local_now = datetime.fromtimestamp(now, SHANGHAI)
        today = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        start = today - timedelta(days=days - 1)
        filters, parameters = ["started_at<=?"], [now]
        if provider is not None:
            filters.append("provider=?")
            parameters.append(provider)
        if model is not None:
            filters.append("model=?")
            parameters.append(model)
        where = " AND ".join(filters)
        aggregates = self._aggregate_sql()
        with self.lock:
            database = self._db()
            def metrics(since=None):
                condition = where + (" AND started_at>=?" if since is not None else "")
                args = [*parameters, since] if since is not None else parameters
                return self._metrics(database.execute(f"SELECT {aggregates} FROM requests WHERE {condition}", args).fetchone())
            period = metrics(start.timestamp())
            period_where = where + " AND started_at>=?"
            period_args = [*parameters, start.timestamp()]
            by_provider = [{"provider": row["provider"], **self._metrics(row)} for row in database.execute(
                f"SELECT provider,{aggregates} FROM requests WHERE {period_where} GROUP BY provider ORDER BY requests DESC,provider",
                period_args).fetchall()]
            by_model = [{"provider": row["provider"], "model": row["model"], **self._metrics(row)} for row in database.execute(
                f"SELECT provider,model,{aggregates} FROM requests WHERE {period_where} GROUP BY provider,model ORDER BY requests DESC,model",
                period_args).fetchall()]
            date_format = "%Y-%m-%d" if granularity == "day" else "%Y-%m-%dT%H:00:00+08:00"
            trend_rows = database.execute(
                f"SELECT strftime(?,started_at,'unixepoch','+8 hours') AS bucket,{aggregates} FROM requests "
                f"WHERE {period_where} GROUP BY bucket ORDER BY bucket", [date_format, *period_args]).fetchall()
            indexed = {row["bucket"]: self._metrics(row) for row in trend_rows}
            empty = self._metrics(database.execute(f"SELECT {aggregates} FROM requests WHERE 0").fetchone())
            step = timedelta(days=1) if granularity == "day" else timedelta(hours=1)
            bucket = start
            trend = []
            while bucket <= local_now:
                label = bucket.strftime("%Y-%m-%d") if granularity == "day" else bucket.isoformat(timespec="seconds")
                trend.append({"bucket": label, **indexed.get(label, empty)})
                bucket += step
            recent = []
            for row in database.execute(f"SELECT * FROM requests WHERE {period_where} ORDER BY started_at DESC,id DESC LIMIT 20",
                                        period_args).fetchall():
                public = dict(row)
                public["started_at"] = datetime.fromtimestamp(row["started_at"], SHANGHAI).isoformat(timespec="seconds")
                recent.append(public)
            rolling = metrics(now - 60)
            return dict(timezone="Asia/Shanghai", days=days, granularity=granularity, today=metrics(today.timestamp()),
                        lifetime=metrics(), period=period, rpm=rolling["requests"], tpm=rolling["total_tokens"],
                        by_provider=by_provider, by_model=by_model, trend=trend, recent=recent)
