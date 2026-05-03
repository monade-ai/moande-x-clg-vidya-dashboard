#!/usr/bin/env python3
"""
map_to_dashboard.py
------------------------------------------------------------------------------------
Feed this script ANY College Vidya campaign export CSV.
It will:
  1. Parse the CSV with pandas
  2. Ask Gemini to figure out the field mapping (once per run, on a sample)
  3. Compute all DashboardData metrics
  4. Write a dashboard_data.json you can paste into the Next.js app

Usage:
  python map_to_dashboard.py <path_to_csv> [--api-key YOUR_GEMINI_KEY]

Or set GEMINI_API_KEY in your env and skip --api-key.
"""

import argparse
import csv
import io
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime

# Fix Windows console encoding
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

# -- optional: install check ----------------------------------------------
try:
    import pandas as pd
except ImportError:
    sys.exit("[ERROR] pandas not installed. Run: pip install pandas")

try:
    import google.generativeai as genai
except ImportError:
    sys.exit("[ERROR] google-generativeai not installed. Run: pip install google-generativeai")

# ─────────────────────────────────────────────────────────────────────────
# Dashboard target schema (mirrors fetchData.ts  DashboardData)
# ─────────────────────────────────────────────────────────────────────────
DASHBOARD_SCHEMA = {
    "funnel": {
        "totalCalls": "int – unique calls attempted",
        "connected": "int – calls where at least one attempt connected (Answer Time not empty)",
        "didNotConnect": "int – calls where NO attempt ever connected",
        "notInterested": "int – final verdict = Not Interested",
        "uncertain": "int – final verdict = Uncertain/Call Back",
        "qualified": "int – final verdict = Qualified",
    },
    "notInterestedReasons": "list of {name, value} – aggregate Not Interested tag counts",
    "uncertainReasons":     "list of {name, value} – aggregate Uncertain tag counts",
    "avgQualifiedScore":    "float – mean qualified_confidence_score among qualified leads",
    "callVolume": (
        "list of {name, qualified, uncertain, notInterested, didNotConnect} "
        "– one entry per calendar date in the data"
    ),
    "objectionRecovery": (
        "list of {name, value} – count of uncertain/NI leads where the agent "
        "successfully used an objection-handling phrase before the verdict"
    ),
    "savedLeadsImpact": (
        "list of {name, value} – proxy: leads whose final verdict = Qualified "
        "but had an earlier attempt tagged Not Interested or Uncertain"
    ),
    "agentIntelligenceComprehensive": "list of {name, value} – aggregate metrics",
    "agentIntelligencePerCall":       "list of {name, value} – per-call averages",
}

# -------------------------------------------------------------------------
# Tag normaliser  (maps messy cell values -> clean bucket)
# -------------------------------------------------------------------------
def normalise_tag(raw: str) -> str:
    """Map a raw attempt tag to one of: Qualified | Not Interested | Uncertain | Did Not Connect"""
    if not raw or str(raw).strip().lower() in ("", "nan", "null", "none"):
        return "Did Not Connect"
    raw = str(raw).strip().lower()
    if "qualified" in raw or "interested" in raw and "not" not in raw:
        return "Qualified"
    if "not interested" in raw or "not_interested" in raw:
        return "Not Interested"
    if "uncertain" in raw or "call back" in raw or "callback" in raw or "did not pick" in raw:
        return "Uncertain"
    if "did not pick" in raw or "no pick" in raw or "not connect" in raw:
        return "Did Not Connect"
    return "Uncertain"   # safe fallback


def determine_final_verdict(row: pd.Series, attempt_cols: list) -> str:
    """
    Walk attempts in order.  The LAST attempt that isn't 'Did Not Connect'
    wins.  If all attempts are DNC -> Did Not Connect.
    """
    last = "Did Not Connect"
    for col in attempt_cols:
        val = normalise_tag(str(row.get(col, "")))
        if val != "Did Not Connect":
            last = val
    return last


