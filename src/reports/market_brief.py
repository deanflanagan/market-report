import argparse
import csv
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from src.analytics.liquidity_dashboard import add_history_metrics
from src.analytics.signal_scanner import classify_signal


ROOT = Path(__file__).resolve().parent.parent.parent  # /app (from /app/src/reports/market_brief.py)
DATA_DIR = ROOT / "data"
ET = ZoneInfo("America/New_York")
CORE_SYMBOLS = ("SPY", "QQQ", "IWM", "SOXX", "AVGO", "FCX", "NTR")
CHARTS = (
    "liquidity_snapshot.png",
    "vol_breadth_tracker.png",
    "watchlist_liquidity_drain_snapshot.png",
    "skew_benchmarks.png",
    "standalone_skew.png",
    "term_structure.png",
    "skew_trends.png",
    "iv_percentile_heatmap.png",
    "volatility_cone.png",
)

NAVY = colors.HexColor("#142b47")
BLUE = colors.HexColor("#1f5f99")
PALE = colors.HexColor("#edf3f8")
MUTED = colors.HexColor("#566575")
BORDER = colors.HexColor("#b7c4d1")


def parse_date(value):
    try:
        return date.fromisoformat(value[:10])
    except (TypeError, ValueError):
        return None


def read_csv(path):
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as source:
        return list(csv.DictReader(source))


def latest_trade_date(rows, field="trade_date"):
    dated = [(parse_date(row.get(field)), row) for row in rows]
    valid = [(day, row) for day, row in dated if day is not None]
    if not valid:
        return None, []
    latest = max(day for day, _ in valid)
    return latest, [row for day, row in valid if day == latest]


