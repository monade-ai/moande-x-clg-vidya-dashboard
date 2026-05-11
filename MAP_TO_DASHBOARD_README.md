# Generate Dashboard Data

Use `scripts/generate_dashboard_data.py` to turn the College Vidya campaign CSV
into `public/dashboard_data.json`, which the Next.js dashboard now loads before
falling back to dummy data.

## Run

```powershell
npm run generate:data
```

That defaults to:

```powershell
python scripts\generate_dashboard_data.py "20260508 combined attempted only from 11 exports.csv" --output public\dashboard_data.json
```

To use Gemini as the per-lead LLM layer, set the key in your shell first:

```powershell
$env:GEMINI_API_KEY = "YOUR_GEMINI_KEY"
npm run generate:data:llm
```

The key is intentionally not stored in the repo. Gemini receives aggregate
reason counts and dashboard metrics during label cleanup. With
`generate:data:llm`, Gemini also receives compact per-lead fields needed to
classify each row into the dashboard buckets:

- `Qualified`
- `Not Interested`
- `Uncertain`
- `Did Not Connect`

Per-lead LLM results are cached in `gemini_dashboard_bucket_analysis.csv`, so
you can resume a long run without reprocessing completed rows.

## Output Shape

The generated JSON matches `DashboardData` in `src/utils/fetchData.ts`:

```json
{
  "funnel": {
    "totalCalls": 1350,
    "connected": 646,
    "didNotConnect": 704,
    "notInterested": 69,
    "uncertain": 415,
    "qualified": 162
  },
  "notInterestedReasons": [],
  "uncertainReasons": [],
  "avgQualifiedScore": 76.8,
  "agentIntelligenceComprehensive": [],
  "agentIntelligencePerCall": [],
  "callVolume": [],
  "objectionRecovery": [],
  "savedLeadsImpact": []
}
```

## Notes

- Funnel counts are based on the final meaningful attempt per lead.
- The 20260508 combined attempted sheet has attempt tags beyond the analytics
  columns, so those `Attempt_N_Tag` and `Attempt_N_Call_Connected` fields are
  included in both local and LLM classification.
- `Did Not Connect` is kept separate from `Uncertain` reason charts.
- Average qualified score uses `qualified_confidence_score`, not generic
  analysis confidence.
- `objectionRecovery` is a percentage because the dashboard renders it as a
  fixed 0-100 bar.