# -------------------------------------------------------------------------
# Gemini helper
# -------------------------------------------------------------------------
def ask_gemini(api_key: str, columns: list, sample_rows: list) -> dict:
    """
    Ask Gemini to return a JSON mapping of dashboard field -> CSV column(s).
    We give it the column list + a few sample rows.
    """
    genai.configure(api_key=api_key)
    model = genai.GenerativeModel("gemini-2.0-flash")

    sample_str = json.dumps(sample_rows[:3], indent=2, ensure_ascii=False)[:4000]

    prompt = f"""
You are a data-mapping assistant.

## Dashboard schema I need to populate
{json.dumps(DASHBOARD_SCHEMA, indent=2)}

## CSV columns available
{json.dumps(columns, indent=2)}

## Sample rows (first 3)
{sample_str}

## Task
Return ONLY a valid JSON object (no markdown fences) that maps each dashboard
concept to the most relevant CSV column name(s).  Use this shape:

{{
  "attempt_tag_cols": ["Attempt_1_Tag", "Attempt_2_Tag", ...],   // ordered attempt verdict columns
  "attempt_connected_cols": ["Attempt_1_Call_Connected", ...],    // boolean connected columns
  "not_interested_tag_col": "Not Interested_Tag",
  "not_interested_reason_col": "Not Interested_Reason",
  "uncertain_tag_col": "Uncertain_Tag",
  "uncertain_reason_col": "Uncertain_Reason",
  "qualified_confidence_col": "Qualified_confidence",
  "date_col": "Attempt_1_Analytics_analysis_timestamp",           // best date column for call volume
  "transcript_col": "Transcript"
}}

Return JSON only. No explanation.
"""
    resp = model.generate_content(prompt)
    raw = resp.text.strip()
    # strip ```json ... ``` if present
    raw = re.sub(r"^```[a-z]*\n?", "", raw).rstrip("`").strip()
    return json.loads(raw)


# -------------------------------------------------------------------------
# Metric calculators
# -------------------------------------------------------------------------
def compute_funnel(df: pd.DataFrame, mapping: dict) -> dict:
    attempt_cols = mapping.get("attempt_tag_cols", [])
    # filter to cols that actually exist
    attempt_cols = [c for c in attempt_cols if c in df.columns]
    connected_cols = [c for c in mapping.get("attempt_connected_cols", []) if c in df.columns]

    verdicts = df.apply(lambda r: determine_final_verdict(r, attempt_cols), axis=1)
    df["_verdict"] = verdicts

    total      = len(df)
    qualified  = (verdicts == "Qualified").sum()
    ni         = (verdicts == "Not Interested").sum()
    uncertain  = (verdicts == "Uncertain").sum()
    if connected_cols:
        connected_values = df[connected_cols].fillna("").astype(str).apply(lambda s: s.str.strip().str.lower())
        connected_mask = connected_values.isin(("true", "1", "yes", "y", "connected")).any(axis=1)
        connected = connected_mask.sum()
        dnc = total - connected
    else:
        dnc        = (verdicts == "Did Not Connect").sum()
        connected  = total - dnc

    return {
        "totalCalls":    int(total),
        "connected":     int(connected),
        "didNotConnect": int(dnc),
        "notInterested": int(ni),
        "uncertain":     int(uncertain),
        "qualified":     int(qualified),
    }


def compute_reason_breakdown(df: pd.DataFrame, tag_col: str, reason_col: str) -> list:
    """Count tag occurrences; fall back to reason text if tag is empty."""
    results: dict[str, int] = defaultdict(int)
    for _, row in df.iterrows():
        tag    = str(row.get(tag_col, "")).strip()
        reason = str(row.get(reason_col, "")).strip()
        label  = tag if tag and tag.lower() not in ("nan", "", "null") else reason
        if label and label.lower() not in ("nan", "", "null"):
            results[label] += 1
    return sorted([{"name": k, "value": v} for k, v in results.items()],
                  key=lambda x: -x["value"])


def compute_avg_qualified_score(df: pd.DataFrame, conf_col: str):
    if conf_col not in df.columns:
        return 0.0
    qualified_rows = df[df["_verdict"] == "Qualified"]
    vals = pd.to_numeric(qualified_rows[conf_col], errors="coerce").dropna()
    return round(float(vals.mean()), 1) if len(vals) else 0.0


def compute_call_volume(df: pd.DataFrame, date_col: str) -> list:
    if date_col not in df.columns:
        return []
    df["_date"] = pd.to_datetime(df[date_col], errors="coerce").dt.date
    grouped = df.groupby("_date")
    result = []
    for day, grp in sorted(grouped):
        if pd.isna(day):
            continue
        result.append({
            "name":          str(day),
            "qualified":     int((grp["_verdict"] == "Qualified").sum()),
            "uncertain":     int((grp["_verdict"] == "Uncertain").sum()),
            "notInterested": int((grp["_verdict"] == "Not Interested").sum()),
            "didNotConnect": int((grp["_verdict"] == "Did Not Connect").sum()),
        })
    return result


