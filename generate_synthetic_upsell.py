"""
Synthetic data generator for the Upsell (FTTP / FWA) dashboard - v3.

Mirrors the schema of databricks_to_bigquery_623546132844934.airband_upsell_synth
(table names, column names, offer codes) and is calibrated against read-only
profiles of those tables taken on 2026-12-10. Nothing is written to Databricks.

How it works (a month-by-month simulation, not independent random tables):
  1. Customers get a plan, a segment and hidden "true" behaviour (how likely they
     are to upgrade with and without being contacted).
  2. A deliberately imperfect model estimates that behaviour (propensity, uplift,
     expected value). The real model is weak (AUC ~0.62), so ours is too.
  3. Each month, the eligible customers are ranked by modelled expected value, the
     top N (capacity) are selected, and 10% of them are held out at random.
     Customers are re-checked every month for consent, opt-outs, recent complaints
     (from care_cases), cooldown and earlier upgrades.
  4. Outcomes are drawn from the TRUE behaviour, so predicted vs actual can differ.
     Upgrades change the customer's plan, which changes later usage and offers.
  5. The NBO snapshot (gold_next_best_offer) is taken on 2026-12-01 from the final state.

Run:  py generate_synthetic_upsell.py      (standard library only)
Output: ./synthetic_output/*.csv (one per table) and ./dashboard/data.js (for the local page)
"""

import csv
import json
import math
import os
import random
from collections import Counter, defaultdict
from datetime import date, timedelta

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
SEED = 20251201
N_CUSTOMERS = 48_584                     # real customer_dim row count
WAVE_MONTHS = [date(2025, 11, 1), date(2025, 12, 1)] + [date(2026, m, 1) for m in range(1, 12)]  # 13 waves
ASSUMPTION_MONTHS = {date(2026, 11, 1)}  # current cycle: flagged as an assumption
SNAPSHOT_DATE = date(2026, 12, 1)        # date of the NBO snapshot
HISTORY_START = date(2025, 8, 1)         # care cases start here (90-day complaint window)

MONTHLY_CAPACITY_MEAN = 4_700            # selected per wave, holdout included (real ~3.6k-5.5k)
MONTHLY_CAPACITY_SD = 450
HOLDOUT_SHARE = 0.10
COOLDOWN_MONTHS = 3                      # no re-contact within 3 months
POST_UPGRADE_QUIET_MONTHS = 6            # no new offer within 6 months of an upgrade
COMPLAINT_WINDOW_DAYS = 90
CONTACT_COST_GBP = 0.50
EV_HORIZON_MONTHS = 12

TECH_MIX = [("FTTP", 0.714), ("FWA", 0.286)]
LIFECYCLE = [("Live", 0.83), ("Ceased", 0.12), ("Dormant", 0.035), ("RFS", 0.015)]
DNC_RATE = 0.03
EMAIL_OPT_IN, SMS_OPT_IN, POST_OPT_IN = 0.72, 0.45, 0.15

# Plans. Upgrading moves a customer one step up the list.
FTTP_TIERS = [  # (speed Mbps, price GBP, share)
    (74, 27.0, 0.18), (150, 32.0, 0.30), (300, 37.0, 0.22),
    (500, 42.0, 0.17), (900, 55.0, 0.10), (1000, 60.0, 0.03),
]
FWA_PLANS = [   # (speed Mbps, allowance GB, price GBP, share)
    (30, 50, 26.0, 0.20), (50, 60, 30.0, 0.20), (75, 80, 33.0, 0.30),
    (100, 100, 37.0, 0.22), (150, 150, 42.0, 0.08),
]

SEGMENT_MIX = {
    "FTTP": [("Typical households", 0.62), ("Speed-constrained", 0.22), ("Heavy data users", 0.16)],
    "FWA": [("Typical households", 0.52), ("Speed-constrained", 0.24), ("Heavy data users", 0.22),
            ("Congested FWA", 0.02)],
}
# Hidden usage profile per segment: (share of time at speed ceiling, FTTP GB/month, FWA usage/allowance)
SEGMENT_PROFILE = {
    "Typical households": (0.10, 300, 0.70),
    "Speed-constrained": (0.45, 350, 0.80),
    "Heavy data users": (0.25, 750, 1.05),
    "Congested FWA": (0.35, 300, 0.80),
}

OFFERS = {
    "FTTP_SPEED_UP": dict(tech="FTTP", name="FTTP speed-tier upgrade", uplift_mrr_gbp=8.0,
                          margin_pct=0.70, one_off_cost_gbp=0.0),
    "FWA_DATA_UP": dict(tech="FWA", name="FWA data/speed plan upgrade", uplift_mrr_gbp=6.0,
                        margin_pct=0.60, one_off_cost_gbp=0.0),
    "FWA_TO_FTTP": dict(tech="FWA", name="FWA to FTTP migration", uplift_mrr_gbp=10.0,
                        margin_pct=0.55, one_off_cost_gbp=150.0),
}

SLEEPING_DOG_SHARE = 0.03      # customers for whom a contact lowers the chance of upgrading
MODEL_PROPENSITY_NOISE = 0.45  # log-normal sigma: weak propensity model
MODEL_UPLIFT_NOISE = 0.008    # absolute noise on the uplift estimate

