---
name: daily-market-options-brief
description: Refresh source-qualified market catalysts and generate the daily local market/options PDF from workspace data.
---

# Daily market & options brief

Use this skill when the user asks for the daily market/options view or wants the
daily brief refreshed.

## Workflow

1. Start TWS before 9:45 a.m. ET. Ensure the API is enabled on port 7496 and
   the current WSL gateway IP is allowed. If
   Rancher/WSL networking changed, refresh `IBKR_HOST`:

   ```sh
   export IBKR_HOST="$(ip -4 route show default | awk '{print $3; exit}')"
   ```

2. Work from the workspace root `connection-test/`. The numeric market data and
   charts are local under `data/`; do not replace them with numbers copied from
   Gemini.
3. Review the current shared Gemini catalyst chats or the updated links the user
   provides. Treat their claims as leads. Verify event dates/timing against an
   authoritative source if one is available; otherwise mark them `unverified`.
   Do not turn unsourced chat claims into facts.
4. Update `data/catalysts.csv`. Keep one row per distinct event, retain the
   source URL/chat reference, and record:
   `event_date,ticker,sector,catalyst_type,timing,source,source_status,observed_at_utc,notes`.
   Use ISO `YYYY-MM-DD` dates and an ISO-8601 UTC observation timestamp.
   `source_status` is `verified` only when corroborated by an authoritative
   source; otherwise use `unverified`. Remove or correct obsolete event rows,
   but preserve still-upcoming events and their source references. If the chats
   contain no relevant updates, do not invent catalysts.
5. Check whether the scheduled watchlist collector ran at 9:45 a.m. ET and
   whether the hourly options capture completed after TWS came online. Check
   `docker compose logs --tail 50 option-skew-hourly watchlist-daily` and the
   latest timestamps in `data/skew_history.csv`,
   `data/watchlist_daily.csv`, `data/breadth_daily_summary.csv`, and
   `data/liquidity_stress_daily.csv`.
   A running container is not proof of a capture. If the 9:45 watchlist run
   was missed, the report-time refresh below will retry it. If there is no
   successful options capture after TWS came online, run:

   ```sh
   docker compose run --rm --build --entrypoint python ibkr-connection-test \
     option_quote_collector.py --once
   ```

6. If upcoming catalyst tickers are not among the scheduled option symbols
   (`QQQ,SPY,AVGO,SOXX,FCX,NTR`), collect their chains after the open. Use the
   symbols from `data/catalysts.csv`, omitting symbols already freshly captured:

   ```sh
   docker compose run --rm --build --entrypoint python ibkr-connection-test \
     option_quote_collector.py --once --symbols NKE,CRM
   ```

   Replace the example tickers with the actual extras. Do not run this step if
   there are none. Warn the user if TWS is unavailable or the chain has no
   usable quotes; never represent model-only values as live markets.
7. Generate the PDF at 10:30 a.m. ET:

   ```sh
   docker compose run --rm --build market-brief
   ```

   This refreshes the 140-name watchlist/breadth data from TWS, updates option
   analytics (including extra symbols captured that day), and generates the
   PDF. If running premarket or without TWS, skip only the live refresh:

   ```sh
   docker compose run --rm --build market-brief --skip-watchlist-refresh
   ```

   The default workflow stops if the live watchlist refresh fails. Use
   historical-only mode only when the older local cutoff is acceptable; the
   PDF shows its actual data dates and capture statuses.
8. Validate that the command succeeded and the PDF exists, then summarize its
   path, data cutoff, catalyst source caveats, and any stale/missing feeds.

The scheduled watchlist collector runs at 9:45 a.m. ET for an early health
check and again at 3:45 p.m. ET for end-of-day data. The report-time refresh is
an additional capture, not a replacement for either scheduled run.

## Interpretation guardrails

- The report is decision support, not an order or personalized sizing advice.
- Never infer option prices from model values when bid/ask quotes are absent.
- Do not propose exact strikes from stale, delayed, or illiquid quotes.
- Conditional examples must state a trigger, invalidation, and maximum risk;
  prefer defined-risk structures and avoid naked short options.
- Do not claim a probability or historical event move unless the source and
  calculation are available in the local inputs.
- If no catalyst rows are present, say so plainly and leave the section empty.

## Data collection boundary

This skill handles Gemini review and local report preparation. Compose does not
log in to Gemini; it connects to TWS for the report-time watchlist refresh, and
the hourly service captures option chains. If TWS is unavailable, the normal
report command fails explicitly. Use historical-only mode only when the older
local cutoff is acceptable.
