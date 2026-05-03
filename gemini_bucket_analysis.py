#!/usr/bin/env python3
"""
Run Gemini over a College Vidya call CSV and classify each row into dashboard buckets.

Outputs:
  - gemini_bucket_analysis_result.csv: one row per input row with Gemini bucket/reason/evidence
  - gemini_bucket_summary.json: aggregate bucket counts and reasoning notes

Usage:
  python gemini_bucket_analysis.py "College Vidya Call sheets.csv"

Set GEMINI_API_KEY in the environment. The key is not written to disk.
"""

import argparse
import io
import json
import os
import re
import sys
import time
from collections import Counter

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

try:
    import pandas as pd
except ImportError:
    sys.exit("[ERROR] pandas not installed. Run: pip install pandas")

try:
    import google.generativeai as genai
except ImportError:
    sys.exit("[ERROR] google-generativeai not installed. Run: pip install google-generativeai")


BUCKETS = ("qualified", "not_interested", "uncertain", "did_not_connect")


def clean_text(value: str, limit: int = 1000) -> str:
    text = str(value or "").replace("\r", " ").strip()
    text = re.sub(r"\s+", " ", text)
    return text[:limit]


def is_truthy(value: str) -> bool:
    return str(value or "").strip().lower() in {"true", "1", "yes", "y", "connected", "qualified"}


def compact_row(row: pd.Series) -> dict:
    """Keep only fields useful for LLM classification."""
    return {
        "row_index": int(row.name),
        "lead_id": str(row.get("Unique Lead ID (yours)", "")).strip(),
        "lead_name": str(row.get("Lead Name", "")).strip(),
        "phone": str(row.get("Phone Number", "")).strip(),
        "vobiz_final_connected": str(row.get("Vobiz_Final_Connected", "")).strip(),
        "final_qualified_flag": str(row.get("Final_Qualified", "")).strip(),
        "attempt_1_tag": str(row.get("Attempt_1_Tag", "")).strip(),
        "attempt_1_connected": str(row.get("Attempt_1_Call_Connected", "")).strip(),
        "attempt_2_tag": str(row.get("Attempt_2_Tag", "")).strip(),
        "attempt_2_connected": str(row.get("Attempt_2_Call_Connected", "")).strip(),
        "qualified_confidence": str(row.get("Qualified_confidence", "")).strip(),
        "attempt_1_summary": clean_text(row.get("Attempt_1_Analytics_summary", ""), 350),
        "attempt_1_verdict": str(row.get("Attempt_1_Analytics_verdict", "")).strip(),
        "attempt_1_use_case": str(row.get("Attempt_1_Analytics_use_case", "")).strip(),
        "attempt_1_not_interested_tag": str(row.get("Attempt_1_Analytics_key_discoveries.not_interested_tag", "")).strip(),
        "attempt_1_not_interested_reason": str(row.get("Attempt_1_Analytics_key_discoveries.not_interested_reason", "")).strip(),
        "attempt_1_uncertain_tag": str(row.get("Attempt_1_Analytics_key_discoveries.uncertain_tag", "")).strip(),
        "attempt_1_uncertain_reason": str(row.get("Attempt_1_Analytics_key_discoveries.uncertain_reason", "")).strip(),
        "attempt_2_summary": clean_text(row.get("Attempt_2_Analytics_summary", ""), 350),
        "attempt_2_verdict": str(row.get("Attempt_2_Analytics_verdict", "")).strip(),
        "attempt_2_use_case": str(row.get("Attempt_2_Analytics_use_case", "")).strip(),
        "attempt_2_not_interested_tag": str(row.get("Attempt_2_Analytics_key_discoveries.not_interested_tag", "")).strip(),
        "attempt_2_not_interested_reason": str(row.get("Attempt_2_Analytics_key_discoveries.not_interested_reason", "")).strip(),
        "attempt_2_uncertain_tag": str(row.get("Attempt_2_Analytics_key_discoveries.uncertain_tag", "")).strip(),
        "attempt_2_uncertain_reason": str(row.get("Attempt_2_Analytics_key_discoveries.uncertain_reason", "")).strip(),
        "transcript_excerpt": clean_text(row.get("Transcript", ""), 1000),
    }