def parse_timestamp(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def latest_capture(rows):
    parsed = []
    for row in rows:
        stamp = parse_timestamp(row.get("captured_at_utc"))
        if stamp:
            parsed.append((stamp, row))
    if not parsed:
        return None, []
    newest = max(stamp for stamp, _ in parsed)
    parsed.sort(key=lambda item: item[0])
    selected = []
    boundary = newest
    for stamp, row in reversed(parsed):
        if boundary - stamp > timedelta(minutes=2):
            break
        selected.append(row)
        boundary = stamp
    selected.reverse()
    return newest, selected


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def fmt(value, suffix="", digits=2):
    parsed = number(value)
    if parsed is None:
        return "—"
    formatted = f"{parsed:.{digits}f}"
    if suffix == "$":
        return f"${formatted}"
    return f"{formatted}{suffix}"


def pct(value, digits=1):
    parsed = number(value)
    if parsed is None:
        return "—"
    return f"{parsed:+.{digits}f}%"


def percent_value(value, digits=1):
    parsed = number(value)
    if parsed is None:
        return "—"
    return f"{parsed:.{digits}f}%"


def build_styles():
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="BriefTitle",
            parent=styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=22,
            leading=26,
            textColor=NAVY,
            alignment=TA_CENTER,
            spaceAfter=8,
        )
    )
    styles.add(
        ParagraphStyle(
            name="Section",
            parent=styles["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=14,
            leading=17,
            textColor=BLUE,
            spaceBefore=10,
            spaceAfter=5,
        )
    )
    styles.add(
        ParagraphStyle(
            name="Small",
            parent=styles["BodyText"],
            fontSize=8,
            leading=10,
            textColor=MUTED,
            spaceAfter=4,
        )
    )
    styles.add(
        ParagraphStyle(
            name="Cell",
            parent=styles["BodyText"],
            fontSize=8,
            leading=10,
            wordWrap="CJK",
            textColor=MUTED,
        )
    )
    styles.add(
        ParagraphStyle(
            name="CellSmall",
            parent=styles["Cell"],
            fontSize=7,
            leading=8,
        )
    )
    return styles


def paragraph_cell(text, style):
    safe = str(text if text not in (None, "") else "—")
    safe = safe.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return Paragraph(safe, style)


def make_table(rows, widths, styles, small=False):
    cell_style = styles["CellSmall" if small else "Cell"]
    table_rows = [
        [paragraph_cell(cell, cell_style) for cell in row]
        for row in rows
    ]
    table = Table(
        table_rows,
        colWidths=[width * inch for width in widths],
        repeatRows=1,
        hAlign="LEFT",
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#D4E8F7")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.35, BORDER),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PALE]),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    return table


def market_rows(data_dir, symbols=CORE_SYMBOLS):
    rows = read_csv(data_dir / "watchlist_daily.csv")
    add_history_metrics(rows)
    latest_day, daily = latest_trade_date(rows)
    by_symbol = {}
    for row in daily:
        by_symbol[row.get("symbol")] = row
    result = []
    for symbol in symbols:
        row = by_symbol.get(symbol)
        if not row:
            continue
        spot = number(row.get("spot"))
        sma_200 = number(row.get("sma_200"))
        distance_200d = (
            f"{(spot / sma_200 - 1) * 100:+.1f}%"
            if spot is not None and sma_200 is not None and sma_200 > 0
            else "—"
        )
        # Format IV rank/percentile with extrapolation note if applicable
        iv_display = "—"
        if number(row.get("iv_rank_1y")) is not None or number(row.get("iv_percentile_1y")) is not None:
            rank_str = fmt(row.get('iv_rank_1y'), digits=0)
            pctl_str = fmt(row.get('iv_percentile_1y'), digits=0)
            iv_display = f"{rank_str} / {pctl_str}"
            # Add extrapolation note if less than 252 days available
            history_days = number(row.get("iv_history_days"))
            if history_days is not None and history_days < 252:
                iv_display += f"*"  # Asterisk marks extrapolated
        
        result.append(
            [
                symbol,
                fmt(row.get("spot"), "$"),
                pct(row.get("daily_change_pct")),
                fmt(row.get("rsi_14"), digits=1),
                pct(row.get("distance_ma20_pct")),
                pct(row.get("distance_ma50_pct")),
                distance_200d,
                iv_display,
                row.get("liquidity_stress_flag") or "—",
            ]
        )
    return latest_day, result


def breadth_screen_rows(data_dir, report_day, limit=5):
    rows = read_csv(data_dir / "breadth_daily_members.csv")
    add_history_metrics(rows)
    eligible = [
        row
        for row in rows
        if (day := parse_date(row.get("trade_date"))) is not None and day <= report_day
    ]
    latest_day, daily = latest_trade_date(eligible)
    if not daily:
        return latest_day, [], 0, 0

    iv_rows = [row for row in daily if number(row.get("iv_rank_1y")) is not None]
    rsi_rows = [row for row in daily if number(row.get("rsi_14")) is not None]
    screens = (
        (
            "Highest 1Y IV rank",
            sorted(iv_rows, key=lambda row: number(row["iv_rank_1y"]), reverse=True),
            "iv_rank_1y",
        ),
        (
            "Lowest 1Y IV rank",
            sorted(iv_rows, key=lambda row: number(row["iv_rank_1y"])),
            "iv_rank_1y",
        ),
        (
            "Highest RSI-14",
            sorted(rsi_rows, key=lambda row: number(row["rsi_14"]), reverse=True),
            "rsi_14",
        ),
        (
            "Lowest RSI-14",
            sorted(rsi_rows, key=lambda row: number(row["rsi_14"])),
            "rsi_14",
        ),
    )
    result = []
    for label, candidates, field in screens:
        values = []
        for row in candidates[:limit]:
            value = fmt(row.get(field), digits=0)
            if field == "iv_rank_1y" and number(row.get("iv_percentile_1y")) is not None:
                value += f"/{fmt(row.get('iv_percentile_1y'), digits=0)}"
            values.append(f"{row.get('symbol')} ({value})")
        if values:
            result.append([label, ", ".join(values)])
    return latest_day, result, len(iv_rows), len(rsi_rows)


def breadth_rows(data_dir):
    rows = read_csv(data_dir / "breadth_daily_summary.csv")
    latest_day, daily = latest_trade_date(rows)
    if not daily:
        return latest_day, None
    row = daily[-1]
    return latest_day, [
        row.get("member_count") or "—",
        percent_value(row.get("pct_above_200dma")),
        row.get("above_200dma_coverage") or "—",
        percent_value(row.get("pct_near_1y_iv_high")),
        percent_value(row.get("pct_near_1y_iv_low")),
        row.get("status") or "—",
    ]


def liquidity_rows(data_dir):
    rows = read_csv(data_dir / "liquidity_stress_daily.csv")
    latest_day, daily = latest_trade_date(rows)
    if not daily:
        return latest_day, None
    row = daily[-1]
    return latest_day, [
        row.get("stress_signal_count") or "—",
        row.get("liquidity_stress_flag") or "—",
        row.get("credit_vs_equity_tone") or "—",
        row.get("rates_duration_tone") or "—",
        row.get("dollar_funding_tone") or "—",
        fmt(row.get("median_watchlist_spread_pct"), "%"),
    ]


def option_rows_from_rows(rows, report_day, symbols=CORE_SYMBOLS):
    by_symbol = {}
    for symbol in symbols:
        symbol_rows = [row for row in rows if row.get("symbol") == symbol]
        captured_at, snapshot = latest_capture(symbol_rows)
        if not captured_at:
            by_symbol[symbol] = [
                symbol,
                "—",
                "—",
                "—",
                "—",
                "—",
                "—",
                "—",
                "no local chain rows",
            ]
            continue
        underlyings = [number(row.get("underlying_price")) for row in snapshot]
        underlyings = [value for value in underlyings if value is not None]
        spot = underlyings[-1] if underlyings else None
        valid_expiries = sorted(
            {
                row.get("expiration")
                for row in snapshot
                if row.get("expiration")
                and (parse_date(row.get("expiration")) or date.min) >= report_day
            }
        )
        if not valid_expiries:
            by_symbol[symbol] = [
                symbol,
                fmt(spot, "$"),
                "—",
                "—",
                "—",
                "—",
                "—",
                captured_at.astimezone(ET).strftime("%b %d %H:%M"),
                "expired chain",
            ]
            continue

        expiry = valid_expiries[0]
        expiry_rows = [row for row in snapshot if row.get("expiration") == expiry]
        strikes = sorted(
            {
                number(row.get("strike"))
                for row in expiry_rows
                if number(row.get("strike")) is not None
            }
        )
        if not strikes or spot is None:
            by_symbol[symbol] = [
                symbol,
                fmt(spot, "$"),
                expiry,
                "—",
                "—",
                "—",
                "—",
                captured_at.astimezone(ET).strftime("%b %d %H:%M"),
                "incomplete chain",
            ]
            continue
        strike = min(strikes, key=lambda value: abs(value - spot))
        atm = [row for row in expiry_rows if number(row.get("strike")) == strike]
        ivs = [
            number(row.get("quote_implied_volatility"))
            or number(row.get("model_implied_volatility"))
            for row in atm
        ]
        ivs = [value for value in ivs if value is not None]
        atm_iv = sum(ivs) / len(ivs) if ivs else None

        option_mids = {}
        for row in atm:
            bid = number(row.get("bid"))
            ask = number(row.get("ask"))
            if bid is not None and ask is not None and ask >= bid:
                option_mids[row.get("right")] = (bid + ask) / 2
        straddle = (
            option_mids["C"] + option_mids["P"]
            if "C" in option_mids and "P" in option_mids
            else None
        )
        implied_move = (
            f"{straddle / spot * 100:.1f}%"
            if straddle is not None and spot
            else "—"
        )
        quote_count = sum(
            1 for row in expiry_rows
            if number(row.get("bid")) is not None and number(row.get("ask")) is not None
        )
        market_data_types = {
            row.get("market_data_type") for row in atm if row.get("market_data_type")
        }
        data_type_labels = {
            "1": "live",
            "2": "frozen",
            "3": "delayed",
            "4": "delayed/frozen",
        }
        if straddle is not None and len(market_data_types) == 1:
            data_type = next(iter(market_data_types))
            quote_note = f"{data_type_labels.get(data_type, 'unknown')} ATM pair"
        elif straddle is not None:
            quote_note = "ATM pair; data type unknown"
        else:
            quote_note = (
                f"ATM unquoted; {quote_count} contracts quoted"
                if quote_count
                else "ATM unquoted; no quotes"
            )
            if len(market_data_types) == 1:
                data_type = next(iter(market_data_types))
                label = data_type_labels.get(data_type)
                if label:
                    quote_note += f" ({label} feed)"
        age_days = (report_day - captured_at.astimezone(ET).date()).days
        if age_days > 0:
            quote_note += f"; {age_days}d old"
        by_symbol[symbol] = [
            symbol,
            fmt(spot, "$"),
            expiry,
            fmt(strike, "$"),
            f"{atm_iv * 100:.1f}%" if atm_iv is not None else "—",
            fmt(straddle, "$"),
            implied_move,
            captured_at.astimezone(ET).strftime("%b %d %H:%M"),
            quote_note,
        ]
    return [by_symbol[symbol] for symbol in symbols if symbol in by_symbol]


def option_activity_rows(rows, limit=10):
    data_type_labels = {
        "1": "live",
        "2": "frozen",
        "3": "delayed",
        "4": "delayed/frozen",
    }
    activity = []
    for symbol in sorted({row.get("symbol", "").strip().upper() for row in rows}):
        symbol_rows = [row for row in rows if row.get("symbol", "").strip().upper() == symbol]
        captured_at, snapshot = latest_capture(symbol_rows)
        if not captured_at:
            continue
        for row in snapshot:
            volume = number(row.get("volume"))
            if volume is None or volume <= 0:
                continue
            open_interest = number(row.get("open_interest"))
            volume_to_oi = (
                volume / open_interest
                if open_interest is not None and open_interest > 0
                else None
            )
            market_data_type = row.get("market_data_type", "")
            activity.append(
                (
                    volume,
                    [
                        symbol,
                        row.get("expiration") or "—",
                        fmt(row.get("strike"), "$"),
                        row.get("right") or "—",
                        f"{volume:,.0f}",
                        fmt(open_interest, digits=0),
                        f"{volume_to_oi:.2f}x" if volume_to_oi is not None else "—",
                        data_type_labels.get(market_data_type, "unknown"),
                        captured_at.astimezone(ET).strftime("%b %d %H:%M"),
                    ],
                )
            )
    activity.sort(key=lambda item: item[0], reverse=True)
    return [row for _, row in activity[:limit]]


def upcoming_catalysts(data_dir, report_day):
    rows = read_csv(data_dir / "catalysts.csv")
    result = []
    for row in rows:
        event_day = parse_date(row.get("event_date"))
        if event_day is None or event_day < report_day:
            continue
        result.append((event_day, row))
    result.sort(key=lambda pair: (pair[0], pair[1].get("ticker", "")))
    return [
        [
            day.isoformat(),
            row.get("ticker") or row.get("asset") or "—",
            row.get("sector") or "—",
            row.get("catalyst_type") or "—",
            row.get("timing") or "—",
            row.get("source_status") or "unverified",
            row.get("source") or "—",
            row.get("notes") or "—",
        ]
        for day, row in result
    ]


def data_status(data_dir, report_day):
    sources = (
        ("watchlist_daily.csv", "watchlist_daily.csv"),
        ("breadth_daily_summary.csv", "breadth_daily_summary.csv"),
        ("liquidity_stress_daily.csv", "liquidity_stress_daily.csv"),
        ("skew_history.csv", "skew_history.csv"),
        ("catalysts.csv", "catalysts.csv"),
    )
    status = []
    for label, filename in sources:
        path = data_dir / filename
        if not path.exists():
            status.append(f"{label}: missing")
            continue
        rows = read_csv(path)
        if filename == "skew_history.csv":
            latest, _ = latest_capture(rows)
            latest_day = latest.astimezone(ET).date() if latest else None
        elif filename == "catalysts.csv":
            status.append(f"{label}: {len(rows)} rows; event dates remain source-qualified")
            continue
        else:
            latest_day, latest_rows = latest_trade_date(rows)
        if latest_day is None:
            status.append(f"{label}: no dated rows")
        else:
            age = (report_day - latest_day).days
            suffix = "current date" if age == 0 else f"{age} calendar day(s) old"
            detail = ""
            if filename == "watchlist_daily.csv":
                captures = [
                    stamp
                    for row in latest_rows
                    if (stamp := parse_timestamp(row.get("captured_at_utc"))) is not None
                ]
                capture_text = (
                    f"; captured {max(captures).astimezone(ET):%H:%M} ET"
                    if captures
                    else ""
                )
                counts = {}
                for row in latest_rows:
                    state = row.get("status") or "unknown"
                    counts[state] = counts.get(state, 0) + 1
                detail = "; " + ", ".join(
                    f"{count} {state}" for state, count in sorted(counts.items())
                ) + capture_text
            status.append(f"{label}: latest {latest_day.isoformat()} ({suffix}){detail}")
    return status


def draw_page(canvas, doc):
    canvas.saveState()
    width, height = letter
    canvas.setFillColor(NAVY)
    canvas.rect(0, height - 0.34 * inch, width, 0.34 * inch, fill=1, stroke=0)
    canvas.setFillColor(colors.white)
    canvas.setFont("Helvetica-Bold", 8)
    canvas.drawString(0.55 * inch, height - 0.22 * inch, "DAILY MARKET & OPTIONS BRIEF")
    canvas.setStrokeColor(BORDER)
    canvas.line(0.55 * inch, 0.48 * inch, width - 0.55 * inch, 0.48 * inch)
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 7)
    canvas.drawString(
        0.55 * inch,
        0.32 * inch,
        "Decision support only | Verify live prices, event dates, and contract liquidity",
    )
    canvas.drawRightString(width - 0.55 * inch, 0.32 * inch, str(doc.page))
    canvas.restoreState()


def signal_scorecard_rows(data_dir, symbols=None):
    """
    Build signal scorecard: Symbol | IV Rank | Term Slope | Put Skew | Signal | Favorable Setups
    Returns list of table rows.
    """
    daily_summary = read_csv(data_dir / "skew_daily_summary.csv")
    if not daily_summary:
        return []
    
    # Filter to 35 DTE, latest trade date, latest capture
    latest_date = max(
        (parse_date(r.get("trade_date")) for r in daily_summary if parse_date(r.get("trade_date"))),
        default=None,
    )
    if not latest_date:
        return []
    
    latest_rows = [r for r in daily_summary if parse_date(r.get("trade_date")) == latest_date]
    latest_35dte = [
        r for r in latest_rows 
        if r.get("tenor_bucket") == "35DTE"
    ]
    
    if not latest_35dte:
        return []
    
    rows_by_symbol = {}
    for row in latest_35dte:
        symbol = row.get("symbol", "").upper()
        if symbol not in rows_by_symbol:
            rows_by_symbol[symbol] = row
    
    # Determine which symbols to show
    target_symbols = symbols or tuple(sorted(rows_by_symbol.keys()))
    
    scorecard = [["Symbol", "IV Rank", "Term Slope", "Put Skew %ile", "Signal", "Favorable Setups"]]
    
    for symbol in target_symbols:
        if symbol not in rows_by_symbol:
            # Mark as no data
            scorecard.append([
                symbol,
                "NO DATA",
                "",
                "",
                "",
                "Collect 60 days of history"
            ])
            continue
        
        row = rows_by_symbol[symbol]
        
        # Get metrics
        iv_rank = number(row.get("iv_rank_60d"))
        iv_rank_days = row.get("iv_rank_60d_days_available")
        term_slope = number(row.get("term_slope_atm_iv_pts"))
        put_skew_pct = number(row.get("put_skew_percentile_60d"))
        put_skew_days = row.get("put_skew_60d_days_available")
        call_skew_pct = number(row.get("call_skew_percentile_60d"))
        vrp = number(row.get("vrp_pts"))
        
        # Format IV Rank with red flag if insufficient
        if iv_rank is None:
            iv_rank_str = f"RED: {iv_rank_days or 0}d (need 60)"
            iv_rank_color = colors.red
        else:
            iv_rank_str = f"{iv_rank:.0f}%"
            iv_rank_color = None
        
        # Format Term Slope
        term_slope_str = f"{term_slope:+.1f}pts" if term_slope is not None else "—"
        
        # Format Put Skew with red flag if insufficient
        if put_skew_pct is None:
            put_skew_str = f"RED: {put_skew_days or 0}d"
            put_skew_color = colors.red
        else:
            put_skew_str = f"{put_skew_pct:.0f}%"
            put_skew_color = None
        
        # Classify signal
        signal_label, setups, notes = classify_signal(
            iv_rank, term_slope, put_skew_pct, call_skew_pct, vrp
        )
        
        setups_str = ", ".join(setups[:2]) if setups else "(none)"
        
        scorecard.append([
            symbol,
            iv_rank_str,
            term_slope_str,
            put_skew_str,
            signal_label,
            setups_str,
        ])
    
    return scorecard[1:]  # Return without header


def build_report(data_dir, output, report_day=None):
    report_day = report_day or datetime.now(ET).date()
    styles = build_styles()
    catalyst_source_rows = read_csv(data_dir / "catalysts.csv")
    option_source_rows = read_csv(data_dir / "skew_history.csv")
    option_symbols_today = set()
    for row in option_source_rows:
        stamp = parse_timestamp(row.get("captured_at_utc"))
        symbol = row.get("symbol", "").strip().upper()
        if stamp and symbol and stamp.astimezone(ET).date() == report_day:
            option_symbols_today.add(symbol)
    
    # Liquidity basket symbols
    LIQUIDITY_TICKERS = ("IWM", "HYG", "LQD", "TLT", "UUP")
    
    symbols = tuple(
        dict.fromkeys(
            [
                *CORE_SYMBOLS,
                *LIQUIDITY_TICKERS,
                *(
                    row.get("ticker", "").strip().upper()
                    for row in catalyst_source_rows
                    if row.get("ticker", "").strip()
                ),
                *sorted(option_symbols_today),
            ]
        )
    )
    story = [
        Spacer(1, 12),
        Paragraph(f"Market view | {report_day:%A, %B %d, %Y}", styles["BriefTitle"]),
        Paragraph(
            "Local CSV snapshot, option positioning, and source-qualified catalysts",
            styles["Small"],
        ),
        Spacer(1, 8),
    ]

    latest_day, markets = market_rows(data_dir, symbols=symbols)
    story.append(Paragraph("Market and technical snapshot", styles["Section"]))
    if markets:
        story.append(
            make_table(
                [[
                    "Asset",
                    "Spot",
                    "Day",
                    "RSI-14",
                    "vs 20D",
                    "vs 50D",
                    "vs 200D",
                    "IV Rank/Pctl",
                    "Stress",
                ], *markets],
                [0.55, 0.62, 0.5, 0.48, 0.55, 0.55, 0.62, 0.85, 0.68],
                styles,
            )
        )
        watch_rows = read_csv(data_dir / "watchlist_daily.csv")
        capture_stamps = [
            stamp
            for row in watch_rows
            if row.get("trade_date") == (latest_day.isoformat() if latest_day else "")
            and (stamp := parse_timestamp(row.get("captured_at_utc"))) is not None
        ]
        capture_text = (
            f"; captured {max(capture_stamps).astimezone(ET):%H:%M} ET"
            if capture_stamps
            else ""
        )
        story.append(
            Paragraph(
                f"Watchlist snapshot date: {latest_day or 'not available'}{capture_text}. "
                "RSI-14 uses Wilder smoothing; IV Rank/Percentile use 252 daily observations. "
                "An asterisk (*) next to IV Rank indicates extrapolation from available history—"
                "full calculation will be available when 252 days are recorded. "
                "Metrics are descriptive, not signals by themselves.",
                styles["Small"],
            )
        )
    else:
        story.append(Paragraph("No dated watchlist rows were available.", styles["Small"]))

    latest_breadth, breadth = breadth_rows(data_dir)
    story.append(Paragraph("Breadth and liquidity context", styles["Section"]))
    if breadth:
        story.append(
            make_table(
                [[
                    "Breadth date",
                    "Members",
                    ">200D",
                    "Coverage",
                    "Near IV H",
                    "Near IV L",
                    "Status",
                ], [str(latest_breadth), *breadth]],
                [0.85, 0.55, 0.65, 0.65, 0.65, 0.65, 0.72],
                styles,
                small=True,
            )
        )
    else:
        story.append(Paragraph("No dated breadth summary is available.", styles["Small"]))

    # Add liquidity tickers section
    liquidity_symbols = ("IWM", "HYG", "LQD", "TLT", "UUP")
    liquidity_day, liquidity_data = market_rows(data_dir, symbols=liquidity_symbols)
    story.append(Paragraph("Liquidity basket context", styles["Section"]))
    if liquidity_data:
        story.append(
            make_table(
                [
                    [
                        "Asset",
                        "Spot",
                        "Day",
                        "RSI-14",
                        "vs 20D",
                        "vs 50D",
                        "vs 200D",
                        "IV Rank/Pctl",
                        "Stress",
                    ],
                    *liquidity_data
                ],
                [0.55, 0.62, 0.5, 0.48, 0.55, 0.55, 0.62, 0.85, 0.68],
                styles,
            )
        )
    else:
        story.append(Paragraph("No liquidity basket data available.", styles["Small"]))

    screen_day, screens, iv_coverage, rsi_coverage = breadth_screen_rows(data_dir, report_day)
    story.append(Paragraph("Breadth-universe technical and volatility screens", styles["Section"]))
    if screens:
        story.append(
            make_table(
                [["Screen", f"Top names (IV rank/percentile or RSI-14)"], *screens],
                [1.65, 5.7],
                styles,
                small=True,
            )
        )
        total_members = sum(
            row.get("trade_date") == (screen_day.isoformat() if screen_day else "")
            and row.get("basket", "breadth") == "breadth"
            for row in read_csv(data_dir / "breadth_daily_members.csv")
        )
        story.append(
            Paragraph(
                f"Screen date: {screen_day or 'not available'}; valid 1Y IV ranks "
                f"{iv_coverage}/{total_members}, valid RSI-14 values {rsi_coverage}/{total_members}. "
                "A screen is a shortlist for review, not a directional recommendation.",
                styles["Small"],
            )
        )
    else:
        story.append(Paragraph("No valid breadth-universe screen metrics are available.", styles["Small"]))

    latest_liquidity, liquidity = liquidity_rows(data_dir)
    if liquidity:
        story.append(Spacer(1, 4))
        story.append(
            make_table(
                [[
                    "Liquidity date",
                    "Signals",
                    "Composite",
                    "Credit/equity",
                    "Rates",
                    "Dollar",
                    "Med spread",
                ], [str(latest_liquidity), *liquidity]],
                [0.85, 0.48, 0.65, 0.8, 0.55, 0.55, 0.75],
                styles,
                small=True,
            )
        )
    story.append(
        Paragraph(
            "The liquidity composite is a thresholded market-price/volatility/spread proxy, "
            "not a direct measure of Treasury or Federal Reserve flows.",
            styles["Small"],
        )
    )

    # Add signal scorecard section
    story.append(Paragraph("Options signals & favorable setups", styles["Section"]))
    scorecard = signal_scorecard_rows(data_dir, symbols=symbols)
    if scorecard:
        story.append(
            make_table(
                [["Symbol", "IV Rank", "Term Slope", "Put Skew %ile", "Signal", "Favorable Setups"],
                 *scorecard],
                [0.65, 0.65, 0.75, 0.75, 0.9, 1.5],
                styles,
                small=True,
            )
        )
        story.append(
            Paragraph(
                "Red flags indicate insufficient history (< 60 trading days). "
                "IV Rank shows percentile vs 60-day history (0=lowest, 100=highest). "
                "Term Slope = IV35 - IV70 (positive = contango). "
                "Put Skew %ile shows downside tail hedging relative expense. "
                "Signal classification uses IV regime, term structure, skew extremity, and realized-vs-implied vol.",
                styles["Small"],
            )
        )
    else:
        story.append(Paragraph("No options signal data available yet. Collect 60 days of history.", styles["Small"]))

    story.append(Paragraph("Options positioning and quote quality", styles["Section"]))
    options = option_rows_from_rows(option_source_rows, report_day, symbols=symbols)
    if options:
        story.append(
            make_table(
                [[
                    "Asset",
                    "Spot",
                    "Exp",
                    "K",
                    "ATM IV",
                    "Straddle",
                    "Move¹",
                    "Time ET",
                    "Quote status",
                ], *options],
                [0.5, 0.6, 0.66, 0.55, 0.54, 0.7, 0.52, 0.88, 1.35],
                styles,
                small=True,
            )
        )
    else:
        story.append(Paragraph("No option-chain rows were available.", styles["Small"]))
    story.append(
        Paragraph(
            "ATM IV prefers quoted IV and falls back to the model IV. Straddle mid is shown "
            "only when the nearest-ATM call and put both have bid/ask quotes; Move is that "
            "straddle divided by spot. Stale/model-only values are "
            "context, not executable prices. Check skew_daily_summary.csv charts and raw "
            "quotes before inferring positioning.",
            styles["Small"],
        )
    )

    story.append(Paragraph("Options activity (not signed flow)", styles["Section"]))
    activity = option_activity_rows(option_source_rows)
    if activity:
        story.append(
            make_table(
                [[
                    "Ticker",
                    "Exp",
                    "Strike",
                    "Right",
                    "Volume",
                    "OI",
                    "Vol/OI",
                    "Feed",
                    "Captured ET",
                ], *activity],
                [0.55, 0.72, 0.6, 0.42, 0.65, 0.6, 0.62, 0.75, 0.9],
                styles,
                small=True,
            )
        )
        story.append(
            Paragraph(
                "Volume is cumulative session contract volume from the latest local capture. "
                "Volume/OI is an activity comparison only; neither metric identifies trade "
                "direction, opening versus closing, or trader type.",
                styles["Small"],
            )
        )
    else:
        story.append(
            Paragraph(
                "No usable contract-level option volume was captured. Missing volume is not zero.",
                styles["Small"],
            )
        )

    story.append(Paragraph("Upcoming catalysts", styles["Section"]))
    catalysts = upcoming_catalysts(data_dir, report_day)
    if catalysts:
        story.append(
            make_table(
                [[
                    "Date",
                    "Ticker",
                    "Sector",
                    "Catalyst",
                    "Timing",
                    "Status",
                    "Source",
                    "Notes",
                ], *catalysts],
                [0.58, 0.48, 0.62, 0.88, 0.48, 0.62, 0.82, 0.9],
                styles,
                small=True,
            )
        )
    else:
        story.append(
            Paragraph(
                "No upcoming catalyst rows found in data/catalysts.csv. Refresh the shared "
                "Gemini reports and record relevant events with their source/status before "
                "using this section.",
                styles["Small"],
            )
        )

    story.append(
        KeepTogether(
            [
                Paragraph("Conditional decision framework", styles["Section"]),
                Paragraph(
                    "Before considering a directional setup, compare the live price with its "
                    "20/50/200-day context and confirm whether market breadth and "
                    "credit/rates/dollar proxies agree. For volatility trades, compare a fresh "
                    "ATM implied move with independently checked realized moves and inspect "
                    "spreads/open interest. If the trigger is absent, data is stale, or risk "
                    "cannot be capped, the default is to wait. This report does not emit orders, "
                    "position sizes, or guaranteed probabilities.",
                    styles["BodyText"],
                ),
            ]
        )
    )
    story.append(Spacer(1, 8))
    story.append(Paragraph("Data freshness and caveats", styles["Section"]))
    for line in data_status(data_dir, report_day):
        story.append(Paragraph(f"• {line}", styles["Small"]))
    story.append(
        Paragraph(
            "Catalyst timing comes from data/catalysts.csv and should remain labeled "
            "verified or unverified. Missing values are intentionally shown as dashes, "
            "not interpreted as zero.",
            styles["Small"],
        )
    )

    available_charts = [
        data_dir / filename for filename in CHARTS if (data_dir / filename).exists()
    ]
    if available_charts:
        story.append(PageBreak())
        story.append(Paragraph("Chart appendix", styles["Section"]))
        for index, chart_path in enumerate(available_charts):
            if index and index % 2 == 0:
                story.append(PageBreak())
            story.append(Paragraph(chart_path.stem.replace("_", " ").title(), styles["Small"]))
            image = Image(str(chart_path))
            max_width, max_height = 7.25 * inch, 4.35 * inch
            scale = min(max_width / image.imageWidth, max_height / image.imageHeight, 1)
            image.drawWidth = image.imageWidth * scale
            image.drawHeight = image.imageHeight * scale
            story.extend([image, Spacer(1, 8)])

    output.parent.mkdir(parents=True, exist_ok=True)
    document = SimpleDocTemplate(
        str(output),
        pagesize=letter,
        rightMargin=0.55 * inch,
        leftMargin=0.55 * inch,
        topMargin=0.52 * inch,
        bottomMargin=0.62 * inch,
        title=f"Daily Market and Options Brief {report_day.isoformat()}",
        author="Local market data workflow",
    )
    document.build(story, onFirstPage=draw_page, onLaterPages=draw_page)
    return output


def parse_args():
    parser = argparse.ArgumentParser(
        description="Build a daily PDF brief from local CSVs, charts, and catalysts."
    )
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        help="report date in YYYY-MM-DD format (defaults to today's New York date)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DATA_DIR,
        help="directory containing local CSV and chart inputs",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="PDF output path (defaults to data/daily_market_options_brief_DATE.pdf)",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    report_day = args.date or datetime.now(ET).date()
    output = args.output or args.data_dir / f"daily_market_options_brief_{report_day:%Y-%m-%d}.pdf"
    try:
        result = build_report(args.data_dir, output, report_day)
    except (OSError, csv.Error, ValueError) as exc:
        print(f"Report generation failed: {exc}", file=sys.stderr)
        return 1
    print(f"Report written to {result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