SEASON = {1: 1.10, 2: 1.05, 3: 1.00, 4: 0.97, 5: 0.95, 6: 0.93, 7: 0.92,
          8: 0.90, 9: 1.00, 10: 1.02, 11: 1.05, 12: 1.08}

REGIONS = [  # (area, latitude, longitude, share)
    ("London", 51.51, -0.13, 0.16), ("South East", 51.27, -0.80, 0.15),
    ("South West", 50.90, -3.20, 0.09), ("Midlands", 52.60, -1.80, 0.15),
    ("North West", 53.60, -2.50, 0.12), ("North East", 54.90, -1.60, 0.06),
    ("Yorkshire", 53.80, -1.30, 0.09), ("East of England", 52.20, 0.60, 0.09),
    ("Wales", 52.00, -3.60, 0.05), ("Scotland", 56.20, -3.90, 0.04),
]
CARE_CATEGORIES = {  # category weights by segment
    "Typical households": [("billing", 0.30), ("router_wifi", 0.27), ("slow_speed", 0.18),
                           ("outage", 0.16), ("installation", 0.09)],
    "Speed-constrained": [("slow_speed", 0.45), ("router_wifi", 0.20), ("outage", 0.15),
                          ("billing", 0.13), ("installation", 0.07)],
    "Heavy data users": [("router_wifi", 0.32), ("slow_speed", 0.28), ("billing", 0.18),
                         ("outage", 0.15), ("installation", 0.07)],
    "Congested FWA": [("slow_speed", 0.50), ("outage", 0.25), ("router_wifi", 0.15),
                      ("billing", 0.07), ("installation", 0.03)],
}
CARE_RATE_PER_YEAR = {"Typical households": 0.66, "Speed-constrained": 1.10,
                      "Heavy data users": 0.82, "Congested FWA": 1.40}

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE, "synthetic_output")
DASH_DIR = os.path.join(BASE, "dashboard")


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def pick(rng, pairs):
    total = sum(p[-1] for p in pairs)
    r = rng.random() * total
    acc = 0.0
    for p in pairs:
        acc += p[-1]
        if r <= acc:
            return p
    return pairs[-1]


def pick_label(rng, pairs):
    return pick(rng, pairs)[0]


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def add_months(d, n):
    y = d.year + (d.month - 1 + n) // 12
    m = (d.month - 1 + n) % 12 + 1
    return date(y, m, 1)


def months_between(a, b):
    return (b.year - a.year) * 12 + (b.month - a.month)


def random_day(rng, start, end):
    """Uniform date in [start, end]."""
    return start + timedelta(days=rng.randint(0, (end - start).days))


def poisson(rng, lam):
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def write_csv(name, rows, fields):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in fields})
    return path


# ----------------------------------------------------------------------------
# 1. Customers (initial state + hidden behaviour)
# ----------------------------------------------------------------------------
def plan_state(tech, idx):
    if tech == "FTTP":
        speed, price, _ = FTTP_TIERS[idx]
        return {"tech": "FTTP", "plan_idx": idx, "speed": float(speed), "allowance": None,
                "list_price": price}
    speed, allowance, price, _ = FWA_PLANS[idx]
    return {"tech": "FWA", "plan_idx": idx, "speed": float(speed), "allowance": float(allowance),
            "list_price": price}


