from flask import Flask, request, jsonify, render_template
from decimal import Decimal
import requests
import time

app = Flask(__name__)

COINGECKO_BASE = "https://api.coingecko.com/api/v3"

# ---- COINGECKO HELPERS ----

def cg_get(path, params=None):
    """
    Small helper for CoinGecko GET calls.
    If you later get 429 errors, you can add your API key here.
    """
    url = f"{COINGECKO_BASE}{path}"
    resp = requests.get(url, params=params, timeout=20)
    resp.raise_for_status()
    return resp.json()


def search_coin_id(query: str) -> dict | None:
    """
    Use /search to find a coin by name or symbol.
    Returns {id, name, symbol} or None if not found.
    """
    if not query:
        return None
    data = cg_get("/search", params={"query": query})
    coins = data.get("coins", [])
    if not coins:
        return None

    # Just take the first match. You could add smarter logic here (e.g. exact symbol first).
    first = coins[0]
    return {
        "id": first["id"],
        "name": first["name"],
        "symbol": first["symbol"],
    }


def get_market_overview(coin_id: str) -> dict:
    """
    Get market cap, price, 24h global volume for the given coin ID using /coins/markets.
    """
    data = cg_get(
        "/coins/markets",
        params={
            "vs_currency": "usd",
            "ids": coin_id,
            "per_page": 1,
            "page": 1,
        },
    )
    if not data:
        raise ValueError("No market data for coin")

    c = data[0]
    return {
        "current_price": Decimal(str(c.get("current_price", 0))),
        "market_cap": Decimal(str(c.get("market_cap", 0))),
        "volume_24h_global": Decimal(str(c.get("total_volume", 0))),
    }


def get_top5_exchange_volume(coin_id: str) -> tuple[Decimal, list]:
    """
    Use /coins/{id}/tickers to find top 5 exchanges by converted_volume.usd
    Returns (top5_total_volume_usd, [ {exchange, volume_usd}, ... ])
    """
    data = cg_get(
        f"/coins/{coin_id}/tickers",
        params={
            "include_exchange_logo": "false",
            "order": "volume_desc",
            "page": 1,
        },
    )
    tickers = data.get("tickers", []) or []

    volume_by_exch: dict[str, Decimal] = {}

    for t in tickers:
        market = t.get("market") or {}
        exch_name = market.get("name") or "Unknown"

        converted_vol = t.get("converted_volume") or {}
        vol_usd = converted_vol.get("usd") or 0

        try:
            vol = Decimal(str(vol_usd))
        except Exception:
            continue

        volume_by_exch[exch_name] = volume_by_exch.get(exch_name, Decimal("0")) + vol

    # Sort exchanges by volume desc and take top 5
    top_items = sorted(
        volume_by_exch.items(),
        key=lambda kv: kv[1],
        reverse=True,
    )[:5]

    top5_list = [
        {"exchange": name, "volume_usd": float(vol)}
        for name, vol in top_items
    ]
    top5_total = sum((vol for _, vol in top_items), Decimal("0"))

    return top5_total, top5_list


def get_avg_daily_volume(coin_id: str, days: int = 30) -> Decimal:
    """
    Use /coins/{id}/market_chart to get historical total volume and
    compute average daily 24h volume over `days`.
    """
    data = cg_get(
        f"/coins/{coin_id}/market_chart",
        params={
            "vs_currency": "usd",
            "days": days,
        },
    )
    total_vols = data.get("total_volumes", []) or []  # list of [timestamp_ms, volume]

    if not total_vols:
        return Decimal("0")

    vols = [Decimal(str(v[1])) for v in total_vols]
    avg = sum(vols) / Decimal(len(vols))
    return avg


def get_price_history_1day(coin_id: str) -> list:
    """
    Use /coins/{id}/market_chart?days=1 to get 1-day price history (5 min granularity).
    Returns list of [timestamp_ms, price]
    """
    data = cg_get(
        f"/coins/{coin_id}/market_chart",
        params={
            "vs_currency": "usd",
            "days": 1,
        },
    )
    return data.get("prices", []) or []


