"""Crop growth stages and the Daily Task Guide rules engine.

The engine is deliberately rule based so every suggestion can be explained:
each item carries a task key and a reason key (both translated in i18n.py)
plus the numbers that triggered it (rain, temperature, days...).
"""
from datetime import date

# key: (days from planting to harvest, water need)
CROPS = {
    "rice": (120, "high"),
    "wheat": (120, "med"),
    "maize": (100, "med"),
    "sorghum": (110, "low"),
    "ragi": (110, "low"),
    "blackgram": (75, "low"),
    "groundnut": (110, "med"),
    "cotton": (160, "med"),
    "sugarcane": (365, "high"),
    "banana": (330, "high"),
    "tomato": (110, "med"),
    "brinjal": (130, "med"),
    "chilli": (150, "med"),
    "onion": (120, "med"),
    "turmeric": (270, "med"),
    "other": (100, "med"),
}

IRRIGATION_INTERVAL = {"high": 3, "med": 5, "low": 8}

TASK_TYPES = ["irrigation", "fertilizer", "weeding", "spraying", "harvest", "other"]


def stage_info(crop, today):
    """Return the growth stage of a crop row on `today`."""
    planted = date.fromisoformat(crop["planting_date"])
    total = max(int(crop["duration_days"]), 1)
    day = (today - planted).days
    if day < 0:
        return {"stage": "notplanted", "day": day, "total": total,
                "left": -day, "pct": 0}
    frac = day / total
    if frac < 0.10:
        stage = "germination"
    elif frac < 0.40:
        stage = "vegetative"
    elif frac < 0.60:
        stage = "flowering"
    elif frac < 0.85:
        stage = "fruiting"
    elif frac < 1.0:
        stage = "maturity"
    else:
        stage = "harvest"
    return {"stage": stage, "day": day, "total": total,
            "left": max(total - day, 0), "pct": min(int(frac * 100), 100)}


def _in_window(day, total, start_frac, width=6):
    start = round(total * start_frac)
    return start <= day <= start + width


def _wx_summary(wx):
    if not wx:
        return None
    d = wx["daily"]
    t, n = d[0], (d[1] if len(d) > 1 else d[0])
    return {
        "prob0": t["rain_prob"], "mm0": t["rain_mm"],
        "prob1": n["rain_prob"], "mm1": n["rain_mm"],
        "tmax": t["tmax"], "hum": wx["current"]["humidity"],
        "wind": max(wx["current"]["wind"], t["wind"]),
        "rain_soon": (t["rain_mm"] >= 3 or t["rain_prob"] >= 60
                      or n["rain_mm"] >= 5 or n["rain_prob"] >= 70),
        "heavy": max(t["rain_mm"], n["rain_mm"]) >= 20,
        "mm_2d": round(t["rain_mm"] + n["rain_mm"], 1),
        "prob_2d": max(t["rain_prob"], n["rain_prob"]),
    }


def _days_since(last_done, crop, today):
    ref = last_done.get((crop["id"], "irrigation"))
    ref = date.fromisoformat(ref) if ref else date.fromisoformat(crop["planting_date"])
    return (today - ref).days


