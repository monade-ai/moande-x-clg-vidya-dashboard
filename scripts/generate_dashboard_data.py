#!/usr/bin/env python3
"""
Generate real dashboard values from a College Vidya campaign export CSV.

The script computes the dashboard metrics locally, then optionally asks Gemini
to merge and polish the reason buckets from aggregate data only. Keep the API
key in GEMINI_API_KEY or pass it at runtime; do not commit it to source.
"""

from __future__ import annotations

import argparse
import csv
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any


DEFAULT_CSV = "20260508 combined attempted only from 11 exports.csv"
DEFAULT_OUTPUT = "public/dashboard_data.json"
LLM_ANALYSIS_OUTPUT = "gemini_dashboard_bucket_analysis.csv"

FUNNEL_BUCKETS = {
    "Qualified",
    "Not Interested",
    "Uncertain",
    "Did Not Connect",
}

NOT_INTERESTED_BUCKETS = [
    "No requirement",
    "Already has solution",
    "Budget/price",
    "Preferred other option",
    "Wrong number/person",
    "Other",
]

UNCERTAIN_BUCKETS = [
    "Disconnected on hearing reason",
    "No clear outcome / callback",
    "Voicemail",
    "Language barrier",
    "Asked to call later",
    "Other",
]

OBJECTION_BUCKETS = {
    "Fence-sitters (Undecided/Delaying)": [
        "call later",
        "call me later",
        "callback",
        "call back",
        "baad me",
        "baad mein",
        "later",
        "not now",
        "busy",
    ],
    "Too Expensive / Fee Concerns": [
        "fee",
        "fees",
        "expensive",
        "cost",
        "budget",
        "loan",
        "emi",
        "scholarship",
        "paisa",
        "afford",
    ],
    "Comparing Other Options": [
        "other university",
        "another university",
        "college",
        "compare",
        "comparison",
        "other option",
        "already enrolled",
    ],
    "Trust / Legitimacy Concerns": [
        "trust",
        "fake",
        "fraud",
        "legit",
        "genuine",
        "approved",
        "ugc",
        "valid",
        "recognised",
        "recognized",
    ],
    "Skeptical of Online Degrees": [
        "online degree",
        "online course",
        "distance",
        "value",
        "worth",
        "validity",
        "placement",
    ],
}

SAVED_BUCKETS = {
    "Smart Program Redirects (e.g. MBA to BBA)": [
        "bba",
        "b.com",
        "bcom",
        "mba",
        "program",
        "course",
        "alternative",
        "different course",
    ],
    "Financial Objection Handled (Scholarships/Loans)": [
        "fee",
        "fees",
        "loan",
        "emi",
        "scholarship",
        "discount",
        "budget",
        "afford",
    ],
    "Fence-Sitter Recovered to Session": [
        "session",
        "counselling",
        "counseling",
        "callback",
        "call back",
        "later",
        "scheduled",
    ],
}

AGENT_PATTERNS = {
    "Number of questions answered correctly": re.compile(
        r"\b(ugc|approved|valid|fee|fees|duration|semester|university|course|program|placement|admission|eligibility)\b",
        re.IGNORECASE,
    ),
    "Number of objections handled gracefully": re.compile(
        r"\b(understand|samajh|bilkul|of course|no problem|koi baat nahi|let me explain|i can help)\b",
        re.IGNORECASE,
    ),
    "Recovered successfully after user interrupted": re.compile(
        r"\b(are you there|can you hear|sun pa|continue|shall i|one moment|ji ji|haan ji)\b",
        re.IGNORECASE,
    ),
    "Off-topic tangents recovered back to script": re.compile(
        r"\b(coming back|back to|as i was saying|main bata|let me tell|regarding your course)\b",
        re.IGNORECASE,
    ),
    "Empathetic listening responses used": re.compile(
        r"\b(i understand|samajh|bilkul|great|congratulations|sure|no worries|theek hai|right)\b",
        re.IGNORECASE,
    ),
    "Ineligible leads saved via alternative program suggestions": re.compile(
        r"\b(alternative|other course|different program|bba|bcom|b\.com|eligible|eligibility)\b",
        re.IGNORECASE,
    ),
    "Language auto-switched to match user (Hindi/English)": re.compile(
        r"\b(haan|nahi|ji|aap|kaise|theek|samajh|bataye|karenge|mein|hai)\b",
        re.IGNORECASE,
    ),
}


