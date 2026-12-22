"""Telemetry analytics and knowledge-base health insights for ExpHub."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from exphub.core.store import ExpHubStore, normalize_harness

_POSITIVE_OUTCOMES = {"adopted", "helpful"}
_ATTENTION_OUTCOMES = {"needs_revision", "rule_ignored", "not_applicable"}


@dataclass(frozen=True)
class EntryUsageStat:
    doc_id: str
    title: str
    category: str
    search_hits: int
    detail_reads: int
    feedback_positive: int
    feedback_attention: int
    total_interactions: int
    last_seen_at: str


@dataclass(frozen=True)
class ZombieEntry:
    doc_id: str
    title: str
    category: str
    verification_status: str
    updated_at: str


@dataclass(frozen=True)
class RecentEvent:
    id: int
    timestamp: str
    harness: str
    event_type: str
    query: str | None
    doc_id: str | None
    outcome: str | None
    note: str | None
    latency_ms: float | None


@dataclass(frozen=True)
class TelemetryReport:
    window_days: int | None
    harness_filter: str | None
    total_events: int
    by_harness: dict[str, int]
    by_event_type: dict[str, int]
    feedback_outcomes: dict[str, int]
    adoption_rate: float | None
    avg_search_latency_ms: float | None
    p95_search_latency_ms: float | None
    avg_lint_latency_ms: float | None
    active_experience_count: int
    total_experience_count: int
    coverage_rate: float
    top_entries: list[EntryUsageStat]
    flagged_entries: list[EntryUsageStat]
    zombie_entries: list[ZombieEntry]
    recent_events: list[RecentEvent]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(pct * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def summarize_telemetry(
    store: ExpHubStore,
    *,
    days: int | None = None,
    harness: str | None = None,
    top_n: int = 10,
    recent_n: int = 20,
) -> TelemetryReport:
    """Aggregate usage telemetry, hit rankings, feedback adoption, and zombie entries."""
    clauses: list[str] = []
    params: list[object] = []

    if days is not None and days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        clauses.append("timestamp >= ?")
        params.append(cutoff)
    normalized_filter: str | None = None
    if harness and harness.strip():
        normalized_filter = normalize_harness(harness)
        clauses.append("LOWER(TRIM(harness)) = ?")
        params.append(normalized_filter)

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = store._conn.execute(
        f"""
        SELECT id, timestamp, harness, event_type, query, doc_id, outcome, note, latency_ms
        FROM telemetry_events
        {where}
        ORDER BY id DESC
        """,
        params,
    ).fetchall()

    experiences = store.list_documents(doc_kinds=("experience",))
    exp_map = {doc.doc_id: doc for doc in experiences}

    by_harness: Counter[str] = Counter()
    by_event_type: Counter[str] = Counter()
    feedback_outcomes: Counter[str] = Counter()
    search_latencies: list[float] = []
    lint_latencies: list[float] = []

    per_doc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "search_hits": 0,
            "detail_reads": 0,
            "feedback_positive": 0,
            "feedback_attention": 0,
            "last_seen_at": "",
        }
    )

    recent_events: list[RecentEvent] = []

    for row in rows:
        ev_harness = normalize_harness(str(row["harness"]))
        ev_type = str(row["event_type"])
        ev_doc_id = row["doc_id"]
        ev_outcome = row["outcome"]
        ev_latency = float(row["latency_ms"]) if row["latency_ms"] is not None else None
        ev_ts = str(row["timestamp"])

        by_harness[ev_harness] += 1
        by_event_type[ev_type] += 1

        if ev_type == "search" and ev_latency is not None:
            search_latencies.append(ev_latency)
        elif ev_type == "lint" and ev_latency is not None:
            lint_latencies.append(ev_latency)

        if ev_type == "feedback" and ev_outcome:
            feedback_outcomes[str(ev_outcome)] += 1

        if ev_doc_id and str(ev_doc_id) in exp_map:
            doc_key = str(ev_doc_id)
            bucket = per_doc[doc_key]
            if not bucket["last_seen_at"] or ev_ts > bucket["last_seen_at"]:
                bucket["last_seen_at"] = ev_ts
            if ev_type == "search":
                bucket["search_hits"] += 1
            elif ev_type == "detail_read":
                bucket["detail_reads"] += 1
            elif ev_type == "feedback":
                outcome_lower = str(ev_outcome or "").lower()
                if outcome_lower in _POSITIVE_OUTCOMES:
                    bucket["feedback_positive"] += 1
                elif outcome_lower in _ATTENTION_OUTCOMES:
                    bucket["feedback_attention"] += 1

        if len(recent_events) < max(1, recent_n):
            recent_events.append(
                RecentEvent(
                    id=int(row["id"]),
                    timestamp=ev_ts,
                    harness=ev_harness,
                    event_type=ev_type,
                    query=row["query"],
                    doc_id=ev_doc_id,
                    outcome=ev_outcome,
                    note=row["note"],
                    latency_ms=ev_latency,
                )
            )

    usage_stats: list[EntryUsageStat] = []
    for doc_id, bucket in per_doc.items():
        doc = exp_map[doc_id]
        total_int = (
            bucket["search_hits"]
            + bucket["detail_reads"]
            + bucket["feedback_positive"]
            + bucket["feedback_attention"]
        )
        usage_stats.append(
            EntryUsageStat(
                doc_id=doc_id,
                title=doc.title,
                category=doc.category,
                search_hits=bucket["search_hits"],
                detail_reads=bucket["detail_reads"],
                feedback_positive=bucket["feedback_positive"],
                feedback_attention=bucket["feedback_attention"],
                total_interactions=total_int,
                last_seen_at=bucket["last_seen_at"],
            )
        )

    usage_stats.sort(
        key=lambda item: (
            item.total_interactions,
            item.feedback_positive,
            item.detail_reads,
            item.search_hits,
        ),
        reverse=True,
    )

    flagged = [item for item in usage_stats if item.feedback_attention > 0]
    flagged.sort(key=lambda item: (item.feedback_attention, item.total_interactions), reverse=True)

    active_ids = set(per_doc.keys())
    zombies = [
        ZombieEntry(
            doc_id=doc.doc_id,
            title=doc.title,
            category=doc.category,
            verification_status=doc.verification_status,
            updated_at=doc.updated_at,
        )
        for doc in experiences
        if doc.doc_id not in active_ids
    ]

    total_feedback = sum(feedback_outcomes.values())
    positive_feedback = sum(
        cnt for outcome, cnt in feedback_outcomes.items() if outcome.lower() in _POSITIVE_OUTCOMES
    )
    adoption_rate = round(positive_feedback / total_feedback, 4) if total_feedback > 0 else None

    total_exp = len(experiences)
    active_exp = len(active_ids)
    coverage_rate = round(active_exp / total_exp, 4) if total_exp > 0 else 0.0

    return TelemetryReport(
        window_days=days,
        harness_filter=normalized_filter,
        total_events=len(rows),
        by_harness=dict(by_harness.most_common()),
        by_event_type=dict(by_event_type.most_common()),
        feedback_outcomes=dict(feedback_outcomes.most_common()),
        adoption_rate=adoption_rate,
        avg_search_latency_ms=_mean(search_latencies),
        p95_search_latency_ms=_percentile(search_latencies, 0.95),
        avg_lint_latency_ms=_mean(lint_latencies),
        active_experience_count=active_exp,
        total_experience_count=total_exp,
        coverage_rate=coverage_rate,
        top_entries=usage_stats[: max(1, top_n)],
        flagged_entries=flagged,
        zombie_entries=zombies,
        recent_events=recent_events,
    )