def extract_json(text: str):
    raw = str(text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    match = re.search(r"\[[\s\S]*\]", raw)
    if match:
        raw = match.group(0)
    return json.loads(raw)


def classify_batch(model, batch: list[dict], max_retries: int = 3) -> list[dict]:
    prompt = f"""
You are auditing outbound College Vidya call rows for a dashboard.

Classify EACH row into exactly one bucket:
- qualified: the lead is interested enough for College Vidya follow-up, a counselling/session/callback was booked, or the row is explicitly marked Final_Qualified/Qualified.
- not_interested: the lead clearly declined, asked not to be contacted, said no requirement, already enrolled/has solution, or rejected the offer.
- uncertain: the call connected but did not reach a clear qualified or not_interested outcome; includes callback without enough qualification, busy, language issue, disconnected mid-conversation, unclear intent, voicemail/no-response after connection.
- did_not_connect: no real conversation happened because the call did not connect, was not picked up, or all attempts are non-connected.

Use transcript and Gemini analytics summaries as evidence. Prefer the latest attempt when attempts conflict.
Return ONLY a JSON array with one object per input row:
[
  {{
    "row_index": 0,
    "lead_id": "...",
    "bucket": "qualified|not_interested|uncertain|did_not_connect",
    "confidence": 0-100,
    "reason": "short reason",
    "evidence": "short quote or field evidence",
    "reason_bucket": "short normalized reason label"
  }}
]

Rows:
{json.dumps(batch, ensure_ascii=False)}
"""
    last_error = None
    for attempt in range(max_retries):
        try:
            response = model.generate_content(prompt)
            parsed = extract_json(response.text)
            if not isinstance(parsed, list):
                raise ValueError("Gemini response was not a list")
            by_index = {int(item["row_index"]): item for item in parsed}
            results = []
            for row in batch:
                item = by_index.get(int(row["row_index"]))
                if not item:
                    raise ValueError(f"Missing row_index {row['row_index']} in Gemini response")
                bucket = str(item.get("bucket", "")).strip().lower()
                if bucket not in BUCKETS:
                    raise ValueError(f"Invalid bucket {bucket!r}")
                results.append(item)
            return results
        except Exception as exc:
            last_error = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Gemini batch failed after retries: {last_error}")


def main():
    parser = argparse.ArgumentParser(description="Classify dashboard buckets with Gemini")
    parser.add_argument("csv_path")
    parser.add_argument("--output-csv", default="gemini_bucket_analysis_result.csv")
    parser.add_argument("--summary-json", default="gemini_bucket_summary.json")
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--limit", type=int, default=0, help="Optional row limit for testing")
    parser.add_argument("--model", default="gemini-2.0-flash")
    parser.add_argument("--api-key", default=os.environ.get("GEMINI_API_KEY", ""))
    parser.add_argument("--resume", action="store_true", help="Resume from an existing output CSV")
    args = parser.parse_args()

    if not args.api_key:
        sys.exit("[ERROR] No GEMINI_API_KEY found. Set env var or pass --api-key.")

    df = pd.read_csv(args.csv_path, dtype=str, low_memory=False).fillna("")
    if args.limit:
        df = df.head(args.limit).copy()

    genai.configure(api_key=args.api_key)
    model = genai.GenerativeModel(args.model)

    completed_results = []
    completed_indices = set()
    if args.resume and os.path.exists(args.output_csv):
        existing = pd.read_csv(args.output_csv, dtype=str, low_memory=False).fillna("")
        required = {"row_index", "bucket", "confidence", "reason", "evidence", "reason_bucket"}
        if required.issubset(existing.columns):
            completed_indices = {int(x) for x in existing["row_index"].astype(int).tolist()}
            completed_results = existing[
                ["row_index", "lead_id", "bucket", "confidence", "reason", "evidence", "reason_bucket"]
            ].to_dict(orient="records")
            print(f"[RESUME] Loaded {len(completed_results)} completed rows from {args.output_csv}")

    rows = [compact_row(row) for _, row in df.iterrows() if int(row.name) not in completed_indices]
    all_results = []
    total_batches = (len(rows) + args.batch_size - 1) // args.batch_size
    for start in range(0, len(rows), args.batch_size):
        batch_num = start // args.batch_size + 1
        batch = rows[start:start + args.batch_size]
        print(f"[GEMINI] Batch {batch_num}/{total_batches}: rows {start + 1}-{start + len(batch)}")
        all_results.extend(classify_batch(model, batch))
        partial_results = completed_results + all_results
        partial_df = pd.DataFrame(partial_results)
        partial_merged = df.reset_index().rename(columns={"index": "row_index"}).merge(
            partial_df,
            on="row_index",
            how="inner",
            suffixes=("", "_gemini"),
        )
        partial_merged.to_csv(args.output_csv, index=False, encoding="utf-8")

    result_df = pd.DataFrame(completed_results + all_results)
    merged = df.reset_index().rename(columns={"index": "row_index"}).merge(
        result_df,
        on="row_index",
        how="left",
        suffixes=("", "_gemini"),
    )
    merged.to_csv(args.output_csv, index=False, encoding="utf-8")

    counts = Counter(result_df["bucket"])
    connected = len(result_df) - counts.get("did_not_connect", 0)
    summary = {
        "source_csv": args.csv_path,
        "model": args.model,
        "rows_analyzed": len(result_df),
        "funnel": {
            "totalCalls": len(result_df),
            "connected": connected,
            "didNotConnect": counts.get("did_not_connect", 0),
            "notInterested": counts.get("not_interested", 0),
            "uncertain": counts.get("uncertain", 0),
            "qualified": counts.get("qualified", 0),
        },
        "reasonBuckets": {
            bucket: Counter(result_df[result_df["bucket"] == bucket]["reason_bucket"]).most_common()
            for bucket in BUCKETS
        },
    }

    with open(args.summary_json, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(json.dumps(summary["funnel"], indent=2))
    print(f"[DONE] Wrote {args.output_csv} and {args.summary_json}")


if __name__ == "__main__":
    main()
