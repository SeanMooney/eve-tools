from bisect import bisect_right
from datetime import date, timedelta
from decimal import Decimal as D, ROUND_CEILING
from itertools import accumulate
from statistics import median, quantiles, stdev


DEFAULT_GUARDRAILS = dict(local_depth=True, historical=True, arbitrage=True,
                          economic_floor=True, undervaluation=True)
NPC_SALES_TAX = D(".075")
NPC_BROKER_FEE = D(".03")
BASE_RELIST_DISCOUNT = D(".50")
MINIMUM_BROKER_FEE = D(100)


def listing_fee(gross, rate):
    return max(MINIMUM_BROKER_FEE, gross * rate)


def repricing_fee(old, new, quantity, settings):
    rate = settings["broker_fee"]
    discount = settings["relist_discount"]
    if discount is None:
        discount = BASE_RELIST_DISCOUNT
    return listing_fee(quantity * (max(D(0), new - old) + (1 - discount) * new), rate)


def listing_floor(net, quantity, tax, broker):
    return max(net / (1 - tax - broker), (net + MINIMUM_BROKER_FEE / quantity) / (1 - tax))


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


def history_summary(rows, today, recent_days, window):
    def select(days):
        return [r for r in rows if today - timedelta(days=days) <= date.fromisoformat(r["date"]) < today
                and r["volume"] > 0 and D(r["average"]) > 0]

    recent, long = select(recent_days), select(window)
    prices = [D(row["average"]) for row in long]
    if not recent or not prices:
        return None
    centre = median(prices)
    mad = median(abs(price - centre) for price in prices)
    volume = sum(r["volume"] for r in recent)
    long_volume = sum(r["volume"] for r in long)
    recent_median = median(D(r["average"]) for r in recent)
    counts = [r.get("order_count") for r in recent]
    shift = recent_median / centre - 1
    flags = []
    if len(recent) * 2 < recent_days or len(long) * 2 < window:
        flags.append("SPARSE_TRADING")
    if abs(shift) > D(".10"):
        flags.append("PRICE_REGIME_SHIFT")
    if D("1.4826") * mad / centre > D(".10"):
        flags.append("WIDE_PRICE_SPREAD")
    if D(volume) / recent_days < D(long_volume) / window / 2:
        flags.append("VOLUME_CONTRACTION")
    return dict(recent=recent_median, long=centre, mad=mad, volume=volume, long_volume=long_volume,
                recent_count=len(recent), long_count=len(long), latest_trade=max(r["date"] for r in long),
                recent_order_count=sum(counts) if all(type(count) is int and count >= 0 for count in counts) else None,
                quartiles=quantiles(prices, n=4, method="inclusive") if len(prices) >= 2 else None,
                stdev=stdev(prices) if len(prices) >= 2 else None,
                regional_vwap=sum(D(r["average"]) * r["volume"] for r in long) / long_volume,
                recent_days=recent_days, long_days=window, flags=flags, median_change_pct=shift * 100, recent_adv=D(volume) / recent_days, long_adv=D(long_volume) / window,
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


def demand_scenarios(history, settings):
    daily = history["recent_adv"] if "recent_adv" in history else D(history["volume"]) / settings["horizon"]
    return {name: daily * share for name, share in (
        ("conservative", D(".10")), ("balanced", settings["demand_share"]), ("optimistic", D(".50")),
    )}


def demand_evidence(history, settings, share_source):
    if history is None:
        return None
    return dict(regional_units_per_day=history["recent_adv"], reported_order_count=history["recent_order_count"],
                recent_trading_days=history["recent_count"], recent_calendar_days=history["recent_days"],
                long_trading_days=history["long_count"], long_calendar_days=history["long_days"],
                share=settings["demand_share"], share_source=share_source, history_flags=history["flags"],
                scenario_units_per_day=demand_scenarios(history, settings), trade_direction="unobserved")


def clearance(quantity, demand):
    return {f"{name}_days": D(quantity) / daily for name, daily in demand.items()}


def recommend(asks, bid, history, quantity, settings, *, net_floor=None, explicit_floor=None,
              arbitrage_cap=None, own_levels=(), relist_from=None):
    if not asks or not history or not history["volume"]:
        return dict(decision="REVIEW", reason="LOW_LIQUIDITY")
    if history["recent_count"] < 3 or history["long_count"] < 7:
        return dict(decision="REVIEW", reason="LOW_LIQUIDITY")
    horizon = settings["horizon"]
    demand = demand_scenarios(history, settings)
    centre = history["recent"]
    width = max(D("2.9652") * history["mad"], D(".02") * centre)
    historical_ceiling = max(centre + width, D("1.10") * centre)
    credible = [ask for ask in asks if ask[0] <= historical_ceiling]
    probe_limit = max(1, min(quantity, int(demand["balanced"] * horizon)))
    anchor, probe = anchor_for(credible, probe_limit)
    guards = settings.get("guardrails", DEFAULT_GUARDRAILS)
    protected_net = [value for value in (explicit_floor, net_floor if guards["economic_floor"] else None)
                     if value is not None]
    net_limit = max(protected_net, default=None)
    economic_minimum = (listing_floor(net_limit, quantity, settings["sales_tax"], settings["broker_fee"])
                        if net_limit is not None and relist_from is None else D(0))
    market_minimum = ((1 - settings["undervalue_threshold"]) * min(anchor or centre, centre)
                      if guards["undervaluation"] and settings["undervalue_threshold"] is not None else D(0))
    minimum = max(economic_minimum, market_minimum)
    if minimum:
        step = tick(minimum)
        minimum = (minimum / step).to_integral_value(rounding=ROUND_CEILING) * step
    local_ceiling = previous_tick(anchor) if anchor is not None else None
    ceilings = [value for enabled, value in ((guards["local_depth"], local_ceiling),
               (guards["historical"], historical_ceiling), (guards["arbitrage"], arbitrage_cap))
                if enabled and value is not None]
    ceiling = min(ceilings, default=None)
    levels = {price for price, _ in (*asks, *own_levels)}
    raw_candidates = [previous_tick(price) for price in levels
                      if not guards["local_depth"] or anchor is not None and price <= anchor]
    if ceiling is not None:
        raw_candidates = [ceiling, *(min(price, ceiling) for price in raw_candidates)]
    if not raw_candidates:
        return dict(decision="REVIEW", reason="NO_CREDIBLE_LOCAL_DEPTH")

    queue = sorted((*asks, *own_levels))
    prices = [p for p, _ in queue]
    depth = [0, *accumulate(v for _, v in queue)]

    def evaluate(price):
        ahead = depth[bisect_right(prices, price)]
        relist_below_floor = (relist_from is not None and net_limit is not None and
                              price * quantity * (1 - settings["sales_tax"])
                              - repricing_fee(relist_from, price, quantity, settings) < net_limit * quantity)
        reason = ("INVALID_PRICE" if price <= 0 else "WOULD_CROSS_BID" if bid is not None and price <= bid
                  else "FLOOR_CONFLICT" if price < minimum or relist_below_floor else None)
        required_share = D(quantity + ahead) * settings["demand_share"] / (demand["balanced"] * horizon)
        return dict(price=price, ahead=ahead, share_needed_for_target=required_share,
                    **clearance(quantity + ahead, demand), rejection=reason)

    candidates = set()
    for raw in raw_candidates:
        rounded = adaptive(raw)
        exact = down(raw, tick(raw))
        if evaluate(rounded)["rejection"] and not evaluate(exact)["rejection"]:
            rounded = exact
        candidates.add(rounded)
    evaluations = [evaluate(price) for price in sorted(candidates, reverse=True)]
    evidence = dict(anchor=anchor, probe=probe, ceiling=ceiling, local_ceiling=local_ceiling,
                    historical_ceiling=historical_ceiling, minimum=minimum, candidates=evaluations,
                    economic_minimum=economic_minimum, market_minimum=market_minimum, probe_limit=probe_limit,
                    excluded_depth=sum(q for p, q in asks if p > historical_ceiling))
    eligible = [row for row in evaluations if row["rejection"] is None]
    choices = {name: next((row["price"] for row in eligible if row[f"{name}_days"] <= horizon), None)
               for name in demand}
    evidence["scenario_prices"] = choices
    for scenario, reason in (("balanced", "BALANCED"), ("optimistic", "OPTIMISTIC_FALLBACK")):
        if choices[scenario] is not None and (scenario == "balanced" or settings["allow_optimistic"]):
            return dict(**evidence, **evaluate(choices[scenario]), decision="LIST", reason=reason)
    if eligible:
        return dict(**evidence, **eligible[0], decision="REVIEW", reason="SLOW_SALE")
    return dict(**evidence, decision="REVIEW", reason=evaluations[0]["rejection"])


def importer_model(reference, exposure, settings, haul_per_unit, *, quantity=None):
    fast, slow = settings["fast_pressure"], settings["slow_pressure"]
    t = min(D(1), max(D(0), (exposure - fast) / (slow - fast)))
    high, low = settings["maximum_importer_margin"], settings["minimum_importer_margin"]
    margin = high + t * (low - high)
    landed = reference * (1 + settings["importer_acquisition_fee_rate"]) + haul_per_unit
    break_even = landed / (1 - settings["importer_sales_tax"] - settings["importer_broker_fee"])
    cap = break_even * (1 + margin)
    if quantity is not None:
        tax, broker = settings["importer_sales_tax"], settings["importer_broker_fee"]
        break_even = listing_floor(landed, quantity, tax, broker)
        net_target = landed * (1 + margin)
        cap = listing_floor(net_target, quantity, tax, broker)
    if settings["max_reference_premium"] is not None:
        cap = min(cap, reference * (1 + settings["max_reference_premium"]))
    return dict(arbitrage_cap=cap, importer_margin_pct=margin * 100, importer_break_even=break_even, importer_landed=landed)