def plan_tasks(crops, wx, last_done, today):
    """Build today's guide.

    crops      list of crop rows (dict-like)
    wx         weather dict from weather.get_weather or None
    last_done  {(crop_id, task_type): iso_date} of completed planner tasks
    returns    list of items sorted by priority
    """
    w = _wx_summary(wx)
    items = []

    def add(crop, ttype, level, key, reason, params=None, rparams=None,
            can_log=False, prio=5):
        params = params or {}
        items.append({
            "crop_id": crop["id"], "crop_name": crop["name"], "crop_type": crop["crop_type"],
            "type": ttype,
            "level": level, "key": key, "reason": reason,
            "params": params, "rparams": {**params, **(rparams or {})},
            "can_log": can_log, "prio": prio,
        })

    for c in crops:
        st = stage_info(c, today)
        stage, day, total = st["stage"], st["day"], st["total"]
        water = c["water_need"]
        rp = {}
        if w:
            rp = {"mm": w["mm_2d"], "prob": w["prob_2d"], "temp": w["tmax"],
                  "hum": w["hum"], "wind": w["wind"]}

        if stage == "notplanted":
            add(c, "other", "ok", "g.notplanted", "r.notplanted",
                {"days": st["left"]}, prio=9)
            continue

        # ---------- harvest ----------
        if stage == "harvest":
            if w and (w["prob_2d"] >= 50 or w["mm_2d"] >= 5):
                add(c, "harvest", "do", "g.harvest_rush", "r.harvest_rain",
                    rparams=rp, can_log=True, prio=0)
            else:
                add(c, "harvest", "do", "g.harvest_now",
                    "r.harvest_dry" if w else "r.harvest_ready",
                    rparams=rp, can_log=True, prio=1)
            continue

        # ---------- irrigation ----------
        if stage == "maturity":
            add(c, "irrigation", "skip", "g.stop_irrigation", "r.maturity",
                {"days": st["left"]}, prio=4)
            add(c, "harvest", "watch", "g.prep_harvest", "r.prep_harvest",
                {"days": st["left"]}, prio=6)
        else:
            interval = IRRIGATION_INTERVAL.get(water, 5)
            if stage == "germination":
                interval = min(interval, 4)
            elif stage == "flowering":
                interval = max(interval - 1, 2)
            if w and w["tmax"] >= 35:
                interval = max(interval - 1, 2)
            since = _days_since(last_done, c, today)
            due = since >= interval
            if due:
                if w and w["rain_soon"]:
                    add(c, "irrigation", "skip", "g.skip_irrigation",
                        "r.rain_expected", rparams=rp, prio=1)
                elif w and w["tmax"] >= 36:
                    add(c, "irrigation", "do", "g.irrigate_early",
                        "r.hot_due", {"days": since}, rp, True, prio=1)
                else:
                    add(c, "irrigation", "do", "g.irrigate", "r.irrigation_due",
                        {"days": since}, rp, True, prio=1)
            else:
                add(c, "irrigation", "ok", "g.no_irrigation", "r.moist",
                    {"next": interval - since}, prio=7)

        # ---------- fertilizer ----------
        recent_fert = last_done.get((c["id"], "fertilizer"))
        fert_recent = (recent_fert and
                       (today - date.fromisoformat(recent_fert)).days < 12)
        if (stage in ("vegetative", "flowering") and not fert_recent and
                (_in_window(day, total, 0.20) or _in_window(day, total, 0.45))):
            if w and (w["mm_2d"] >= 10 or w["heavy"]):
                add(c, "fertilizer", "skip", "g.delay_fertilizer",
                    "r.fert_runoff", rparams=rp, prio=2)
            else:
                add(c, "fertilizer", "do", "g.fertilizer", "r.fert_window",
                    {"day": day}, rp, True, prio=2)

        # ---------- weeding ----------
        recent_weed = last_done.get((c["id"], "weeding"))
        weed_recent = (recent_weed and
                       (today - date.fromisoformat(recent_weed)).days < 12)
        if (stage in ("germination", "vegetative") and not weed_recent and
                (_in_window(day, total, 0.15) or _in_window(day, total, 0.30))):
            add(c, "weeding", "do", "g.weeding", "r.weed_window",
                {"day": day}, can_log=True, prio=3)

        # ---------- disease scouting ----------
        if (w and stage in ("vegetative", "flowering", "fruiting") and
                w["hum"] >= 85 and 20 <= w["tmax"] <= 33):
            reason = "r.scout_wind" if w["wind"] >= 20 else "r.scout_humid"
            add(c, "spraying", "watch", "g.scout", reason, rparams=rp, prio=3)

        # ---------- drainage / heat ----------
        if w and w["heavy"] and c["crop_type"] != "rice":
            add(c, "other", "watch", "g.drain", "r.heavy_rain", rparams=rp,
                prio=2)
        if w and w["tmax"] >= 38 and stage in ("flowering", "fruiting"):
            add(c, "other", "watch", "g.heat", "r.heat_stress", rparams=rp,
                prio=3)

    items.sort(key=lambda i: (i["prio"], i["crop_name"] or i["crop_type"]))
    return items