def build_customers(rng):
    customers = []
    for i in range(1, N_CUSTOMERS + 1):
        tech = pick_label(rng, TECH_MIX)
        seg = pick_label(rng, SEGMENT_MIX[tech])
        ceiling_mu, fttp_gb, fwa_ratio = SEGMENT_PROFILE[seg]

        if tech == "FTTP":
            tiers = FTTP_TIERS[:3] if seg == "Speed-constrained" else FTTP_TIERS
            plan_idx = FTTP_TIERS.index(pick(rng, tiers))
            state = plan_state("FTTP", plan_idx)
            data_gb = max(20.0, rng.gauss(fttp_gb, fttp_gb * 0.25))
            # Faster tiers hit their ceiling less often.
            ceiling = clamp(rng.gauss(ceiling_mu, 0.08), 0.01, 0.9) * (1.0 if plan_idx <= 1 else 0.7 if plan_idx <= 3 else 0.4)
            fttp_available = True
        else:
            plan_idx = FWA_PLANS.index(pick(rng, FWA_PLANS))
            state = plan_state("FWA", plan_idx)
            data_gb = max(5.0, rng.gauss(fwa_ratio, 0.15) * state["allowance"])
            ceiling = clamp(rng.gauss(ceiling_mu, 0.08), 0.01, 0.9)
            fttp_available = rng.random() < 0.40

        state["price"] = round(state["list_price"] + rng.gauss(0, 2.0), 2)  # promos and discounts
        state["ceiling"] = ceiling

        lifecycle = pick_label(rng, LIFECYCLE)
        end = None
        if lifecycle == "RFS":   # ordered, not yet installed
            start = SNAPSHOT_DATE + timedelta(days=rng.randint(3, 40))
        elif lifecycle == "Ceased":
            end = random_day(rng, date(2025, 11, 1), date(2026, 11, 30))
            tenure = int(clamp(rng.gauss(30, 18), 3, 180))
            s = add_months(end, -tenure)
            start = s.replace(day=rng.randint(1, 28))
        else:
            tenure = int(clamp(rng.gauss(36, 22), 1, 180))
            s = add_months(SNAPSHOT_DATE, -tenure)
            start = s.replace(day=rng.randint(1, 28))

        area, lat, lon, _ = pick(rng, REGIONS)
        dnc = rng.random() < DNC_RATE
        congestion = clamp(rng.gauss(0.70 if seg == "Congested FWA" else 0.25, 0.10), 0.0, 1.0)

        customers.append({
            "customer_key": f"CK{i:07d}",
            "order_id": f"ORD{i:07d}",
            "location_id": f"LOC{rng.randint(1, 9_999_999):07d}",
            "segment": seg,
            "lifecycle": lifecycle,
            "start": start,
            "end": end,
            "area": area,
            "lat": round(lat + rng.gauss(0, 0.25), 5),
            "lon": round(lon + rng.gauss(0, 0.35), 5),
            "fttp_available": fttp_available,
            "congestion": congestion,
            "signal_quality": round(clamp(rng.gauss(0.92, 0.04) if tech == "FTTP"
                                          else rng.gauss(0.72, 0.12) - 0.2 * (congestion - 0.25), 0.05, 1.0), 3),
            "data_gb": data_gb,
            "initial": dict(state),
            "state": dict(state),
            "events": [],            # (wave index, offer_id, state after upgrade)
            "het": rng.lognormvariate(0, 0.25),
            "sleeping_dog": rng.random() < SLEEPING_DOG_SHARE,
            "p_noise": {o: rng.lognormvariate(0, MODEL_PROPENSITY_NOISE) for o in OFFERS},
            "u_noise": {o: rng.gauss(0, MODEL_UPLIFT_NOISE) for o in OFFERS},
            "dnc": dnc,
            "email": (not dnc) and rng.random() < EMAIL_OPT_IN,
            "sms": (not dnc) and rng.random() < SMS_OPT_IN,
            "post": (not dnc) and rng.random() < POST_OPT_IN,
            "opt_out_date": None,
            "opt_out_channel": None,
            "complaint_dates": [],
            "last_contact": None,
            "last_upgrade": None,
            "last_upgrade_date": None,
            "mrr_added": 0.0,
        })
    return customers


def active_on(c, d):
    if c["lifecycle"] == "RFS":
        return False
    return c["start"] <= d and (c["end"] is None or d < c["end"])


def active_in_month(c, m):
    if c["lifecycle"] == "RFS":
        return False
    nxt = add_months(m, 1)
    return c["start"] < nxt and (c["end"] is None or c["end"] > m)


def has_consent(c, d):
    if c["dnc"]:
        return False
    if c["opt_out_date"] is not None and c["opt_out_date"] <= d:
        return False
    return c["email"] or c["sms"] or c["post"]


def recent_complaint(c, d):
    lo = d - timedelta(days=COMPLAINT_WINDOW_DAYS)
    return any(lo <= x < d for x in c["complaint_dates"])


# ----------------------------------------------------------------------------
# 2. Care cases (drive the "recent complaints" rule)
# ----------------------------------------------------------------------------
def build_care(rng, customers):
    rows, n = [], 0
    for c in customers:
        if c["lifecycle"] == "RFS":
            continue
        lo = max(c["start"], HISTORY_START)
        hi = min(c["end"] or date(2026, 11, 30), date(2026, 11, 30))
        if hi <= lo:
            continue
        years = (hi - lo).days / 365.0
        for _ in range(poisson(rng, CARE_RATE_PER_YEAR[c["segment"]] * years)):
            n += 1
            created = random_day(rng, lo, hi)
            priority = pick_label(rng, [("low", 0.5), ("medium", 0.35), ("high", 0.15)])
            resolution = round(rng.lognormvariate(1.0 + (0.4 if priority == "high" else 0), 0.7), 1)
            # Slow resolutions get lower satisfaction.
            shift = -1 if resolution > 10 else 0
            csat = clamp(pick_label(rng, [(1, 0.09), (2, 0.08), (3, 0.19), (4, 0.32), (5, 0.32)]) + shift, 1, 5)
            if csat == 1:   # complaint rule: very dissatisfied
                c["complaint_dates"].append(created)
            rows.append({"case_id": f"CC{n:07d}", "customer_key": c["customer_key"],
                         "created_date": created.isoformat(),
                         "category": pick_label(rng, CARE_CATEGORIES[c["segment"]]),
                         "priority": priority, "resolution_days": resolution, "csat": csat})
    return rows


# ----------------------------------------------------------------------------
# 3. True behaviour and the (imperfect) model
# ----------------------------------------------------------------------------
def eligible_offers(c):
    s = c["state"]
    out = []
    if s["tech"] == "FTTP":
        if s["plan_idx"] < len(FTTP_TIERS) - 1:
            out.append("FTTP_SPEED_UP")
    else:
        if s["plan_idx"] < len(FWA_PLANS) - 1:
            out.append("FWA_DATA_UP")
        if c["fttp_available"]:
            out.append("FWA_TO_FTTP")
    return out


