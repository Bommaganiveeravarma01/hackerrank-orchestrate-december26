"""Allocation solvers. Integer cents flow through scope, ad and shared caps."""
import re
from collections import defaultdict
from fractions import Fraction
from itertools import combinations
from math import floor

from metrics import PRICE, cents, passes, show, usd


def divisible(rows, budget, scope_caps, shared):
    """Minimum-cost flow with residual edges so a shared cap can be reassigned.

    Each dollar of an option has the same estimated marginal yield as its cohort.
    A path of nonnegative cost cannot improve total return. Stop at that point.
    """
    edges = []
    def edge(start, end, cap, cost=0):
        edges.append([start, end, cap, cost])
        edges.append([end, start, 0, -cost])
        return len(edges)-2

    edge("funds", "available", budget)
    for sid in sorted({c["key"][0] for c in rows}):
        edge("available", ("scope", sid), scope_caps[sid])
    if shared:
        edge("shared", "used", shared["cents"])
    handles = {}
    for c in rows:
        sid, aid = c["key"]
        target = "shared" if shared and aid in shared["ads"] else "used"
        handles[c["key"]] = edge(("scope", sid), target, c["cap"], -c["score"])

    while True:
        distance, parent = {"funds": 0}, {}
        # Bellman-Ford on a small layered graph. Reverse edges undo earlier choices.
        for _ in range(len(edges)):
            changed = False
            for idx, (start, end, cap, cost) in enumerate(edges):
                if cap <= 0 or start not in distance:
                    continue
                value = distance[start]+cost
                if end not in distance or value < distance[end]:
                    distance[end], parent[end] = value, idx
                    changed = True
            if not changed:
                break
        if distance.get("used", 0) >= 0:
            break
        path, node = [], "used"
        while node != "funds":
            idx = parent[node]
            path.append(idx)
            node = edges[idx][0]
        amount = min(edges[i][2] for i in path)
        for i in path:
            edges[i][2] -= amount
            edges[i ^ 1][2] += amount
    return {key: edges[i+1][2] for key, i in handles.items() if edges[i+1][2]}


def fixed(rows, budget, terms):
    """Compare complete quotes only. The zero-spend option has value zero."""
    best, result = (0, 0), {}
    for c in rows:
        # A negative-return option still needs its whole-booking loss explained.
        if set(c["blocked"]) - {"nonpositive net contribution"}:
            continue
        aid = c["key"][1]
        quote = c["limit"].get("max_spend_usd")
        price = cents(quote) if quote is not None else budget if aid in terms["unit_cents"] else None
        if not price or price > c["cap"]:
            c["blocked"].append("missing or unaffordable whole quote")
            continue
        shared = terms["shared"]
        if shared and aid in shared["ads"] and price > shared["cents"]:
            c["blocked"].append("quote exceeds shared cap")
            continue
        count = Fraction(price*c["quantity"], c["paid"])
        # Only explicit whole-outcome contracts require rounding down.
        if quote is not None:
            count = floor(count)
        net = count*c["value"]-price if c["value"] is not None else None
        reward = net if net is not None else count
        c["metric"]["forecast"] = dict(status="projected", price_usd=usd(price),
                                       qualifying_outcomes=show(count),
                                       net_value_usd=usd(net) if net is not None else None)
        if c["blocked"]:
            continue
        if reward <= 0:
            c["blocked"].append("nonpositive forecast")
        elif (reward, -price) > best:
            best, result = (reward, -price), {c["key"]: price}
    return result


def within_caps(chosen, rows, budget, scopes, shared):
    """Independent constraint check for a complete selection."""
    known = {c["key"]: c for c in rows}
    if sum(chosen.values()) > budget:
        return False
    used = defaultdict(int)
    group = 0
    for key, amount in chosen.items():
        if key not in known or type(amount) is not int or amount <= 0 or amount > known[key]["cap"]:
            return False
        sid, aid = key
        used[sid] += amount
        if used[sid] > scopes[sid]:
            return False
        if shared and aid in shared["ads"]:
            group += amount
    return not shared or group <= shared["cents"]


def parse_portfolio(text, rows):
    """Read priced single-market options and an overlapping multi-market package."""
    def match_key(aid, region):
        keys = [c["key"] for c in rows if c["key"][1] == aid
                and c["region"].casefold() == region.strip().casefold()]
        if len(keys) != 1:
            raise ValueError("Unresolved option scope")
        return keys[0]

    single = re.compile(r"spend \$"+PRICE+r" on (ad_\d+) in ([\w ’-]+?) for (\d+) qualifying \w+ "
                        r"from (\d+) installs with (\d+) expected uninstalls?", re.I)
    leg = re.compile(r"\$(\d+(?:\.\d{1,2})?) on ([\w ’-]+?) (ad_\d+) for (\d+)", re.I)
    risk = re.compile(r"(\d+)(?: uninstalls?)? from (\d+) ([\w ’-]+?) installs", re.I)
    options = []
    for amount, aid, market, outcomes, den, num in single.findall(text):
        options.append({match_key(aid, market): (cents(amount), int(outcomes), int(num), int(den))})
    legs = leg.findall(text)
    risks = {region.casefold(): (int(n), int(d)) for n, d, region in risk.findall(text)}
    if legs:
        package = {}
        for amount, market, aid, outcomes in legs:
            if market.casefold() not in risks:
                raise ValueError("Missing package forecast")
            package[match_key(aid, market)] = (cents(amount), int(outcomes), *risks[market.casefold()])
        if len(package) != len(legs):
            raise ValueError("Duplicate package line")
        options.append(package)
    if not options or len(options) > 12 or ("bundle" in text.lower() and not legs):
        raise ValueError("Incomplete or unsupported option set")
    return options


def portfolio(rows, request, budget, scopes, shared):
    """Enumerate non-overlapping option sets and evaluate the stated rollout-wide rule."""
    text = request["question"]
    allowed = [r for r in rows if not r["blocked"]]
    options = parse_portfolio(text, rows)
    market_limit = re.search(r"(\d+(?:\.\d+)?)% [\w -]+cap in every funded market", text, re.I)
    best, result, trials = (0, 0), {}, []
    for size in range(1, len(options)+1):
        for subset in combinations(options, size):
            merged = {k: value for block in subset for k, value in block.items()}
            if len(merged) != sum(map(len, subset)):
                continue
            spend = {k: line[0] for k, line in merged.items()}
            if not within_caps(spend, allowed, budget, scopes, shared):
                continue
            count = sum(line[1] for line in merged.values())
            num = sum(line[2] for line in merged.values())
            den = sum(line[3] for line in merged.values())
            if not den or any(line[3] <= 0 or line[2] > line[3] for line in merged.values()):
                continue
            rate = Fraction(num*100, den)
            ok = passes(rate, request["secondary_operator"], Fraction(request["secondary_limit_pct"]))
            local = defaultdict(lambda: [0, 0])
            for (sid, aid), (_, _, n, d) in merged.items():
                local[sid][0] += n
                local[sid][1] += d
            if market_limit:
                ok = ok and all(100*n <= Fraction(market_limit[1])*d for n, d in local.values())
            trials.append({"status": "projected", "outcomes": count, "numerator": num,
                           "denominator": den, "rate_pct": show(rate), "passes": ok,
                           "placements": [dict(scope_id=k[0], ad_id=k[1], amount_usd=usd(v[0]),
                                               outcomes=v[1], numerator=v[2], denominator=v[3])
                                          for k, v in merged.items()]})
            if ok and (count, -sum(spend.values())) > best:
                best, result = (count, -sum(spend.values())), spend
    return result, trials
