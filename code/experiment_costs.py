"""Price proposed tests separately. A hypothetical experiment never spends rollout money."""
import re
from datetime import date, timedelta

from metrics import PRICE, cents, usd

# The briefs use English dates, even on systems with a different calendar locale.
MONTHS = ("January February March April May June July August September October "
          "November December").split()
DAY = r"\b(?:\d{4}-\d\d-\d\d|(?:" + "|".join(MONTHS) + r") \d{1,2}(?:, \d{4})?)\b"


def day_in(text, year):
    match = re.search(DAY, text, re.I)
    if not match:
        return None
    if match[0][0].isdigit():
        return date.fromisoformat(match[0])
    month, day, *explicit_year = match[0].replace(",", "").split()
    return date(int(explicit_year[0]) if explicit_year else year, MONTHS.index(month.title())+1, int(day))


def result_deadline(question, year):
    """A rollout date or the request's booking cutoff is not an experiment readout."""
    match = re.search(r"(?:report|settle|result|results|readout|review|deadline) "
                      r"(?:is |must be |due )?(?:by |on )?("+DAY+r")"
                      r"|("+DAY+r") (?:result|readout|review|deadline)", question, re.I)
    return day_in(match[0], year) if match else None


def number(pattern, text):
    match = re.search(pattern, text, re.I)
    return int(match[1]) if match else None


def timing(note, details, deadline, year):
    need = number(r"(?:needs|must book|takes) (\d+)", details)
    inventory = number(r"(\d+) (?:available|approved unique users) per arm", details)
    daily = number(r"(\d+) (?:assigned )?per arm (?:per|each) day", details)
    launch = re.search(r"(?:starts?|begins|slot is) (?:on )?("+DAY+r")", note, re.I)
    start = day_in(launch[1], year) if launch else None
    delay = re.search(r"allow (\d+|one|two|three) (?:more )?days? after delivery", note, re.I)
    data = {}
    if deadline:
        # A required readout with incomplete timing cannot be marked feasible.
        data.update(result_deadline=deadline.isoformat(), fits_deadline=None)
    if need:
        data["required_per_arm"] = need
        if inventory is not None:
            data.update(available_per_arm=inventory, fits_inventory=inventory >= need,
                        inventory_shortfall_per_arm=max(0, need-inventory))
    if daily is not None:
        data["daily_per_arm"] = daily
        if daily == 0 and need:
            data["fits_inventory"] = False
    if start and delay and daily and need:
        token = delay[1].lower()
        days = int(token) if token.isdigit() else {"one": 1, "two": 2, "three": 3}[token]
        # Arms run concurrently. Day zero is the start, and a partial delivery day counts in full.
        delivery_days = (need+daily-1)//daily
        end = start + timedelta(days=delivery_days+days)
        data.update(start_date=start.isoformat(), result_date=end.isoformat(),
                    delivery_days=delivery_days, review_days=days)
        if deadline:
            data.update(fits_deadline=end <= deadline, days_late=max(0, (end-deadline).days))
    return data


def test_options(bundle, balance):
    """Return one row per quote. Balance is the post-rollout remainder in integer cents."""
    r = bundle["request"]
    notes = {d["current_limit"]["limit_id"]: d["current_limit"]["reason"]
             for d in bundle["deliveries"] if d["scope_eligible"] and d["current_limit"]}
    question = r["question"]
    year = int(r["as_of"][:4])
    deadline = result_deadline(question, year)
    options = []
    for ref, note in list(notes.items()) + [(r["case_id"], question)]:
        if not note:
            continue
        options_here = []
        for m in re.finditer(r"(\w+) costs \$"+PRICE+r" total, ([^.]+)", note, re.I):
            # Total quotes already cover both arms and need no extra multiplication.
            options_here.append((m[1], cents(m[2]), m[3], {}))
        media = re.search(r"\$"+PRICE+r"(?: of media)?(?: (?:per|for each) arm|-per-arm)\b", note, re.I)
        if media:
            fee = re.search(r"(?:setup (?:fee )?(?:is |of )?|one[ -]time )\$"+PRICE, note, re.I)
            per_arm = cents(media[1])
            setup = cents(fee[1]) if fee else 0
            terms = dict(media_per_arm_usd=usd(per_arm), one_time_fee_usd=usd(setup),
                         affordable_per_arm_usd=usd(max(0, balance-setup)//2))
            options_here.append(("two arms", 2*per_arm+setup, note, terms))
        for name, cost, details, terms in options_here:
            item = dict(source_id=ref, slot=name, estimated_cost_usd=usd(cost),
                        available_for_test_usd=usd(balance), fits_budget=cost <= balance,
                        surplus_usd=usd(balance-cost), shortfall_usd=usd(max(0, cost-balance)), **terms)
            item.update(timing(note, details, deadline, year))
            item["feasible"] = all(item.get(flag, True) for flag in
                                   ("fits_budget", "fits_inventory", "fits_deadline"))
            options.append(item)
    possible = [item for item in options if item["feasible"]]
    if possible:
        best = max(possible, key=lambda o: (o.get("required_per_arm", 0), -o["estimated_cost_usd"]))
        best["preferred"] = True
    return options