def true_rates(c, offer):
    """Monthly probability of upgrading without contact (b) and the extra from contact (u)."""
    s = c["state"]
    if offer == "FTTP_SPEED_UP":
        x = s["ceiling"]
        b, u = 0.010 + 0.03 * x, 0.015 + 0.06 * x
    elif offer == "FWA_DATA_UP":
        x = max(0.0, c["data_gb"] / s["allowance"] - 0.6)
        b, u = 0.035 + 0.04 * x, 0.015 + 0.07 * x
    else:
        b, u = 0.005, 0.012 + (0.02 if c["congestion"] > 0.5 else 0.0)
    if c["sleeping_dog"]:
        u = -0.015
    return b * c["het"], u * c["het"]


def model_scores(c, offer):
    b, u = true_rates(c, offer)
    o = OFFERS[offer]
    prop = clamp((b + u) * c["p_noise"][offer], 0.002, 0.30)
    upl = u + c["u_noise"][offer]
    ev = (upl * o["uplift_mrr_gbp"] * o["margin_pct"] * EV_HORIZON_MONTHS
          - prop * o["one_off_cost_gbp"] - CONTACT_COST_GBP)
    return prop, upl, ev


def best_offer(c):
    scored = [(off,) + model_scores(c, off) for off in eligible_offers(c)]
    scored.sort(key=lambda x: -x[3])
    return scored


def apply_upgrade(c, offer, wave_idx, when):
    s = c["state"]
    if offer == "FTTP_SPEED_UP":
        new = plan_state("FTTP", s["plan_idx"] + 1)
        new["ceiling"] = s["ceiling"] * 0.45
    elif offer == "FWA_DATA_UP":
        new = plan_state("FWA", s["plan_idx"] + 1)
        new["ceiling"] = s["ceiling"] * 0.7
    else:
        new = plan_state("FTTP", 2)
        new["ceiling"] = 0.08
    new["price"] = round(s["price"] + OFFERS[offer]["uplift_mrr_gbp"], 2)
    c["state"] = new
    c["events"].append((wave_idx, offer, dict(new)))
    c["last_upgrade"] = wave_idx
    c["last_upgrade_date"] = when
    c["mrr_added"] += OFFERS[offer]["uplift_mrr_gbp"]