def read_csv(path: Path) -> list[dict[str, str]]:
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            with path.open("r", newline="", encoding=encoding) as handle:
                return list(csv.DictReader(handle))
        except UnicodeDecodeError:
            continue
    raise SystemExit(f"[ERROR] Could not decode CSV: {path}")


def nonempty(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"", "nan", "none", "null"}:
        return ""
    return text


def discover_attempts(columns: list[str]) -> list[int]:
    attempts = set()
    for column in columns:
        match = re.match(r"Attempt_(\d+)_(?:Analytics_|Tag$|Call_ID$|Call_Connected$)", column)
        if match:
            attempts.add(int(match.group(1)))
    return sorted(attempts)


def parse_datetime(value: str) -> datetime | None:
    value = nonempty(value)
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
            try:
                return datetime.strptime(value, fmt)
            except ValueError:
                pass
    return None


def parse_source_date(value: str) -> datetime | None:
    text = nonempty(value)
    if not text:
        return None
    for pattern, order in (
        (r"(?<!\d)(\d{8})(?!\d)", "ymd"),
        (r"(?<!\d)(\d{1,2})-(\d{1,2})-(\d{2,4})(?!\d)", "dmy"),
    ):
        match = re.search(pattern, text)
        if not match:
            continue
        try:
            if order == "ymd":
                return datetime.strptime(match.group(1), "%Y%m%d")
            day, month, year = match.groups()
            year = int(year)
            if year < 100:
                year += 2000
            return datetime(int(year), int(month), int(day))
        except ValueError:
            continue
    return None


def classify_attempt_tag(raw_tag: str, connected: str = "") -> str:
    tag = nonempty(raw_tag).lower()
    connected_value = nonempty(connected).lower()

    if tag:
        if any(token in tag for token in ["did not pick", "no pick", "not pick", "voicemail", "not reachable"]):
            return "Did Not Connect"
        if any(token in tag for token in ["not interested", "not_interested", "declined", "no requirement"]):
            return "Not Interested"
        if "qualified" in tag or ("interested" in tag and "not" not in tag):
            return "Qualified"
        if any(token in tag for token in ["uncertain", "callback", "call back", "busy", "language"]):
            return "Uncertain"
    if connected_value in {"false", "0", "no", "n", "not connected"}:
        return "Did Not Connect"
    if connected_value in {"true", "1", "yes", "y", "connected"}:
        return "Uncertain"
    return "Did Not Connect"


def classify_verdict(raw_verdict: str, call_quality: str, uncertain_tag: str, ni_tag: str) -> str:
    verdict = nonempty(raw_verdict).lower()
    quality = nonempty(call_quality).lower()
    uncertain = nonempty(uncertain_tag).lower()
    ni = nonempty(ni_tag).lower()

    if "not_connected" in quality or "not connected" in quality:
        return "Did Not Connect"
    if any(token in uncertain for token in ["did not pick", "voicemail", "no response", "not reachable", "not connected"]):
        return "Did Not Connect"
    if "not interested" in verdict or ni:
        return "Not Interested"
    if "interested" in verdict or "qualified" in verdict:
        return "Qualified"
    if verdict or uncertain:
        return "Uncertain"
    return "Did Not Connect"