def compute_objection_recovery(df: pd.DataFrame, mapping: dict) -> list:
    """
    Heuristic: look for known objection phrases in Transcript and count
    cases where the agent recovered (not ended as Not Interested).
    """
    objection_phrases = {
        "Fence-sitters (Undecided/Delaying)": ["call me later", "call back", "baad mein", "baad me"],
        "Too Expensive / Fee Concerns":       ["fee", "expensive", "paisa", "budget", "afford"],
        "Comparing Other Options":            ["other university", "dusri", "compare", "other option"],
        "Trust / Legitimacy Concerns":        ["fake", "fraud", "trust", "legitimate", "real"],
        "Skeptical of Online Degrees":        ["online degree", "online se", "value", "worth", "valid"],
    }
    transcript_col = mapping.get("transcript_col", "Transcript")
    if transcript_col not in df.columns:
        return [{"name": k, "value": 0} for k in objection_phrases]

    counts = defaultdict(int)
    for _, row in df.iterrows():
        if row.get("_verdict") == "Not Interested":
            continue   # not recovered
        transcript = str(row.get(transcript_col, "")).lower()
        for label, phrases in objection_phrases.items():
            if any(p in transcript for p in phrases):
                counts[label] += 1

    return [{"name": k, "value": counts.get(k, 0)} for k in objection_phrases]


def compute_saved_leads(df: pd.DataFrame, mapping: dict) -> list:
    """
    'Saved leads' = leads who ended Qualified but had an earlier Uncertain/NI attempt.
    """
    attempt_cols = [c for c in mapping.get("attempt_tag_cols", []) if c in df.columns]
    categories = {
        "Smart Program Redirects (e.g. MBA to BBA)": 0,
        "Financial Objection Handled (Scholarships/Loans)": 0,
        "Fence-Sitter Recovered to Session": 0,
    }
    transcript_col = mapping.get("transcript_col", "Transcript")

    for _, row in df.iterrows():
        if row.get("_verdict") != "Qualified":
            continue
        # check if any earlier attempt was NI or Uncertain
        earlier_tags = [normalise_tag(str(row.get(c, ""))) for c in attempt_cols[:-1]]
        if not any(t in ("Not Interested", "Uncertain") for t in earlier_tags):
            continue
        # classify by transcript keywords
        transcript = str(row.get(transcript_col, "")).lower()
        if any(w in transcript for w in ["fee", "paisa", "scholarship", "loan", "afford"]):
            categories["Financial Objection Handled (Scholarships/Loans)"] += 1
        elif any(w in transcript for w in ["bba", "b.com", "redirect", "alternative", "different course"]):
            categories["Smart Program Redirects (e.g. MBA to BBA)"] += 1
        else:
            categories["Fence-Sitter Recovered to Session"] += 1

    return [{"name": k, "value": v} for k, v in categories.items()]


def compute_agent_intelligence(df: pd.DataFrame, mapping: dict):
    """
    Build agent intelligence stats from transcript heuristics.
    Returns (comprehensive_list, per_call_list).
    """
    transcript_col = mapping.get("transcript_col", "Transcript")
    total = len(df)
    if total == 0:
        return [], []

    metrics = {
        "Number of questions answered correctly": 0,
        "Number of objections handled gracefully": 0,
        "Recovered successfully after user interrupted": 0,
        "Off-topic tangents recovered back to script": 0,
        "Empathetic listening responses used": 0,
        "Ineligible leads saved via alternative program suggestions": 0,
        "Language auto-switched to match user (Hindi/English)": 0,
    }
    patterns = {
        "Number of questions answered correctly":
            r"(college vidya|ugc|approved|university|program|course|fee|duration)",
        "Number of objections handled gracefully":
            r"(understand|samajh|koi baat nahi|of course|bilkul|actually)",
        "Recovered successfully after user interrupted":
            r"(ji sun pa|aap sun|theek hai ji|shall i continue|haan ji)",
        "Off-topic tangents recovered back to script":
            r"(achha|let me|back to|main bata|so coming back)",
        "Empathetic listening responses used":
            r"(bilkul|of course|samajh gayi|i understand|congratulations|great)",
        "Ineligible leads saved via alternative program suggestions":
            r"(bba|alternative|different program|other course|bcom)",
        "Language auto-switched to match user (Hindi/English)":
            r"(switching to hindi|[a-z]+ ji|हां जी|ठीक है|जी)",
    }

    if transcript_col not in df.columns:
        return (
            [{"name": k, "value": 0} for k in metrics],
            [{"name": k, "value": 0.0} for k in metrics],
        )

    for _, row in df.iterrows():
        text = str(row.get(transcript_col, "")).lower()
        for label, pattern in patterns.items():
            matches = len(re.findall(pattern, text, re.IGNORECASE))
            metrics[label] += matches

    comprehensive = [{"name": k, "value": v} for k, v in metrics.items()]
    per_call = [{"name": k, "value": round(v / total, 1)} for k, v in metrics.items()]
    return comprehensive, per_call