# ----------------------------------------------------------------------------
# 4. Monthly waves
# ----------------------------------------------------------------------------
def run_waves(rng, customers):
    history, monthly, model_obs = [], [], []
    for i, m in enumerate(WAVE_MONTHS):
        wave_id = f"W{i + 1:02d}"
        season = SEASON[m.month]
        capacity = int(clamp(rng.gauss(MONTHLY_CAPACITY_MEAN, MONTHLY_CAPACITY_SD), 3_600, 5_600))

        n_active = n_no_consent = n_complaint = n_cooldown = n_not_worth = 0
        candidates = []
        for c in customers:
            if c["lifecycle"] == "Dormant" or not active_on(c, m):
                continue
            if not eligible_offers(c):
                continue
            n_active += 1
            if not has_consent(c, m):
                n_no_consent += 1
                continue
            if recent_complaint(c, m):
                n_complaint += 1
                continue
            if ((c["last_contact"] is not None and i - c["last_contact"] < COOLDOWN_MONTHS) or
                    (c["last_upgrade"] is not None and i - c["last_upgrade"] < POST_UPGRADE_QUIET_MONTHS)):
                n_cooldown += 1
                continue
            off, prop, upl, ev = best_offer(c)[0]
            if ev <= 0:
                n_not_worth += 1
                continue
            candidates.append((ev, c, off, prop, upl))

        # Target the highest expected value first, then hold out 10% of the targets at random.
        candidates.sort(key=lambda x: -x[0])
        selected, not_reached = candidates[:capacity], candidates[capacity:]
        rng.shuffle(selected)
        n_hold = round(len(selected) * HOLDOUT_SHARE)
        groups = [("holdout", selected[:n_hold]), ("treated", selected[n_hold:])]

        agg = Counter()
        for group, rows in groups:
            for ev, c, off, prop, upl in rows:
                b, u = true_rates(c, off)
                p = clamp((b + (u if group == "treated" else 0.0)) * season, 0.0, 0.5)
                send = m.replace(day=rng.randint(1, 10))
                converted = rng.random() < p
                if group == "treated":
                    opt_p = 0.05 if c["sleeping_dog"] else 0.016
                else:
                    opt_p = 0.003
                opted_out = rng.random() < opt_p
                channel = "email" if c["email"] else ("sms" if c["sms"] else "post")
                delivered = group == "treated" and rng.random() < (0.97 if channel != "post" else 0.99)
                opened = delivered and rng.random() < (0.40 if channel == "email" else 0.85 if channel == "sms" else 0.5)
                clicked = opened and rng.random() < 0.18
                conv_date = send + timedelta(days=rng.randint(1, 30)) if converted else None
                if conv_date and c["end"] and conv_date >= c["end"]:
                    converted, conv_date = False, None   # left before they could upgrade
                history.append({
                    "campaign_id": f"CMP{m:%Y%m}_{off}", "wave_id": wave_id,
                    "send_date": send.isoformat(), "customer_key": c["customer_key"],
                    "order_id": c["order_id"], "offer_id": off, "channel": channel,
                    "treatment_flag": int(group == "treated"), "holdout_flag": int(group == "holdout"),
                    "delivered": int(delivered), "opened": int(opened), "clicked": int(clicked),
                    "converted_30d": int(converted),
                    "conversion_date": conv_date.isoformat() if conv_date else None,
                    "new_mrr_uplift": OFFERS[off]["uplift_mrr_gbp"] if converted else 0.0,
                    "opted_out": int(opted_out),
                })
                model_obs.append((group, prop, upl, int(converted)))
                c["last_contact"] = i
                if opted_out:
                    c["opt_out_date"] = send + timedelta(days=rng.randint(0, 20))
                    c["opt_out_channel"] = channel
                if converted:
                    apply_upgrade(c, off, i, conv_date)
                if group == "treated":
                    agg["treated"] += 1
                    agg["conv_t"] += int(converted)
                    agg["pred"] += prop
                    agg["exp_incr"] += upl
                    agg["mrr_t"] += OFFERS[off]["uplift_mrr_gbp"] if converted else 0.0
                    agg["opt_t"] += int(opted_out)
                else:
                    agg["holdout"] += 1
                    agg["conv_h"] += int(converted)

        rt = agg["conv_t"] / agg["treated"] if agg["treated"] else 0.0
        rh = agg["conv_h"] / agg["holdout"] if agg["holdout"] else 0.0
        incr = (rt - rh) * agg["treated"]
        mrr_per = agg["mrr_t"] / agg["conv_t"] if agg["conv_t"] else 0.0
        monthly.append({
            "cycle_month": m.strftime("%Y-%m"),
            "wave_id": wave_id,
            "active_customers_with_offer": n_active,
            "suppressed_no_consent": n_no_consent,
            "suppressed_recent_complaint": n_complaint,
            "resting_cooldown": n_cooldown,
            "not_worth_contacting": n_not_worth,
            "contactable_customers": len(candidates),
            "capacity": capacity,
            "contacted": agg["treated"],
            "holdout": agg["holdout"],
            "predicted_upsells": round(agg["pred"], 1),
            "actual_upsells": agg["conv_t"],
            "success_rate": round(rt, 4),
            "holdout_rate": round(rh, 4),
            "expected_incremental_upsells": round(agg["exp_incr"], 1),
            "incremental_upsells": round(incr, 1),
            "incremental_mrr_gbp": round(incr * mrr_per, 2),
            "missed_incremental_upsells_est": round(sum(max(x[4], 0) for x in not_reached), 1),
            "not_reached": len(not_reached),
            "opt_outs": agg["opt_t"],
            "is_synthetic": "yes",
            "is_assumption": "yes" if m in ASSUMPTION_MONTHS else "no",
        })
    return history, monthly, model_obs


def campaign_results(history):
    groups = defaultdict(lambda: {"t": [], "h": []})
    for r in history:
        groups[(r["wave_id"], r["offer_id"])]["t" if r["treatment_flag"] else "h"].append(r)
    rows = []
    for (wave, offer), g in sorted(groups.items()):
        t, h = g["t"], g["h"]
        nt, nh = len(t), len(h)
        ct = sum(r["converted_30d"] for r in t)
        ch = sum(r["converted_30d"] for r in h)
        rt = ct / nt if nt else 0.0
        rh = ch / nh if nh else 0.0
        se = math.sqrt(rt * (1 - rt) / nt + rh * (1 - rh) / nh) if nt and nh else None
        mrr_t = sum(r["new_mrr_uplift"] for r in t)
        per = mrr_t / ct if ct else 0.0
        incr = (rt - rh) * nt
        ot = sum(r["opted_out"] for r in t)
        oh = sum(r["opted_out"] for r in h)
        rows.append({
            "wave_id": wave, "send_month": (t or h)[0]["send_date"][:7] + "-01",
            "offer_id": offer, "tech": OFFERS[offer]["tech"],
            "n_treated": nt, "n_holdout": nh, "conv_treated": ct, "conv_holdout": ch,
            "mrr_treated": round(mrr_t, 2), "optout_treated": ot, "optout_holdout": oh,
            "rate_treated": round(rt, 4), "rate_holdout": round(rh, 4),
            "lift_pp": round((rt - rh) * 100, 3), "lift_se": round(se * 100, 3) if se is not None else None,
            "incremental_conversions": round(incr, 1), "avg_mrr_per_conversion": round(per, 2),
            "incremental_mrr": round(incr * per, 2),
            "optout_rate_treated": round(ot / nt, 4) if nt else None,
            "optout_rate_holdout": round(oh / nh, 4) if nh else None,
        })
    return rows