def row_attempts(row: dict[str, str], attempts: list[int]) -> list[dict[str, Any]]:
    parsed = []
    for attempt in attempts:
        prefix = f"Attempt_{attempt}_Analytics_"
        analytics_verdict = nonempty(row.get(prefix + "verdict", ""))
        tag_verdict = classify_attempt_tag(
            row.get(f"Attempt_{attempt}_Tag", ""),
            row.get(f"Attempt_{attempt}_Call_Connected", ""),
        )
        if analytics_verdict:
            verdict = classify_verdict(
                analytics_verdict,
                row.get(prefix + "call_quality", ""),
                row.get(prefix + "key_discoveries.uncertain_tag", ""),
                row.get(prefix + "key_discoveries.not_interested_tag", ""),
            )
        else:
            verdict = tag_verdict
        timestamp = parse_datetime(row.get(prefix + "analysis_timestamp", ""))
        has_any_data = any(
            nonempty(row.get(prefix + suffix, ""))
            for suffix in (
                "JSON",
                "analysis_timestamp",
                "call_quality",
                "verdict",
                "summary",
                "key_discoveries.uncertain_tag",
                "key_discoveries.not_interested_tag",
            )
        ) or any(
            nonempty(row.get(f"Attempt_{attempt}_{suffix}", ""))
            for suffix in ("Call_ID", "Tag", "Call_Connected")
        )
        if has_any_data:
            parsed.append(
                {
                    "attempt": attempt,
                    "verdict": verdict,
                    "timestamp": timestamp,
                    "prefix": prefix,
                    "tag": nonempty(row.get(f"Attempt_{attempt}_Tag", "")),
                    "connected": nonempty(row.get(f"Attempt_{attempt}_Call_Connected", "")),
                }
            )
    return parsed


def final_verdict(attempt_rows: list[dict[str, Any]], row: dict[str, str]) -> str:
    meaningful = [item for item in attempt_rows if item["verdict"] != "Did Not Connect"]
    if meaningful:
        return meaningful[-1]["verdict"]
    if nonempty(row.get("Not Interested_Tag")) or nonempty(row.get("Not Interested_Reason")):
        return "Not Interested"
    top_uncertain = nonempty(row.get("Uncertain_Tag")) or nonempty(row.get("Uncertain_Reason"))
    if top_uncertain:
        text = top_uncertain.lower()
        if any(token in text for token in ["did not pick", "voicemail", "no response", "not connected"]):
            return "Did Not Connect"
        return "Uncertain"
    return "Did Not Connect"


def latest_timestamp(attempt_rows: list[dict[str, Any]], row: dict[str, str]) -> datetime | None:
    timestamps = [item["timestamp"] for item in attempt_rows if item["timestamp"]]
    if timestamps:
        return max(timestamps)
    return parse_source_date(row.get("Source File", ""))


def first_present(row: dict[str, str], columns: list[str]) -> str:
    for column in columns:
        value = nonempty(row.get(column))
        if value:
            return value
    return ""


def reason_for(row: dict[str, str], verdict: str, attempt_rows: list[dict[str, Any]]) -> str:
    if verdict == "Not Interested":
        columns = ["Not Interested_Tag", "Not Interested_Reason"]
        for attempt in reversed(attempt_rows):
            prefix = attempt["prefix"]
            columns.extend(
                [
                    prefix + "key_discoveries.not_interested_tag",
                    prefix + "key_discoveries.not_interested_reason",
                ]
            )
        return first_present(row, columns)
    if verdict in {"Uncertain", "Did Not Connect"}:
        columns = ["Uncertain_Tag", "Uncertain_Reason"]
        for attempt in reversed(attempt_rows):
            prefix = attempt["prefix"]
            columns.extend(
                [
                    prefix + "key_discoveries.uncertain_tag",
                    prefix + "key_discoveries.uncertain_reason",
                ]
            )
        return first_present(row, columns)
    return ""


def confidence_score(row: dict[str, str], attempt_rows: list[dict[str, Any]]) -> float | None:
    for attempt in reversed(attempt_rows):
        prefix = attempt["prefix"]
        column = prefix + "key_discoveries.qualified_confidence_score"
        value = nonempty(row.get(column))
        if not value:
            continue
        try:
            return float(value)
        except ValueError:
            continue
    return None


def count_pattern(pattern: re.Pattern[str], text: str) -> int:
    return len(pattern.findall(text or ""))


def bucket_from_text(text: str, buckets: dict[str, list[str]], fallback: str) -> str:
    lowered = text.lower()
    for label, keywords in buckets.items():
        if any(keyword in lowered for keyword in keywords):
            return label
    return fallback


def dashboard_bucket_from_llm(bucket: str) -> str:
    normalized = nonempty(bucket).replace("_", " ").strip().lower()
    mapping = {
        "qualified": "Qualified",
        "interested": "Qualified",
        "not interested": "Not Interested",
        "notinterested": "Not Interested",
        "uncertain": "Uncertain",
        "did not connect": "Did Not Connect",
        "didnotconnect": "Did Not Connect",
        "dnc": "Did Not Connect",
    }
    return mapping.get(normalized, "")


