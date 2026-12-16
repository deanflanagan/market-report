---
name: daily-market-options-brief
description: Refresh source-qualified market catalysts and generate the daily local market/options PDF from workspace data.
---

# Daily market & options brief

Use this skill when the user asks for the daily market/options view or wants the
daily brief refreshed.

## Workflow

1. Run the routine at 10:30 a.m. ET. Make sure TWS is already running with the
   API enabled on port 7496 and the current WSL gateway IP allowed. If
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
5. Confirm the scheduled collector has completed its
   market-open capture. Check `docker compose logs --tail 50 option-skew-hourly`
   and the latest timestamps in `data/skew_history.csv`,
   `data/watchlist_daily.csv`, `data/breadth_daily_summary.csv`, and
   `data/liquidity_stress_daily.csv`.
   A running container is not proof of a capture. If there is no successful
   options capture after TWS came online, run:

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
7. Regenerate option summaries and charts from raw chain data:

   ```sh
   docker compose run --rm --build --entrypoint python ibkr-connection-test \
     analytics.py --symbols NKE,CRM
   ```

   Include the same extra tickers collected in step 5; omit `--symbols` if
   there are none. Confirm it refreshed `data/skew_summary.csv`,
   `data/skew_daily_summary.csv`, and the option chart PNGs.
8. Generate the PDF:

   ```sh
   docker compose run --rm --build market-brief
   ```

   The command writes `data/daily_market_options_brief_YYYY-MM-DD.pdf`.
9. Validate that the command succeeded and the PDF exists, then summarize its
   path, data cutoff, catalyst source caveats, and any stale/missing feeds.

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

This skill handles the Gemini review and report workflow. The Compose report
service reads the local data directory; it does not log in to Gemini or connect
to TWS. The existing hourly collector owns TWS capture. Run the report only
after its latest capture has completed, or clearly label the report with the
older data cutoff.