# ----------------------------------------------------------------------------
# 5. Snapshot (NBO), usage, model metrics
# ----------------------------------------------------------------------------
def snapshot(customers):
    scores, decisions = [], []
    for c in customers:
        if c["lifecycle"] != "Live" or not active_on(c, SNAPSHOT_DATE):
            continue
        ranked = best_offer(c)
        if not ranked:
            continue   # already on the top plan
        for rank, (off, prop, upl, ev) in enumerate(ranked, start=1):
            scores.append({"customer_key": c["customer_key"], "tech": c["state"]["tech"],
                           "offer_id": off, "propensity": round(prop, 4), "uplift": round(upl, 4),
                           "expected_value_gbp": round(ev, 2), "rank_in_customer": rank})
        off, prop, upl, ev = ranked[0]
        if not has_consent(c, SNAPSHOT_DATE):
            action = "suppress: no consent"
        elif recent_complaint(c, SNAPSHOT_DATE):
            action = "suppress: recent complaints"
        elif ev <= 0:
            action = "no action: not worth contacting"
        else:
            action = "send offer"
        decisions.append({"customer_key": c["customer_key"], "tech": c["state"]["tech"],
                          "best_offer": off, "propensity": round(prop, 4), "uplift": round(upl, 4),
                          "expected_value_gbp": round(ev, 2), "action": action,
                          "cluster_name": c["segment"]})
    return scores, decisions


def state_in_month(c, j):
    st = c["initial"]
    for wave_idx, _, after in c["events"]:
        if wave_idx < j:   # an upgrade shows in usage from the following month
            st = after
    return st


def build_usage(rng, customers):
    rows = []
    for c in customers:
        for j, m in enumerate(WAVE_MONTHS):
            if not active_in_month(c, m):
                continue
            st = state_in_month(c, j)
            if c["lifecycle"] == "Dormant":
                data_gb, ceiling = rng.uniform(0, 3), 0.0
            else:
                data_gb = max(1.0, rng.gauss(c["data_gb"], c["data_gb"] * 0.12))
                ceiling = clamp(rng.gauss(st["ceiling"], 0.04), 0.0, 1.0)
            allow = st["allowance"]
            eff = rng.uniform(0.6, 0.9) if st["tech"] == "FTTP" else rng.uniform(0.45, 0.8) * (1 - 0.5 * c["congestion"])
            rows.append({
                "customer_key": c["customer_key"], "order_id": c["order_id"],
                "month": m.isoformat(), "tech": st["tech"], "package_down_mbps": st["speed"],
                "data_gb": round(data_gb, 1),
                "peak_hour_mbps_avg": round(st["speed"] * eff, 1),
                "pct_time_at_speed_ceiling": round(ceiling, 3),
                "connected_devices": rng.randint(8, 15) if c["segment"] == "Heavy data users" else rng.randint(2, 9),
                "site_congestion": round(clamp(rng.gauss(c["congestion"], 0.05), 0, 1), 3),
                "pct_allowance_used": round(data_gb / allow, 3) if allow else None,
                "overage_gb": round(max(0.0, data_gb - allow), 1) if allow else 0.0,
            })
    return rows


def auc(pairs):
    """ROC AUC for (score, label) pairs via rank sums."""
    pairs = sorted(pairs)
    pos = sum(l for _, l in pairs)
    neg = len(pairs) - pos
    if not pos or not neg:
        return None
    rank_sum, k = 0.0, 0
    while k < len(pairs):
        j = k
        while j < len(pairs) and pairs[j][0] == pairs[k][0]:
            j += 1
        avg_rank = (k + 1 + j) / 2
        rank_sum += avg_rank * sum(l for _, l in pairs[k:j])
        k = j
    return (rank_sum - pos * (pos + 1) / 2) / (pos * neg)


def model_metrics(obs):
    treated = [(p, y) for g, p, _, y in obs if g == "treated"]
    roc = auc(treated)
    ranked = sorted(obs, key=lambda x: -x[2])
    half = len(ranked) // 2

    def lift(rows):
        t = [y for g, _, _, y in rows if g == "treated"]
        h = [y for g, _, _, y in rows if g == "holdout"]
        return (sum(t) / len(t) - sum(h) / len(h)) * 100 if t and h else None

    top, bottom = lift(ranked[:half]), lift(ranked[half:])
    return [
        {"model": "Propensity", "split": "campaign", "metric": "roc_auc_treated", "value": round(roc, 4), "chosen_uplift_learner": ""},
        {"model": "Uplift", "split": "campaign", "metric": "lift_pp_top_half", "value": round(top, 3), "chosen_uplift_learner": "synthetic"},
        {"model": "Uplift", "split": "campaign", "metric": "lift_pp_bottom_half", "value": round(bottom, 3), "chosen_uplift_learner": "synthetic"},
    ]


