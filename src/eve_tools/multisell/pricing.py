from bisect import bisect_right
from datetime import date, timedelta
from decimal import Decimal as D, ROUND_CEILING
from itertools import accumulate
from statistics import median, quantiles, stdev


DEFAULT_GUARDRAILS = dict(local_depth=True, historical=True, arbitrage=True,
                          economic_floor=True, undervaluation=True)


def tick(price):
    return max(D(".01"), D(1).scaleb(price.adjusted() - 3))


def down(price, step):
    return (price // step) * step


def previous_tick(price):
    rounded = down(price, tick(price))
    if price != rounded:
        return rounded
    return rounded - tick(rounded.next_minus())


def adaptive(price):
    if price <= 0:
        return D(0)
    target = down(price, tick(price))
    for exponent in range(target.adjusted(), -3, -1):
        for factor in (5, 2, 1):
            step = D(factor).scaleb(exponent)
            if step < tick(target):
                return target
            rounded = down(target, step)
            if rounded > 0 and target - rounded <= target * D(".005"):
                return rounded
    return target


def history_summary(rows, today, horizon, window):
    def select(days):
        return [r for r in rows if today - timedelta(days=days) <= date.fromisoformat(r["date"]) < today
                and r["volume"] > 0 and D(r["average"]) > 0]

    recent, long = select(horizon), select(window)
    prices = [D(row["average"]) for row in long]
    if not recent or not prices:
        return None
    centre = median(prices)
    mad = median(abs(price - centre) for price in prices)
    volume = sum(r["volume"] for r in recent)
    long_volume = sum(r["volume"] for r in long)
    recent_median = median(D(r["average"]) for r in recent)
    return dict(recent=recent_median, long=centre, mad=mad, volume=volume, long_volume=long_volume,
                recent_count=len(recent), long_count=len(long), latest_trade=max(r["date"] for r in long),
                quartiles=quantiles(prices, n=4, method="inclusive") if len(prices) >= 2 else None,
                stdev=stdev(prices) if len(prices) >= 2 else None,
                regional_vwap=sum(D(r["average"]) * r["volume"] for r in long) / long_volume,
                recent_adv=D(volume) / horizon, long_adv=D(long_volume) / window,
                anomalies=[r["date"] for r in long if mad and
                           abs(D(".6745") * (D(r["average"]) - centre) / mad) > D("3.5")])


def executable(book, quantity):
    total = D(0)
    left = quantity
    for price, volume, minimum in book:
        take = min(volume, left)
        if take < min(minimum, volume):
            continue
        total += take * price
        left -= take
        if not left:
            break
    return (total / quantity if not left else None), quantity - left


def anchor_for(asks, quantity):
    probe = min(quantity, int((sum(v for _, v in asks) * D(".05")).to_integral_value(rounding=ROUND_CEILING)))
    for (price, _), depth in zip(asks, accumulate(v for _, v in asks)):
        if depth >= probe:
            return price, probe
    return None, 0


def recommend(asks, bid, history, quantity, settings, *, net_floor=None, arbitrage_cap=None):
    if not asks or not history or not history["volume"]:
        return dict(decision="REVIEW", reason="LOW_LIQUIDITY")
    if history["recent_count"] < 3 or history["long_count"] < 7:
        return dict(decision="REVIEW", reason="LOW_LIQUIDITY")
    horizon = settings["horizon"]
    demand = D(history["volume"]) * settings["demand_share"] / horizon
    centre = history["recent"]
    anchor, probe = anchor_for(asks, quantity)
    multiplier = 1 - settings["sales_tax"] - settings["broker_fee"]
    guards = settings.get("guardrails", DEFAULT_GUARDRAILS)
    economic_minimum = net_floor / multiplier if guards["economic_floor"] and net_floor is not None else D(0)
    market_minimum = ((1 - settings["undervalue_threshold"]) * min(anchor, centre)
                      if guards["undervaluation"] and settings["undervalue_threshold"] is not None else D(0))
    minimum = max(economic_minimum, market_minimum)
    if minimum:
        step = tick(minimum)
        minimum = (minimum / step).to_integral_value(rounding=ROUND_CEILING) * step
    width = max(D("2.9652") * history["mad"], D(".02") * centre)
    local_ceiling = previous_tick(anchor)
    historical_ceiling = max(centre + width, D("1.10") * centre)
    ceilings = [value for enabled, value in ((guards["local_depth"], local_ceiling),
               (guards["historical"], historical_ceiling), (guards["arbitrage"], arbitrage_cap))
                if enabled and value is not None]
    ceiling = min(ceilings, default=None)
    raw_candidates = [previous_tick(ask) for ask, _ in asks if not guards["local_depth"] or ask <= anchor]
    if ceiling is not None:
        raw_candidates = [ceiling, *(min(price, ceiling) for price in raw_candidates)]
    candidates = {adaptive(price) for price in raw_candidates}

    prices = [p for p, _ in asks]
    depth = [0, *accumulate(v for _, v in asks)]

    def evaluate(price):
        ahead = depth[bisect_right(prices, price)]
        days = D(quantity + ahead) / demand
        reason = ("INVALID_PRICE" if price <= 0 else "WOULD_CROSS_BID" if bid is not None and price <= bid
                  else "FLOOR_CONFLICT" if price < minimum else None)
        return dict(price=price, ahead=ahead, balanced_days=days,
                    conservative_days=days * settings["demand_share"] / D(".10"),
                    optimistic_days=days * settings["demand_share"] / D(".50"), rejection=reason)

    evaluations = [evaluate(price) for price in sorted(candidates, reverse=True)]
    evidence = dict(anchor=anchor, probe=probe, ceiling=ceiling, local_ceiling=local_ceiling,
                    historical_ceiling=historical_ceiling, minimum=minimum, candidates=evaluations,
                    economic_minimum=economic_minimum, market_minimum=market_minimum)
    eligible = [row for row in evaluations if row["rejection"] is None]
    for row in eligible:
        if row["balanced_days"] <= horizon:
            return dict(**evidence, **row, decision="LIST", reason="BALANCED")
    if settings["allow_optimistic"]:
        fallback_target = anchor * D(".96")
        fallback = evaluate(adaptive(min(ceiling, fallback_target) if ceiling is not None else fallback_target))
        evidence["optimistic_candidate"] = fallback
        if fallback["rejection"] is None and fallback["optimistic_days"] <= horizon:
            return dict(**evidence, **fallback, decision="LIST", reason="OPTIMISTIC_FALLBACK")
    if eligible:
        return dict(**evidence, **eligible[0], decision="REVIEW", reason="SLOW_SALE")
    return dict(**evidence, decision="REVIEW", reason=evaluations[0]["rejection"])


def importer_model(reference, exposure, settings, haul_per_unit):
    fast, slow = settings["fast_pressure"], settings["slow_pressure"]
    t = min(D(1), max(D(0), (exposure - fast) / (slow - fast)))
    high, low = settings["maximum_importer_margin"], settings["minimum_importer_margin"]
    margin = high + t * (low - high)
    landed = reference * (1 + settings["importer_acquisition_fee_rate"]) + haul_per_unit
    break_even = landed / (1 - settings["importer_sales_tax"] - settings["importer_broker_fee"])
    cap = break_even * (1 + margin)
    if settings["max_reference_premium"] is not None:
        cap = min(cap, reference * (1 + settings["max_reference_premium"]))
    return dict(arbitrage_cap=cap, importer_margin_pct=margin * 100, importer_break_even=break_even)