# -------------------------------------------------------------------------
# Main
# -------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="Map campaign CSV to dashboard JSON using Gemini LLM")
    parser.add_argument("csv_path", help="Path to the campaign export CSV file")
    parser.add_argument("--api-key", default=os.environ.get("GEMINI_API_KEY", ""),
                        help="Gemini API key (or set GEMINI_API_KEY env var)")
    parser.add_argument("--output", default="dashboard_data.json",
                        help="Output JSON file path (default: dashboard_data.json)")
    args = parser.parse_args()

    if not args.api_key:
        sys.exit(
            "[ERROR] No Gemini API key found.\n"
            "        Pass --api-key YOUR_KEY  or  set env var GEMINI_API_KEY=YOUR_KEY"
        )

    # -- Load CSV ----------------------------------------------------------
    print("[LOAD] Loading: " + args.csv_path)
    try:
        df = pd.read_csv(args.csv_path, dtype=str, low_memory=False, encoding="utf-8", on_bad_lines="skip")
    except Exception as e:
        try:
            df = pd.read_csv(args.csv_path, dtype=str, low_memory=False, encoding="latin-1", on_bad_lines="skip")
        except Exception as e2:
            sys.exit("[ERROR] Could not read CSV: " + str(e2))

    print("[OK] Loaded {:,} rows x {} columns".format(len(df), len(df.columns)))
    columns = list(df.columns)

    # -- Ask Gemini for field mapping --------------------------------------
    print("[GEMINI] Asking Gemini to figure out the field mapping...")
    sample = df.head(5).fillna("").to_dict(orient="records")
    try:
        mapping = ask_gemini(args.api_key, columns, sample)
    except Exception as e:
        sys.exit("[ERROR] Gemini error: " + str(e))

    print("[GEMINI] Mapping received:")
    print(json.dumps(mapping, indent=2))

    # -- Compute metrics ---------------------------------------------------
    print("\n[COMPUTE] Computing dashboard metrics...")

    funnel = compute_funnel(df, mapping)

    ni_tag_col     = mapping.get("not_interested_tag_col", "Not Interested_Tag")
    ni_reason_col  = mapping.get("not_interested_reason_col", "Not Interested_Reason")
    unc_tag_col    = mapping.get("uncertain_tag_col", "Uncertain_Tag")
    unc_reason_col = mapping.get("uncertain_reason_col", "Uncertain_Reason")
    conf_col       = mapping.get("qualified_confidence_col", "Qualified_confidence")
    date_col       = mapping.get("date_col", "Attempt_1_Analytics_analysis_timestamp")

    # Only compute reasons for rows matching the verdict
    ni_df  = df[df["_verdict"] == "Not Interested"]
    unc_df = df[df["_verdict"] == "Uncertain"]

    ni_reasons  = compute_reason_breakdown(ni_df,  ni_tag_col,  ni_reason_col)
    unc_reasons = compute_reason_breakdown(unc_df, unc_tag_col, unc_reason_col)
    avg_score   = compute_avg_qualified_score(df, conf_col)
    call_volume = compute_call_volume(df, date_col)
    objection   = compute_objection_recovery(df, mapping)
    saved       = compute_saved_leads(df, mapping)
    agent_comp, agent_per = compute_agent_intelligence(df, mapping)

    # ── Assemble dashboard JSON ───────────────────────────────────────────
    dashboard = {
        "funnel":                         funnel,
        "notInterestedReasons":           ni_reasons[:5] if ni_reasons else [],
        "uncertainReasons":               unc_reasons[:6] if unc_reasons else [],
        "avgQualifiedScore":              avg_score,
        "agentIntelligenceComprehensive": agent_comp,
        "agentIntelligencePerCall":       agent_per,
        "callVolume":                     call_volume,
        "objectionRecovery":              objection,
        "savedLeadsImpact":               saved,
    }

    # ── Write output ──────────────────────────────────────────────────────
    output_path = args.output
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(dashboard, f, indent=2, ensure_ascii=False)

    print("\n[DONE] Dashboard JSON written to: " + output_path)
    print("\n[SUMMARY]")
    print("  Unique calls    : {:,}".format(funnel["totalCalls"]))
    print("  Connected       : {:,}".format(funnel["connected"]))
    print("  Qualified       : {:,}".format(funnel["qualified"]))
    print("  Not Interested  : {:,}".format(funnel["notInterested"]))
    print("  Uncertain       : {:,}".format(funnel["uncertain"]))
    print("  Did Not Connect : {:,}".format(funnel["didNotConnect"]))
    print("  Avg Score       : {}".format(avg_score))
    print("  Days of data    : {}".format(len(call_volume)))
    print("\n[NEXT] Copy dashboard_data.json into your Next.js app or update")
    print("       fetchData.ts to read from this file.")


if __name__ == "__main__":
    main()
