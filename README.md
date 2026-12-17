# Daily market & options brief

## Morning run (10:30 a.m. ET)

1. Start TWS and enable its API on port `7496`. Confirm the WSL gateway IP is
   reachable from WSL. After Rancher/WSL networking changes, refresh the TWS
   host value in this shell:

   ```sh
   export IBKR_HOST="$(ip -4 route show default | awk '{print $3; exit}')"
   ```

2. Confirm the scheduled collectors are up and have captured after the open:

   ```sh
   docker compose ps
   docker compose logs --tail 50 option-skew-hourly watchlist-daily
   ```

   This Compose project pins the TWS clients to stable Docker addresses:
   `172.23.0.2` (daily watchlist), `172.23.0.4` (hourly options), and
   `172.23.0.5` (one-shot collector). Add these client addresses to TWS API
   Trusted IPs. The TWS destination (`IBKR_HOST`) is separate from these
   client addresses.

   A running container is not proof of a successful capture. Check for a
   completed options capture after TWS came online. If the scheduled run missed
   TWS, take a one-shot core snapshot:

   ```sh
   docker compose run --rm --build --entrypoint python ibkr-connection-test \
     option_quote_collector.py --once
   ```

   If they are stopped or using an old gateway IP, start/recreate them:

   ```sh
   docker compose --profile skew-hourly --profile watchlist-daily \
     up -d --build --force-recreate option-skew-hourly watchlist-daily
   ```

3. In Copilot, invoke the workspace skill
   [daily-market-options-brief](.github/skills/daily-market-options-brief/SKILL.md).
   It reviews the shared Gemini catalyst chats, updates
   [`data/catalysts.csv`](data/catalysts.csv), checks data freshness, and
   identifies catalyst tickers needing an extra options capture. Gemini access
   stays in Copilot; Compose only processes local files. Keep events marked
   `unverified` unless confirmed against an authoritative source.

4. For catalyst tickers outside the scheduled option set
   (`QQQ,SPY,AVGO,SOXX,FCX,NTR`), capture their chains after TWS is available,
   then include those symbols in analytics:

   ```sh
   docker compose run --rm --build --entrypoint python ibkr-connection-test \
     option_quote_collector.py --once --symbols NKE,CRM
   docker compose run --rm --build --entrypoint python ibkr-connection-test \
     analytics.py --symbols NKE,CRM
   ```

   Replace the example symbols with the current extras. If there are no extras,
   just refresh analytics:

   ```sh
   docker compose run --rm --build --entrypoint python ibkr-connection-test analytics.py
   ```

5. Generate the PDF:

   ```sh
   docker compose run --rm --build market-brief
   ```

   Output: `data/daily_market_options_brief_YYYY-MM-DD.pdf`. Check the report’s
   freshness and quote-quality notes before relying on any figures. Model-only
   prices are not executable quotes; the report does not place orders or give
   position sizes. The daily watchlist/breadth snapshot is normally from the
   previous close; options can be from the current morning capture.

## Local data and tests

Collectors and reports use `data/` for local CSVs, charts, catalysts, and PDFs.
That directory is git-ignored; keep source history and generated reports local.
The hourly options collector and 3:45 p.m. ET daily watchlist collector run as
Compose services when enabled:

```sh
docker compose --profile skew-hourly --profile watchlist-daily \
  up -d option-skew-hourly watchlist-daily
```

Run the test suite with:

```sh
docker compose run --rm --build --entrypoint python ibkr-connection-test \
  -m unittest discover -s tests -v
```
