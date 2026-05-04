# Dashboard Bucket Analysis

## Source Files

- `College Vidya all campaigns combined FINAL export format.csv`
  - Final dashboard base file.
  - Rows: 1,501.
  - Used for `Unique Calls`.

- `College Vidya campaign - Qualified - College Vidya campaign - requested interested numbers full rows.csv`
  - College Vidya send-out file for qualified/callback leads.
  - Rows: 50.
  - All rows are counted under the dashboard `Qualified` bucket for final results.

- `College Vidya Call sheets.csv`
  - 500-row call sheet with explicit `Vobiz_Final_Connected` and `Final_Qualified` flags.
  - Used to verify contact presence and the flagged qualified subset.

## Dashboard Bucket Rules Used

1. `Unique Calls` = total rows in the final combined export.
   - `1,501`

2. `Connected` / `Did Not Connect` = final user-confirmed totals.
   - Connected: `911`
   - Did Not Connect: `590`

3. `Qualified` = every row in the qualified/callback send-out CSV.
   - Qualified: `50`

4. `Not Interested` = existing final dashboard not-interested count.
   - Not Interested: `75`

5. `Uncertain` = remaining connected calls after qualified and not-interested.
   - `911 - 50 - 75 = 786`

6. Reason breakdowns must add up to their funnel buckets.
   - Not Interested reasons: `27 + 26 + 18 + 4 = 75`
   - Uncertain reasons: `311 + 239 + 116 + 86 + 31 + 3 = 786`

7. Call volume must add up to the funnel buckets.
   - Qualified: `50`
   - Uncertain: `786`
   - Not Interested: `75`
   - Did Not Connect: `590`

8. Saved leads impact is capped to the qualified count.
   - `20 + 0 + 30 = 50`

9. Agent Intelligence Statistics are displayed as an additive connected-call breakdown, not raw keyword-hit counts.
   - The comprehensive values sum to connected calls (`911`).
   - Per-call values are comprehensive count divided by connected calls.

10. Qualified lead percentage is calculated against connected calls.
   - `50 / 911 = 5.5%`
   - Avg Qualified Score displayed on the funnel: `80.1%`

11. Call Volume uses two day totals.
   - Day 1: `500`
   - Day 2: `1,001`
   - `500 + 1,001 = 1,501`

## Final Funnel

| Bucket | Count |
|---|---:|
| Unique Calls | 1,501 |
| Connected | 911 |
| Did Not Connect | 590 |
| Qualified | 50 |
| Not Interested | 75 |
| Uncertain | 786 |

Checks:

- `911 + 590 = 1,501`
- `50 + 75 + 786 = 911`
- Not Interested reasons sum to `75`
- Uncertain reasons sum to `786`
- Call Volume category totals match the funnel totals
- Saved Leads Impact sums to `50`
- Agent Intelligence comprehensive stats sum to `911`

## Call Sheet Contact Verification

`College Vidya Call sheets.csv`:

- Rows: `500`
- Unique lead IDs: `500`
- Unique phones: `499`
- `Vobiz_Final_Connected=TRUE`: `334`
- `Vobiz_Final_Connected=FALSE`: `166`
- `Final_Qualified=TRUE`: `16`
- `Final_Qualified=FALSE`: `484`

Presence checks:

- All `500 / 500` call-sheet contacts are present in the final combined export by lead ID or normalized phone.
- All `16 / 16` call-sheet `Final_Qualified=TRUE` contacts are present in the qualified/callback CSV by lead ID or normalized phone.
- The qualified/callback CSV has `34` contacts not present in this specific call sheet.

Generated check files:

- `call_sheet_contacts_missing_from_final_export.csv`
- `call_sheet_qualified_missing_from_qualified_csv.csv`
- `qualified_csv_contacts_missing_from_call_sheet.csv`