def normalize_dashboard_reason(verdict: str, reason: str) -> str:
    text = nonempty(reason).lower()
    if verdict == "Not Interested":
        if not text:
            return "Other"
        if any(token in text for token in ["already", "enrolled", "admission", "solution"]):
            return "Already has solution"
        if any(token in text for token in ["budget", "fee", "fees", "price", "cost", "expensive", "paisa"]):
            return "Budget/price"
        if any(token in text for token in ["wrong", "invalid", "not the person", "not decision"]):
            return "Wrong number/person"
        if any(token in text for token in ["other", "another", "different", "preferred"]):
            return "Preferred other option"
        if any(token in text for token in ["not looking", "no requirement", "no need", "do not call", "dnc"]):
            return "No requirement"
        return "Other"
    if verdict == "Uncertain":
        if not text:
            return "No clear outcome / callback"
        if any(token in text for token in ["language", "hindi", "english"]):
            return "Language barrier"
        if any(token in text for token in ["voicemail", "no_response", "no response", "not reachable"]):
            return "Voicemail"
        if any(token in text for token in ["call later", "call back", "callback", "wrong timing", "busy"]):
            return "Asked to call later"
        if any(token in text for token in ["hearing call reason", "hearing reason"]):
            return "Disconnected on hearing reason"
        if any(token in text for token in ["disconnect", "cut", "minimal conversation", "mid-conversation"]):
            return "No clear outcome / callback"
        return "Other"
    return ""


def dashboard_reason_from_llm(verdict: str, reason: str) -> str:
    reason = nonempty(reason)
    if verdict == "Not Interested" and reason in NOT_INTERESTED_BUCKETS:
        return reason
    if verdict == "Uncertain" and reason in UNCERTAIN_BUCKETS:
        return reason
    return ""


def compact_row_for_llm(row: dict[str, str], row_index: int, attempts: list[int]) -> dict[str, Any]:
    attempt_values = []
    for attempt in attempts:
        tag = nonempty(row.get(f"Attempt_{attempt}_Tag", ""))
        connected = nonempty(row.get(f"Attempt_{attempt}_Call_Connected", ""))
        summary = nonempty(row.get(f"Attempt_{attempt}_Analytics_summary", ""))
        verdict = nonempty(row.get(f"Attempt_{attempt}_Analytics_verdict", ""))
        if tag or connected or summary or verdict:
            attempt_values.append(
                {
                    "attempt": attempt,
                    "tag": tag,
                    "connected": connected,
                    "analytics_verdict": verdict,
                    "summary": summary[:500],
                    "not_interested_tag": nonempty(
                        row.get(f"Attempt_{attempt}_Analytics_key_discoveries.not_interested_tag", "")
                    ),
                    "not_interested_reason": nonempty(
                        row.get(f"Attempt_{attempt}_Analytics_key_discoveries.not_interested_reason", "")
                    ),
                    "uncertain_tag": nonempty(
                        row.get(f"Attempt_{attempt}_Analytics_key_discoveries.uncertain_tag", "")
                    ),
                    "uncertain_reason": nonempty(
                        row.get(f"Attempt_{attempt}_Analytics_key_discoveries.uncertain_reason", "")
                    ),
                }
            )

    return {
        "row_index": row_index,
        "source_file": nonempty(row.get("Source File", "")),
        "lead_id": nonempty(row.get("Unique Lead ID (yours)", "")),
        "attempt_status": nonempty(row.get("Attempt Status", "")),
        "qualified_confidence": nonempty(row.get("Qualified_confidence", "")),
        "not_interested_tag": nonempty(row.get("Not Interested_Tag", "")),
        "not_interested_reason": nonempty(row.get("Not Interested_Reason", "")),
        "uncertain_tag": nonempty(row.get("Uncertain_Tag", "")),
        "uncertain_reason": nonempty(row.get("Uncertain_Reason", "")),
        "attempts": attempt_values,
        "transcript_excerpt": nonempty(row.get("Transcript", ""))[:1200],
    }


