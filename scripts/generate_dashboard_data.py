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
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any


DEFAULT_CSV = "College Vidya all campaigns combined FINAL export format.csv"
DEFAULT_OUTPUT = "public/dashboard_data.json"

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
        match = re.match(r"Attempt_(\d+)_Analytics_", column)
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
        verdict = classify_verdict(
            row.get(prefix + "verdict", ""),
            row.get(prefix + "call_quality", ""),
            row.get(prefix + "key_discoveries.uncertain_tag", ""),
            row.get(prefix + "key_discoveries.not_interested_tag", ""),
        )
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
        )
        if has_any_data:
            parsed.append({"attempt": attempt, "verdict": verdict, "timestamp": timestamp, "prefix": prefix})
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


def latest_timestamp(attempt_rows: list[dict[str, Any]]) -> datetime | None:
    timestamps = [item["timestamp"] for item in attempt_rows if item["timestamp"]]
    return max(timestamps) if timestamps else None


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


def compute_dashboard(rows: list[dict[str, str]], attempts: list[int]) -> tuple[dict[str, Any], dict[str, Any]]:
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

    for row in rows:
        attempts_for_row = row_attempts(row, attempts)
        verdict = final_verdict(attempts_for_row, row)
        timestamp = latest_timestamp(attempts_for_row)
        transcript = nonempty(row.get("Transcript"))
        reason = reason_for(row, verdict, attempts_for_row)

        funnel["totalCalls"] += 1
        if verdict == "Qualified":
            funnel["qualified"] += 1
            score = confidence_score(row, attempts_for_row)
            if score is not None:
                qualified_scores.append(score)
        elif verdict == "Not Interested":
            funnel["notInterested"] += 1
            if reason:
                ni_reasons[reason] += 1
        elif verdict == "Uncertain":
            funnel["uncertain"] += 1
            if reason:
                uncertain_reasons[reason] += 1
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
                "name": day,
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
    parser.add_argument("--skip-gemini", action="store_true", help="Use local deterministic analysis only")
    args = parser.parse_args()

    csv_path = Path(args.csv_path)
    output_path = Path(args.output)
    if not csv_path.exists():
        raise SystemExit(f"[ERROR] CSV not found: {csv_path}")

    rows = read_csv(csv_path)
    columns = list(rows[0].keys()) if rows else []
    attempts = discover_attempts(columns)
    dashboard, llm_context = compute_dashboard(rows, attempts)

    used_gemini = False
    if args.api_key and not args.skip_gemini:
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