# ----------------------------------------------------------------------------
# 6. Validation
# ----------------------------------------------------------------------------
def validate(customers, care, history, results, monthly, decisions, usage):
    problems = []
    by_key = {c["customer_key"]: c for c in customers}
    if len(by_key) != N_CUSTOMERS:
        problems.append("customer count or uniqueness is wrong")

    complaints = defaultdict(list)
    for r in care:
        if r["csat"] == 1:
            complaints[r["customer_key"]].append(date.fromisoformat(r["created_date"]))

    contacts = defaultdict(list)
    for r in history:
        c = by_key[r["customer_key"]]
        sent = date.fromisoformat(r["send_date"])
        wave_month = sent.replace(day=1)
        if c["dnc"]:
            problems.append(f"contacted a do-not-contact customer {c['customer_key']}")
        if c["opt_out_date"] and sent > c["opt_out_date"]:
            problems.append(f"contacted {c['customer_key']} after opt-out")
        if not active_on(c, wave_month):
            problems.append(f"contacted inactive customer {c['customer_key']}")
        if any(wave_month - timedelta(days=COMPLAINT_WINDOW_DAYS) <= d < wave_month for d in complaints[c["customer_key"]]):
            problems.append(f"contacted {c['customer_key']} within 90 days of a complaint")
        if r["converted_30d"]:
            cd = date.fromisoformat(r["conversion_date"])
            if not (1 <= (cd - sent).days <= 30):
                problems.append(f"conversion outside the 30-day window for {c['customer_key']}")
        contacts[c["customer_key"]].append(int(r["wave_id"][1:]))
    for k, waves in contacts.items():
        waves.sort()
        if any(b - a < COOLDOWN_MONTHS for a, b in zip(waves, waves[1:])):
            problems.append(f"cooldown broken for {k}")
            break

    for r in results:
        if r["conv_treated"] > r["n_treated"] or r["conv_holdout"] > r["n_holdout"]:
            problems.append(f"{r['wave_id']} {r['offer_id']}: conversions exceed contacts")
    for m in monthly:
        share = m["holdout"] / (m["holdout"] + m["contacted"])
        if not (0.08 <= share <= 0.12):
            problems.append(f"{m['cycle_month']}: holdout share {share:.3f}")
        if not (0.03 <= m["success_rate"] <= 0.12):
            problems.append(f"{m['cycle_month']}: success rate {m['success_rate']:.3f} implausible")

    upgraded = {r["customer_key"] for r in history if r["converted_30d"]}
    for k in upgraded:
        if not by_key[k]["events"]:
            problems.append(f"{k} converted but plan not upgraded")
            break

    if not (35_000 <= len(decisions) <= 45_000):
        problems.append(f"scored customers {len(decisions):,} outside 35k-45k (real 39,695)")
    send = sum(1 for d in decisions if d["action"] == "send offer")
    if not (24_000 <= send <= 34_000):
        problems.append(f"send-offer customers {send:,} outside 24k-34k (real 29,266)")
    if any(u["tech"] == "FTTP" and u["pct_allowance_used"] is not None for u in usage):
        problems.append("FTTP usage has an allowance")
    return problems


# ----------------------------------------------------------------------------
# 7. Outputs
# ----------------------------------------------------------------------------
def customer_rows(customers):
    rows = []
    for c in customers:
        s = c["state"]
        ref = c["end"] or SNAPSHOT_DATE
        contract_ref = c["last_upgrade_date"] or c["start"]
        rows.append({
            "customer_key": c["customer_key"], "order_id": c["order_id"],
            "location_id": c["location_id"], "tech": s["tech"],
            "start_date": c["start"].isoformat(), "end_date": c["end"].isoformat() if c["end"] else None,
            "speed_down_mbps": s["speed"], "data_allowance_gb": s["allowance"],
            "price_per_month": s["price"], "signal_quality": c["signal_quality"],
            "fttp_available": c["fttp_available"],
            "tenure_months_at_end": max(0, months_between(c["start"], ref)),
            "package_name": f"{s['tech']} {int(s['speed'])}" + (f" / {int(s['allowance'])}GB" if s["allowance"] else ""),
            "upgraded_c": "true" if c["events"] else "false",
            "net_arpu_increase_c": round(c["mrr_added"], 2),
            "churn_c": "true" if c["lifecycle"] == "Ceased" else "false",
            "contract_status_c": "In contract" if months_between(contract_ref, ref) < 18 else "Out of contract",
            "lifecycle_status_c": c["lifecycle"],
            "loc_area_c": c["area"], "latitude": c["lat"], "longitude": c["lon"],
        })
    return rows


def consent_rows(customers):
    rows = []
    for c in customers:
        out = c["opt_out_date"] is not None
        rows.append({
            "customer_key": c["customer_key"],
            "email_opt_in": c["email"] and not out, "sms_opt_in": c["sms"] and not out,
            "phone_opt_in": False, "post_opt_in": c["post"] and not out,
            "do_not_contact": c["dnc"], "legal_basis": "consent",
            "opt_out_date": c["opt_out_date"].isoformat() if out else None,
            "opt_out_channel": c["opt_out_channel"],
        })
    return rows