def extract_json_array(text: str) -> list[dict[str, Any]]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return parsed
    except json.JSONDecodeError:
        pass
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("Gemini response did not contain a JSON array")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, list):
        raise ValueError("Gemini response was not a list")
    return parsed


def ask_gemini_for_classifications(
    api_key: str,
    model: str,
    batch: list[dict[str, Any]],
    max_retries: int = 8,
) -> list[dict[str, Any]]:
    prompt = {
        "task": (
            "Classify each College Vidya lead into the dashboard buckets. "
            "Prefer the last meaningful connected outcome; a later did-not-pick attempt "
            "should not erase an earlier qualified/not-interested conversation."
        ),
        "dashboard_funnel_buckets": sorted(FUNNEL_BUCKETS),
        "not_interested_reason_buckets": NOT_INTERESTED_BUCKETS,
        "uncertain_reason_buckets": UNCERTAIN_BUCKETS,
        "rules": [
            "Qualified means interested enough for College Vidya follow-up, counselling/session/callback booked, or explicit qualified/interested signal.",
            "Not Interested means clearly declined, no requirement, already enrolled/has solution, wrong person, or rejected the offer.",
            "Uncertain means connected but no clear qualified or not-interested outcome, including callback without qualification, busy, language issue, or disconnected mid-conversation.",
            "Did Not Connect means no real conversation happened across attempts.",
        ],
        "return_shape": [
            {
                "row_index": 0,
                "dashboard_bucket": "Qualified|Not Interested|Uncertain|Did Not Connect",
                "reason_bucket": "one allowed reason bucket or empty for Qualified/Did Not Connect",
                "confidence": 0,
                "reason": "short business-readable reason",
            }
        ],
        "rows": batch,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = json.dumps(
        {
            "contents": [{"parts": [{"text": json.dumps(prompt, ensure_ascii=False)}]}],
            "generationConfig": {"response_mime_type": "application/json"},
        }
    ).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    last_error: Exception | None = None
    for attempt in range(max_retries):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                data = json.loads(response.read().decode("utf-8"))
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = extract_json_array(text)
            break
        except urllib.error.HTTPError as exc:
            last_error = exc
            body = exc.read().decode("utf-8", errors="replace")
            retry_seconds = 30
            try:
                error_data = json.loads(body)
                for detail in error_data.get("error", {}).get("details", []):
                    delay = detail.get("retryDelay")
                    if isinstance(delay, str) and delay.endswith("s"):
                        retry_seconds = max(retry_seconds, int(float(delay[:-1])) + 5)
            except (ValueError, TypeError):
                pass
            if exc.code not in {429, 500, 502, 503, 504} or attempt == max_retries - 1:
                raise urllib.error.HTTPError(exc.url, exc.code, body, exc.headers, exc.fp) from exc
            print(f"[GEMINI] Transient HTTP {exc.code}; waiting {retry_seconds}s before retry {attempt + 2}/{max_retries}")
            time.sleep(retry_seconds)
        except (
            urllib.error.URLError,
            TimeoutError,
            http.client.RemoteDisconnected,
            json.JSONDecodeError,
            KeyError,
            ValueError,
        ) as exc:
            last_error = exc
            if attempt == max_retries - 1:
                raise
            retry_seconds = 5 * (attempt + 1)
            print(f"[GEMINI] Transient response error; waiting {retry_seconds}s before retry {attempt + 2}/{max_retries}: {exc}")
            time.sleep(retry_seconds)
    else:
        raise RuntimeError(f"Gemini request failed: {last_error}")
    by_index = {int(item["row_index"]): item for item in parsed}
    results = []
    for row in batch:
        row_index = int(row["row_index"])
        item = by_index.get(row_index)
        if not item:
            raise ValueError(f"Gemini missed row_index {row_index}")
        bucket = dashboard_bucket_from_llm(str(item.get("dashboard_bucket", "")))
        if bucket not in FUNNEL_BUCKETS:
            raise ValueError(f"Invalid dashboard bucket for row {row_index}: {item.get('dashboard_bucket')!r}")
        reason_bucket = nonempty(item.get("reason_bucket", ""))
        if bucket == "Not Interested" and reason_bucket not in NOT_INTERESTED_BUCKETS:
            reason_bucket = "Other"
        elif bucket == "Uncertain" and reason_bucket not in UNCERTAIN_BUCKETS:
            reason_bucket = "Other"
        elif bucket in {"Qualified", "Did Not Connect"}:
            reason_bucket = ""
        results.append(
            {
                "row_index": row_index,
                "dashboard_bucket": bucket,
                "reason_bucket": reason_bucket,
                "confidence": nonempty(item.get("confidence", "")),
                "reason": nonempty(item.get("reason", "")),
            }
        )
    return results


def read_llm_results(path: Path) -> dict[int, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    results = {}
    for row in rows:
        try:
            row_index = int(row.get("row_index", ""))
        except ValueError:
            continue
        bucket = dashboard_bucket_from_llm(row.get("dashboard_bucket", ""))
        if bucket in FUNNEL_BUCKETS:
            row["dashboard_bucket"] = bucket
            results[row_index] = row
    return results


def write_llm_results(path: Path, results: dict[int, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["row_index", "dashboard_bucket", "reason_bucket", "confidence", "reason"]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row_index in sorted(results):
            row = results[row_index]
            writer.writerow({field: row.get(field, "") for field in fields})


def classify_rows_with_llm(
    rows: list[dict[str, str]],
    attempts: list[int],
    api_key: str,
    model: str,
    output_path: Path,
    batch_size: int,
    limit: int,
    resume: bool,
) -> dict[int, dict[str, str]]:
    results = read_llm_results(output_path) if resume else {}
    indexed_rows = list(enumerate(rows))
    if limit:
        indexed_rows = indexed_rows[:limit]
    pending = [
        compact_row_for_llm(row, row_index, attempts)
        for row_index, row in indexed_rows
        if row_index not in results
    ]
    total_batches = (len(pending) + batch_size - 1) // batch_size
    for start in range(0, len(pending), batch_size):
        batch = pending[start : start + batch_size]
        print(f"[GEMINI] Classifying batch {start // batch_size + 1}/{total_batches}")
        classified = ask_gemini_for_classifications(api_key, model, batch)
        for item in classified:
            results[int(item["row_index"])] = item
        write_llm_results(output_path, results)
    return results


def compute_dashboard(
    rows: list[dict[str, str]],
    attempts: list[int],
    llm_results: dict[int, dict[str, str]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    funnel = Counter()
    ni_reasons: Counter[str] = Counter()
    uncertain_reasons: Counter[str] = Counter()
    call_volume: dict[str, Counter[str]] = defaultdict(Counter)
    objection_totals: Counter[str] = Counter()
    objection_recovered: Counter[str] = Counter()
    saved_leads: Counter[str] = Counter()
    agent_totals: Counter[str] = Counter()
    qualified_scores = []
    analyzed_calls = 0

    llm_results = llm_results or {}
    day_labels: dict[str, str] = {}

    for row_index, row in enumerate(rows):
        attempts_for_row = row_attempts(row, attempts)
        llm_result = llm_results.get(row_index)
        verdict = (
            dashboard_bucket_from_llm(llm_result.get("dashboard_bucket", ""))
            if llm_result
            else ""
        ) or final_verdict(attempts_for_row, row)
        timestamp = latest_timestamp(attempts_for_row, row)
        transcript = nonempty(row.get("Transcript"))
        reason = nonempty(llm_result.get("reason_bucket", "")) if llm_result else ""
        if not reason:
            reason = reason_for(row, verdict, attempts_for_row)

        funnel["totalCalls"] += 1
        if verdict == "Qualified":
            funnel["qualified"] += 1
            score = confidence_score(row, attempts_for_row)
            if score is not None:
                qualified_scores.append(score)
        elif verdict == "Not Interested":
            funnel["notInterested"] += 1
            normalized_reason = (
                dashboard_reason_from_llm(verdict, reason) if llm_result else normalize_dashboard_reason(verdict, reason)
            )
            if normalized_reason:
                ni_reasons[normalized_reason] += 1
        elif verdict == "Uncertain":
            funnel["uncertain"] += 1
            normalized_reason = (
                dashboard_reason_from_llm(verdict, reason) if llm_result else normalize_dashboard_reason(verdict, reason)
            )
            if normalized_reason:
                uncertain_reasons[normalized_reason] += 1
        else:
            funnel["didNotConnect"] += 1

        if verdict != "Did Not Connect":
            funnel["connected"] += 1

        if timestamp:
            day = timestamp.date().isoformat()
            call_volume[day][verdict] += 1

        objection_text = " ".join([reason, transcript])
        for bucket, keywords in OBJECTION_BUCKETS.items():
            if any(keyword in objection_text.lower() for keyword in keywords):
                objection_totals[bucket] += 1
                if verdict in {"Qualified", "Uncertain"}:
                    objection_recovered[bucket] += 1

        attempt_verdicts = [item["verdict"] for item in attempts_for_row]
        had_prior_friction = any(item in {"Not Interested", "Uncertain"} for item in attempt_verdicts[:-1])
        if verdict == "Qualified" and (had_prior_friction or transcript):
            bucket = bucket_from_text(transcript, SAVED_BUCKETS, "Fence-Sitter Recovered to Session")
            saved_leads[bucket] += 1

        if transcript:
            analyzed_calls += 1
            for label, pattern in AGENT_PATTERNS.items():
                agent_totals[label] += count_pattern(pattern, transcript)

    avg_score = round(sum(qualified_scores) / len(qualified_scores), 1) if qualified_scores else 0
    day_labels = {day: f"Day {index + 1}" for index, day in enumerate(sorted(call_volume))}

    dashboard = {
        "funnel": {
            "totalCalls": int(funnel["totalCalls"]),
            "connected": int(funnel["connected"]),
            "didNotConnect": int(funnel["didNotConnect"]),
            "notInterested": int(funnel["notInterested"]),
            "uncertain": int(funnel["uncertain"]),
            "qualified": int(funnel["qualified"]),
        },
        "notInterestedReasons": counter_to_items(ni_reasons, limit=5),
        "uncertainReasons": counter_to_items(uncertain_reasons, limit=6),
        "avgQualifiedScore": avg_score,
        "agentIntelligenceComprehensive": [
            {"name": label, "value": int(agent_totals[label])} for label in AGENT_PATTERNS
        ],
        "agentIntelligencePerCall": [
            {
                "name": label,
                "value": round(agent_totals[label] / analyzed_calls, 1) if analyzed_calls else 0,
            }
            for label in AGENT_PATTERNS
        ],
        "callVolume": [
            {
                "name": day_labels.get(day, day),
                "qualified": int(counter["Qualified"]),
                "uncertain": int(counter["Uncertain"]),
                "notInterested": int(counter["Not Interested"]),
                "didNotConnect": int(counter["Did Not Connect"]),
            }
            for day, counter in sorted(call_volume.items())
        ],
        "objectionRecovery": [
            {
                "name": label,
                "value": round((objection_recovered[label] / objection_totals[label]) * 100)
                if objection_totals[label]
                else 0,
            }
            for label in OBJECTION_BUCKETS
        ],
        "savedLeadsImpact": [
            {"name": label, "value": int(saved_leads[label])} for label in SAVED_BUCKETS
        ],
    }
    llm_context = {
        "rawNotInterestedReasons": counter_to_items(ni_reasons, limit=30),
        "rawUncertainReasons": counter_to_items(uncertain_reasons, limit=30),
        "dashboard": dashboard,
    }
    return dashboard, llm_context


def counter_to_items(counter: Counter[str], limit: int) -> list[dict[str, Any]]:
    return [
        {"name": name, "value": int(value)}
        for name, value in sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:limit]
    ]


def extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Gemini response did not contain a JSON object")
    return json.loads(text[start : end + 1])


def ask_gemini(api_key: str, model: str, context: dict[str, Any]) -> dict[str, Any]:
    prompt = {
        "task": (
            "Return the same dashboard JSON schema. You may merge semantically similar "
            "reason labels into clearer business buckets, but preserve the numeric totals "
            "inside each list you rewrite. Do not invent new metrics. Return JSON only."
        ),
        "schemaKeys": list(context["dashboard"].keys()),
        "aggregateInput": context,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = json.dumps({"contents": [{"parts": [{"text": json.dumps(prompt, ensure_ascii=False)}]}]}).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=90) as response:
        data = json.loads(response.read().decode("utf-8"))
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return extract_json(text)


def validate_dashboard(data: dict[str, Any]) -> None:
    required = {
        "funnel",
        "notInterestedReasons",
        "uncertainReasons",
        "avgQualifiedScore",
        "agentIntelligenceComprehensive",
        "agentIntelligencePerCall",
        "callVolume",
        "objectionRecovery",
        "savedLeadsImpact",
    }
    missing = required - set(data)
    if missing:
        raise ValueError(f"Dashboard JSON missing keys: {sorted(missing)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate dashboard_data.json from a College Vidya CSV")
    parser.add_argument("csv_path", nargs="?", default=DEFAULT_CSV, help=f"CSV path (default: {DEFAULT_CSV})")
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help=f"Output JSON path (default: {DEFAULT_OUTPUT})")
    parser.add_argument("--api-key", default=os.environ.get("GEMINI_API_KEY", ""), help="Gemini API key")
    parser.add_argument("--model", default="gemini-2.0-flash", help="Gemini model name")
    parser.add_argument(
        "--llm-classify",
        action="store_true",
        help="Use Gemini per lead to classify into the exact dashboard buckets",
    )
    parser.add_argument(
        "--llm-output",
        default=LLM_ANALYSIS_OUTPUT,
        help=f"CSV cache for per-lead LLM results (default: {LLM_ANALYSIS_OUTPUT})",
    )
    parser.add_argument("--llm-batch-size", type=int, default=15, help="Rows per Gemini classification batch")
    parser.add_argument("--llm-limit", type=int, default=0, help="Optional row limit for LLM classification tests")
    parser.add_argument("--no-llm-resume", action="store_true", help="Ignore existing LLM result CSV")
    parser.add_argument("--skip-gemini", action="store_true", help="Use local deterministic analysis only")
    args = parser.parse_args()

    csv_path = Path(args.csv_path)
    output_path = Path(args.output)
    if not csv_path.exists():
        raise SystemExit(f"[ERROR] CSV not found: {csv_path}")

    rows = read_csv(csv_path)
    columns = list(rows[0].keys()) if rows else []
    attempts = discover_attempts(columns)
    llm_results: dict[int, dict[str, str]] = {}
    used_llm_classification = False
    if args.llm_classify and not args.skip_gemini:
        if not args.api_key:
            raise SystemExit("[ERROR] --llm-classify requires GEMINI_API_KEY or --api-key")
        try:
            llm_results = classify_rows_with_llm(
                rows=rows,
                attempts=attempts,
                api_key=args.api_key,
                model=args.model,
                output_path=Path(args.llm_output),
                batch_size=args.llm_batch_size,
                limit=args.llm_limit,
                resume=not args.no_llm_resume,
            )
            used_llm_classification = True
        except (urllib.error.URLError, urllib.error.HTTPError, KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"[WARN] Gemini classification failed, using local analysis: {exc}", file=sys.stderr)

    dashboard, llm_context = compute_dashboard(rows, attempts, llm_results)

    used_gemini = False
    if args.api_key and not args.skip_gemini and not args.llm_classify:
        try:
            gemini_dashboard = ask_gemini(args.api_key, args.model, llm_context)
            validate_dashboard(gemini_dashboard)
            dashboard = gemini_dashboard
            used_gemini = True
        except (urllib.error.URLError, urllib.error.HTTPError, KeyError, ValueError, json.JSONDecodeError) as exc:
            print(f"[WARN] Gemini refinement failed, using local analysis: {exc}", file=sys.stderr)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(dashboard, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    funnel = dashboard["funnel"]
    print(f"[OK] Read {len(rows):,} rows from {csv_path}")
    print(f"[OK] Attempts discovered: {', '.join(map(str, attempts)) or 'none'}")
    print(f"[OK] Gemini classification: {'used' if used_llm_classification else 'not used'}")
    print(f"[OK] Gemini refinement: {'used' if used_gemini else 'not used'}")
    print(f"[OK] Wrote {output_path}")
    print(
        "[SUMMARY] "
        f"total={funnel['totalCalls']:,}, connected={funnel['connected']:,}, "
        f"qualified={funnel['qualified']:,}, uncertain={funnel['uncertain']:,}, "
        f"notInterested={funnel['notInterested']:,}, didNotConnect={funnel['didNotConnect']:,}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