def find_price_at_or_before(prices: list, target_ts_ms: int) -> float | None:
    """
    Given a list of [timestamp_ms, price] sorted by time (as returned by CoinGecko),
    find the price at or before target_ts_ms (using the closest earlier point).
    """
    candidate = None
    for ts, p in prices:
        if ts <= target_ts_ms:
            candidate = float(p)
        else:
            break
    return candidate


def compute_relative_changes_vs_btc(alt_id: str) -> list:
    """
    Returns a list of dicts:
      [
        {
          "horizon": "15m",
          "alt_change_pct": float,
          "btc_change_pct": float,
          "relative_pct": float (alt - btc)
        },
        ...
      ]
    """
    alt_prices = get_price_history_1day(alt_id)
    btc_prices = get_price_history_1day("bitcoin")

    if not alt_prices or not btc_prices:
        return []

    alt_now_ts, alt_now_price = alt_prices[-1]
    btc_now_ts, btc_now_price = btc_prices[-1]

    # Just use alt_now_ts as "now" reference
    now_ms = alt_now_ts

    horizons = [
        ("15m", 15 * 60 * 1000),
        ("1h", 60 * 60 * 1000),
        ("4h", 4 * 60 * 60 * 1000),
        ("12h", 12 * 60 * 60 * 1000),
        ("1d", 24 * 60 * 60 * 1000),
    ]

    results = []
    for label, delta_ms in horizons:
        target_ts = now_ms - delta_ms

        alt_past = find_price_at_or_before(alt_prices, target_ts)
        btc_past = find_price_at_or_before(btc_prices, target_ts)

        if alt_past is None or btc_past is None:
            # Not enough history
            continue

        alt_ret = (float(alt_now_price) / alt_past - 1.0) * 100.0
        btc_ret = (float(btc_now_price) / btc_past - 1.0) * 100.0
        rel = alt_ret - btc_ret

        results.append(
            {
                "horizon": label,
                "alt_change_pct": alt_ret,
                "btc_change_pct": btc_ret,
                "relative_pct": rel,
            }
        )

    return results


def analyze_alt(alt_query: str) -> dict:
    """
    Core function: takes a string (user input), returns all data needed for the frontend.
    """
    coin_info = search_coin_id(alt_query)
    if not coin_info:
        raise ValueError("Coin not found")

    coin_id = coin_info["id"]

    market = get_market_overview(coin_id)
    top5_total, top5_exchanges = get_top5_exchange_volume(coin_id)
    avg_vol_30d = get_avg_daily_volume(coin_id, days=30)
    rel_changes = compute_relative_changes_vs_btc(coin_id)

    # Percent: how does today's TOP-5 volume compare to 30d avg GLOBAL volume?
    if avg_vol_30d > 0:
        vol_ratio = (top5_total / avg_vol_30d - Decimal("1")) * Decimal("100")
    else:
        vol_ratio = Decimal("0")

    return {
        "coin": coin_info,
        "market": {
            "current_price": float(market["current_price"]),
            "market_cap": float(market["market_cap"]),
            "volume_24h_global": float(market["volume_24h_global"]),
        },
        "volumeTop5": {
            "total_usd": float(top5_total),
            "avg_30d_volume_usd": float(avg_vol_30d),
            "vs_avg_percent": float(vol_ratio),  # >0 means today is hotter than normal
            "exchanges": top5_exchanges,
        },
        "relativeChanges": rel_changes,
    }


# ---- FLASK ROUTES ----

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/analyze", methods=["POST"])
def api_analyze():
    data = request.get_json(force=True) or {}
    query = (data.get("query") or "").strip()

    if not query:
        return jsonify({"error": "Empty query"}), 400

    try:
        result = analyze_alt(query)
        return jsonify(result)
    except Exception as e:
        print("Error in analyze_alt:", e)
        return jsonify({"error": str(e)}), 500


if __name__ == "__main__":
    app.run(debug=True)