def dashboard_data(customers, decisions, monthly, results, metrics):
    done = [m for m in monthly if m["is_assumption"] == "no"]
    treated = sum(m["contacted"] for m in done)
    conv_t = sum(m["actual_upsells"] for m in done)
    hold = sum(m["holdout"] for m in done)
    conv_h = sum(round(m["holdout_rate"] * m["holdout"]) for m in done)
    actions = Counter(d["action"] for d in decisions)
    by_offer = defaultdict(Counter)
    for r in results:
        o = by_offer[r["offer_id"]]
        o["n_treated"] += r["n_treated"]; o["n_holdout"] += r["n_holdout"]
        o["conv_treated"] += r["conv_treated"]; o["conv_holdout"] += r["conv_holdout"]
        o["incremental"] += r["incremental_conversions"]; o["incremental_mrr"] += r["incremental_mrr"]
    seg = defaultdict(Counter)
    for d in decisions:
        seg[d["cluster_name"]]["total"] += 1
        seg[d["cluster_name"]][d["action"]] += 1
    return {
        "generated_for": "Upsell dashboard (synthetic data)",
        "snapshot_date": SNAPSHOT_DATE.isoformat(),
        "period": f"{done[0]['cycle_month']} to {done[-1]['cycle_month']}",
        "customers": len(customers),
        "kpis": {
            "incremental_upsells": round(sum(m["incremental_upsells"] for m in done)),
            "incremental_mrr_gbp": round(sum(m["incremental_mrr_gbp"] for m in done), 2),
            "treated": treated, "conv_treated": conv_t, "holdout": hold, "conv_holdout": conv_h,
            "rate_treated": conv_t / treated, "rate_holdout": conv_h / hold,
            "ready_to_contact": actions.get("send offer", 0),
            "scored": len(decisions),
        },
        "actions": dict(actions),
        "monthly": monthly,
        "by_offer": {k: dict(v) for k, v in by_offer.items()},
        "segments": {k: dict(v) for k, v in seg.items()},
        "model": {r["metric"]: r["value"] for r in metrics},
    }


def main():
    rng = random.Random(SEED)
    customers = build_customers(rng)
    care = build_care(rng, customers)
    history, monthly, obs = run_waves(rng, customers)
    results = campaign_results(history)
    scores, decisions = snapshot(customers)
    usage = build_usage(rng, customers)
    metrics = model_metrics(obs)
    problems = validate(customers, care, history, results, monthly, decisions, usage)

    cust = customer_rows(customers)
    files = [
        write_csv("customer_dim.csv", cust, list(cust[0].keys())),
        write_csv("marketing_consent.csv", consent_rows(customers),
                  ["customer_key", "email_opt_in", "sms_opt_in", "phone_opt_in", "post_opt_in",
                   "do_not_contact", "legal_basis", "opt_out_date", "opt_out_channel"]),
        write_csv("usage_monthly.csv", usage, list(usage[0].keys())),
        write_csv("care_cases.csv", care, list(care[0].keys())),
        write_csv("offer_catalogue.csv",
                  [{"offer_id": k, "from_tech": v["tech"], "offer_name": v["name"],
                    "uplift_mrr_gbp": v["uplift_mrr_gbp"], "margin_pct": v["margin_pct"],
                    "one_off_cost_gbp": v["one_off_cost_gbp"]} for k, v in OFFERS.items()],
                  ["offer_id", "from_tech", "offer_name", "uplift_mrr_gbp", "margin_pct", "one_off_cost_gbp"]),
        write_csv("gold_offer_scores.csv", scores, list(scores[0].keys())),
        write_csv("gold_next_best_offer.csv", decisions, list(decisions[0].keys())),
        write_csv("campaign_history.csv", history, list(history[0].keys())),
        write_csv("gold_campaign_results.csv", results, list(results[0].keys())),
        write_csv("gold_model_metrics.csv", metrics, list(metrics[0].keys())),
        write_csv("monthly_cycle.csv", monthly, list(monthly[0].keys())),
    ]
    os.makedirs(DASH_DIR, exist_ok=True)
    data_js = os.path.join(DASH_DIR, "data.js")
    with open(data_js, "w", encoding="utf-8") as f:
        f.write("// Generated by generate_synthetic_upsell.py - synthetic data, do not edit.\n")
        f.write("window.UPSELL_DATA = ")
        json.dump(dashboard_data(customers, decisions, monthly, results, metrics), f, indent=1)
        f.write(";\n")
    files.append(data_js)

    # Summary
    print(f"Customers: {len(customers):,}   care cases: {len(care):,}   usage rows: {len(usage):,}   contacts: {len(history):,}")
    print(f"NBO snapshot ({SNAPSHOT_DATE}): {len(decisions):,} scored")
    for k, v in Counter(d["action"] for d in decisions).most_common():
        print(f"  {k:<34}{v:>8,}")
    print(f"\n{'month':<9}{'contact':>8}{'hold':>6}{'pred':>7}{'actual':>7}{'rate':>7}{'hold%':>7}{'incr':>7}{'missed':>8}")
    for m in monthly:
        print(f"{m['cycle_month']:<9}{m['contacted']:>8,}{m['holdout']:>6}{m['predicted_upsells']:>7.0f}"
              f"{m['actual_upsells']:>7}{m['success_rate']*100:>6.1f}%{m['holdout_rate']*100:>6.1f}%"
              f"{m['incremental_upsells']:>7.0f}{m['missed_incremental_upsells_est']:>8.0f}"
              + ("  (assumption)" if m["is_assumption"] == "yes" else ""))
    print("\nModel:", {r["metric"]: r["value"] for r in metrics})
    print("\n" + ("Validation: all checks passed." if not problems else
                  "VALIDATION PROBLEMS:\n  - " + "\n  - ".join(problems[:20])))
    print("\nFiles:")
    for f in files:
        print("  ", f)


if __name__ == "__main__":
    main()
