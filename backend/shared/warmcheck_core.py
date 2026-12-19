"""Warmcheck core.

One parent, one room, one sentence. Shared by the 6am job, the 10pm escalation
and the API. Every number that matters is derived here so the API, the Lambda
jobs and the tests agree.

Indoor temperature is ALWAYS an estimate: there is no sensor. The model is
documented in docs/estimate-model.md and the estimate flag travels with every
payload so no surface can present it as a measurement.
"""
import base64
import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

TABLE = os.environ.get("WARMCHECK_TABLE", "warmcheck")
BEDROCK_REGION = os.environ.get("BEDROCK_REGION", "ap-southeast-2")
BEDROCK_MODEL = os.environ.get("BEDROCK_MODEL", "amazon.nova-lite-v1:0")
# Tried in order until one answers. Nova is on-demand in these regions; ap-south-1
# only serves Nova through the APAC cross-region inference profile.
BEDROCK_REGIONS = [r.strip() for r in os.environ.get(
    "BEDROCK_REGIONS", "ap-southeast-2,eu-west-2,ap-northeast-1,eu-central-1,ap-south-1").split(",") if r.strip()]
MODEL_BY_REGION = {"ap-south-1": "apac.amazon.nova-lite-v1:0"}
POLLY_REGION = os.environ.get("POLLY_REGION", "ap-south-1")

# Tonight is not the only night: the sentence is written about the night that matters
# in the next week, not always about tonight.
LOOKAHEAD_DAYS = int(os.environ.get("LOOKAHEAD_DAYS", "8"))
LOOKAHEAD_NIGHTS = int(os.environ.get("LOOKAHEAD_NIGHTS", "7"))

# Clinical thresholds. Every one of these is quoted in docs/sources.md and
# shown in the UI where it is used.
THRESHOLDS = {
    "gold_2026_copd": 18.0,      # GOLD 2026 report, p.57: bedroom >18C in cold weather for COPD
    "who_housing": 18.0,         # WHO housing and health guidelines: 18C minimum, higher for older/cardiorespiratory
    "mu_2017_copd": 18.2,        # Mu et al 2017, 106 COPD patients: >=18.2C and RH <70%
    "mu_2017_rh_max": 70.0,
    "osman_2008_copd": 21.0,     # Osman et al 2008: >=9h/day at >=21C -> better health status
}

# Language comes from the city the parent lives in, not from a setting.
CITY_LANGUAGE = {
    "ooty": "ta", "coimbatore": "ta", "chennai": "ta", "madurai": "ta", "tiruchirappalli": "ta",
    "kolkata": "bn", "kochi": "ml", "thiruvananthapuram": "ml",
    "bengaluru": "kn", "bangalore": "kn", "mysuru": "kn",
    "hyderabad": "te", "pune": "mr", "mumbai": "mr",
    "ahmedabad": "gu", "amritsar": "pa",
    "delhi": "hi", "new delhi": "hi", "shimla": "hi", "lucknow": "hi", "jaipur": "hi",
    "chandigarh": "hi", "noida": "hi", "gurugram": "hi", "varanasi": "hi", "dehradun": "hi",
}
LANGUAGE_NAME = {"hi": "Hindi", "ta": "Tamil", "bn": "Bengali", "ml": "Malayalam", "kn": "Kannada",
                 "te": "Telugu", "mr": "Marathi", "gu": "Gujarati", "pa": "Punjabi"}

# Polly on this account returns real audio only for these. Everything else comes
# back as a fixed stub clip, so those parents get the translated text and the
# Hindi voice, and the screen says which language is actually speaking.
VOICES = {
    "hi": {"voice_id": "Kajal", "language_code": "hi-IN", "engine": "neural", "label": "Hindi"},
    "mr": {"voice_id": "Kajal", "language_code": "mr-IN", "engine": "neural", "label": "Marathi (read by the Hindi voice)"},
}

LOCATION_INDEX = os.environ.get("PLACE_INDEX", "warmcheck-places")
TRANSLATE_REGION = os.environ.get("TRANSLATE_REGION", "ap-south-1")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODELS = [m.strip() for m in os.environ.get("GEMINI_MODELS", "gemini-3-flash-preview").split(",") if m.strip()]
GUARDRAIL_ID = os.environ.get("GUARDRAIL_ID", "")
GUARDRAIL_VERSION = os.environ.get("GUARDRAIL_VERSION", "DRAFT")

FLOOR_OFFSET = {0: 1.0, 1: 0.4, 2: 0.0, 3: -0.4}
INSULATION_OFFSET = {"good": 1.5, "average": 0.0, "poor": -1.2}
HEATER_OFFSET = 5.0
THERMAL_BASE = 5.0


# ---------------------------------------------------------------- time helpers
def now_ist():
    return datetime.now(IST)


def iso(dt):
    return dt.astimezone(IST).isoformat(timespec="seconds")


def date_str(dt=None):
    return (dt or now_ist()).astimezone(IST).strftime("%Y-%m-%d")


def language_for_city(city):
    return CITY_LANGUAGE.get(str(city or "").strip().lower().split(",")[0], "hi")


def geocode_city(city):
    """Amazon Location Service: city name -> (lat, lon, label)."""
    import boto3
    client = boto3.client("location", region_name=TRANSLATE_REGION)
    r = client.search_place_index_for_text(IndexName=LOCATION_INDEX, Text=city + ", India", MaxResults=1)
    if not r.get("Results"):
        raise LookupError("no geocode result for " + city)
    place = r["Results"][0]["Place"]
    lon, lat = place["Geometry"]["Point"]
    return round(float(lat), 5), round(float(lon), 5), place.get("Label", city)


def translate_text(text, target_lang):
    """Amazon Translate. English in, the parent's language out."""
    if not target_lang or target_lang == "en":
        return text
    import boto3
    client = boto3.client("translate", region_name=TRANSLATE_REGION)
    r = client.translate_text(Text=text, SourceLanguageCode="en", TargetLanguageCode=target_lang)
    return r["TranslatedText"]


# --------------------------------------------------------------------- weather
def _get_json(url, timeout=9):
    req = urllib.request.Request(url, headers={"User-Agent": "warmcheck/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def fetch_forecast(lat, lon, tz="Asia/Kolkata", days=None):
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon,
        "hourly": "temperature_2m,relative_humidity_2m,wind_speed_10m",
        "daily": "sunrise,sunset,temperature_2m_min,temperature_2m_max,precipitation_probability_max,wind_speed_10m_max",
        "timezone": tz, "forecast_days": days or LOOKAHEAD_DAYS,
    })
    return _get_json("https://api.open-meteo.com/v1/forecast?" + q)


def fetch_air(lat, lon, tz="Asia/Kolkata"):
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon, "hourly": "pm2_5",
        "timezone": tz, "forecast_days": 2,
    })
    return _get_json("https://air-quality-api.open-meteo.com/v1/air-quality?" + q)


def overnight_stats(forecast, air, today=None):
    """Tonight = 20:00 today to 08:00 tomorrow, local time."""
    today = today or date_str()
    tomorrow = (datetime.strptime(today, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    start, end = today + "T20:00", tomorrow + "T08:00"

    h = forecast["hourly"]
    times = h["time"]
    idx = [i for i, t in enumerate(times) if start <= t <= end]
    if not idx:
        idx = [i for i, t in enumerate(times) if t >= start] or list(range(len(times)))
    temps = [h["temperature_2m"][i] for i in idx if h["temperature_2m"][i] is not None]
    rhs = [h.get("relative_humidity_2m", [None] * len(times))[i] for i in idx]
    rhs = [v for v in rhs if v is not None]
    winds = [h.get("wind_speed_10m", [None] * len(times))[i] for i in idx]
    winds = [v for v in winds if v is not None]

    pm = []
    try:
        ah = air["hourly"]
        atimes = ah["time"]
        pm = [ah["pm2_5"][i] for i, t in enumerate(atimes) if start <= t <= end and ah["pm2_5"][i] is not None]
    except Exception:
        pass

    daily = forecast.get("daily", {})
    return {
        "window_start": start,
        "window_end": end,
        "outdoor_min_c": round(min(temps), 1) if temps else None,
        "outdoor_max_c": round(max(temps), 1) if temps else None,
        "humidity_mean": round(sum(rhs) / len(rhs)) if rhs else None,
        "wind_max_kmh": round(max(winds), 1) if winds else None,
        "pm25_mean": round(sum(pm) / len(pm)) if pm else None,
        "sunset": (daily.get("sunset") or [None])[0],
        "daily_min_c": (daily.get("temperature_2m_min") or [None])[0],
        "hours": len(idx),
    }


# ------------------------------------------------------- indoor estimate model
def estimate_room_low(outdoor_min_c, heater_on, floor, insulation):
    """Estimated overnight low inside the bedroom. Estimate, never a measurement."""
    floor = int(floor)
    f = FLOOR_OFFSET.get(floor, -0.8)
    ins = INSULATION_OFFSET.get(str(insulation), 0.0)
    heat = HEATER_OFFSET if heater_on else 0.0
    raw = outdoor_min_c + THERMAL_BASE + f + ins + heat
    low = max(outdoor_min_c + 2.0, min(outdoor_min_c + 10.0, raw))
    return round(low, 1), {
        "outdoor_min_c": outdoor_min_c,
        "thermal_base_c": THERMAL_BASE,
        "floor_offset_c": f,
        "insulation_offset_c": ins,
        "heater_offset_c": heat,
        "raw_c": round(raw, 1),
        "estimate_c": round(low, 1),
        "method": "outdoor_min + thermal base + floor + insulation + heater, clamped to [outdoor+2, outdoor+10]",
    }


def band_for(room_low_c):
    if room_low_c < THRESHOLDS["gold_2026_copd"]:
        return "cold"
    if room_low_c < THRESHOLDS["osman_2008_copd"]:
        return "watch"
    return "ok"


def night_label(date_iso, today_iso):
    """Tonight, tomorrow night, or the weekday name."""
    if date_iso == today_iso:
        return "tonight"
    tomorrow = (datetime.strptime(today_iso, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    if date_iso == tomorrow:
        return "tomorrow night"
    return datetime.strptime(date_iso, "%Y-%m-%d").strftime("%A") + " night"


def lookahead(forecast, air, house, today=None):
    """Estimate every night in the forecast and pick the one that matters.

    Same model as tonight, one row per night. If no night is below the watch band the
    target is tonight and the band is ok, which is what the quiet rule reads.
    """
    today = today or date_str()
    nights = []
    for i in range(LOOKAHEAD_NIGHTS):
        d = (datetime.strptime(today, "%Y-%m-%d") + timedelta(days=i)).strftime("%Y-%m-%d")
        try:
            st = overnight_stats(forecast, air, d)
        except Exception:
            continue
        if st.get("outdoor_min_c") is None:
            continue
        room, breakdown = estimate_room_low(st["outdoor_min_c"], house["heater"], house["floor"], house["insulation"])
        nights.append({
            "date": d,
            "label": night_label(d, today),
            "weekday": datetime.strptime(d, "%Y-%m-%d").strftime("%A"),
            "outdoor_min_c": st["outdoor_min_c"],
            "room_low_c": room,
            "band": band_for(room),
            "wind_kmh": st.get("wind_max_kmh"),
            "humidity_pct": st.get("humidity_mean"),
            "breakdown": breakdown,
        })
    if not nights:
        return {"nights": [], "tonight": None, "target": None, "today": today, "horizon": 0}
    tonight = nights[0]
    bad = [n for n in nights if n["band"] != "ok"]
    # Worst night wins; ties go to the earlier night so the warning is not delayed.
    target = min(bad, key=lambda n: (n["room_low_c"], n["date"])) if bad else tonight
    keep = ("date", "label", "weekday", "room_low_c", "outdoor_min_c", "band")
    return {
        "today": today,
        "tonight": {k: tonight[k] for k in keep},
        "target": {k: target[k] for k in keep},
        "target_is_tonight": target["date"] == tonight["date"],
        "bad_nights": len(bad),
        "worst_room_low_c": min(n["room_low_c"] for n in nights),
        "horizon": len(nights),
        "nights": [{k: n[k] for k in keep} for n in nights],
    }


def build_context(profile, house, stats, pressed_yesterday_at=None, outlook=None):
    room_low, breakdown = estimate_room_low(
        stats["outdoor_min_c"], house["heater"], house["floor"], house["insulation"]
    )
    target = (outlook or {}).get("target")
    if target:
        # The night the sentence is about, which is not always tonight.
        room_low, breakdown = estimate_room_low(
            target["outdoor_min_c"], house["heater"], house["floor"], house["insulation"]
        )
        stats = dict(stats, outdoor_min_c=target["outdoor_min_c"])
    ctx = {
        "parent_name": profile["name"],
        "age": profile["age"],
        "condition": profile["condition"],
        "city": profile["city"],
        "language": language_for_city(profile.get("city")),
        "pronoun": profile.get("pronoun", "her"),
        "outdoor_min_c": stats["outdoor_min_c"],
        "humidity_pct": stats["humidity_mean"],
        "wind_kmh": stats["wind_max_kmh"],
        "pm25": stats["pm25_mean"],
        "floor": house["floor"],
        "heater": house["heater"],
        "insulation": house["insulation"],
        "room_low_c": room_low,
        "estimate_breakdown": breakdown,
        "band": band_for(room_low),
        "thresholds": THRESHOLDS,
        "pressed_yesterday": bool(pressed_yesterday_at),
        "pressed_yesterday_at": pressed_yesterday_at,
        "is_estimate": True,
        "estimate_note": "estimated from the forecast and the house profile, not measured",
        "window": {"start": stats["window_start"], "end": stats["window_end"]},
    }
    if outlook:
        ctx.update({
            "target_night": target,
            "target_is_tonight": bool(outlook.get("target_is_tonight")),
            "tonight": outlook.get("tonight"),
            "nights": outlook.get("nights") or [],
            "bad_nights": outlook.get("bad_nights"),
            "horizon": outlook.get("horizon"),
            # Quiet: no night in the week is below the watch band. Nothing is wrong and
            # nothing is coming, so nothing is sent.
            "quiet": (outlook.get("bad_nights") or 0) == 0,
        })
    return ctx


def focus_tonight(ctx):
    """The escalation is about the night in progress, not the coldest night of the week."""
    out = dict(ctx)
    ton = ctx.get("tonight")
    if not ton:
        return out
    room, breakdown = estimate_room_low(ton["outdoor_min_c"], ctx["heater"], ctx["floor"], ctx["insulation"])
    band = band_for(room)
    out.update({
        "room_low_c": room,
        "outdoor_min_c": ton["outdoor_min_c"],
        "band": band,
        "estimate_breakdown": breakdown,
        "target_night": {"date": ton["date"], "label": "tonight", "weekday": ton["weekday"],
                         "room_low_c": room, "outdoor_min_c": ton["outdoor_min_c"], "band": band},
        "target_is_tonight": True,
    })
    return out


# ------------------------------------------------------------------ sentences
def _facts_line(ctx):
    heater = "heater on" if ctx["heater"] else "no heater"
    pressed = "pressed yesterday" if ctx["pressed_yesterday"] else "did not press yesterday"
    target = ctx.get("target_night") or {}
    night = ""
    if target:
        night = (f"The night this sentence is about is {target['label']} ({target['date']}, "
                 f"{target['weekday']}), the worst of the next {ctx.get('horizon') or 7} nights. ")
        tonight = ctx.get("tonight") or {}
        if not ctx.get("target_is_tonight") and tonight:
            night += (f"Tonight itself is only estimated at {tonight['room_low_c']} \u00b0C, "
                      f"which is not the night that matters. ")
    return (
        f"Parent {ctx['parent_name']}, age {ctx['age']}, has {ctx['condition']}. City {ctx['city']}. "
        f"{night}"
        f"Forecast overnight low for that night {ctx['outdoor_min_c']} \u00b0C, humidity {ctx['humidity_pct']}%, pm2.5 {ctx['pm25']}. "
        f"Room on floor {ctx['floor']}, {heater}, {ctx['insulation']} insulation. "
        f"Estimated room overnight low {ctx['room_low_c']} \u00b0C (an estimate, there is no sensor). "
        f"Clinical minimum for COPD is 18 \u00b0C. {pressed}."
    )


def compose_prompt(ctx, urgent=False, stage="nudge"):
    if urgent and stage == "second":
        return (
            "You write ONE sentence for an adult child about their elderly parent's bedroom. "
            "It is midnight. The 10pm message already went out and the parent still has not pressed. "
            "This is the second and last check of the night.\n"
            f"Facts: {_facts_line(ctx)}\n"
            "Rules: exactly one sentence. Under 25 words. Plain English. No preamble, no quotes, no emoji, "
            "no exclamation mark. It must be different from a repeat of the 10pm message: say this is the "
            "second check and that midnight has passed, say the room temperature is an estimate, and name one "
            "next step for the child that is not another reminder to the parent, such as going round or calling "
            "a neighbour. Use the estimated room overnight low exactly as given, as a number with one decimal "
            "place. Never give medical advice. Do not invent facts.\n"
            "Sentence:"
        )
    if urgent:
        return (
            "You write ONE sentence for an adult child about their elderly parent's bedroom tonight. "
            "It is 10pm and the parent has not pressed the warm button.\n"
            f"Facts: {_facts_line(ctx)}\n"
            "Rules: exactly one sentence. Under 25 words. Plain English. No preamble, no quotes, no emoji, "
            "no exclamation mark. Say the room temperature is an estimate. Say the parent has not pressed tonight. "
            "If the estimate is below 18 C name one action about the room; if it is at or above 18 C ask for a "
            "check-in call instead of a heating action. Use the estimated room overnight low exactly as given, "
            "as a number with one decimal place. Never give medical advice. Do not invent facts.\n"
            "Sentence:"
        )
    return (
        "You write ONE sentence for an adult child about their elderly parent's bedroom tonight.\n"
        f"Facts: {_facts_line(ctx)}\n"
        "Rules: exactly one sentence. Under 30 words. Plain English. No preamble, no quotes, no emoji, "
        "no exclamation mark. Say the room temperature is an estimate. If the estimate is below 18 C, "
        "name one concrete action. Use the estimated room overnight low exactly as given, as a number with "
        "one decimal place; never round it or invent a different number. Name the night the sentence is about: "
        "say 'tonight' only if it is tonight, otherwise say the weekday and the word night, for example "
        "'Thursday night'. Do not invent facts.\n"
        "Sentence:"
    )


def fallback_sentence(ctx, urgent=False, stage="nudge"):
    t = ctx["room_low_c"]
    name = ctx["parent_name"]
    obj = "him" if ctx["pronoun"] == "him" else "her"
    target = ctx.get("target_night") or {}
    when = "tonight" if (not target or ctx.get("target_is_tonight")) else target.get("label", "this week")
    later = "" if when == "tonight" else when.capitalize() + " is the cold one: "
    when2 = " tonight" if when == "tonight" else ""
    if urgent and stage == "second":
        return (f"Second check on {name} at midnight: still no press, the room is estimated at {t}\u00b0C, "
                f"so go round or call a neighbour rather than send another reminder.")
    if urgent:
        if t < THRESHOLDS["gold_2026_copd"]:
            return (f"No press from {name} by 10pm and the room is estimated at {t}\u00b0C, "
                    f"below the 18\u00b0C minimum for COPD, so call {obj} now.")
        if t < THRESHOLDS["osman_2008_copd"]:
            return (f"No press from {name} by 10pm; the room is estimated at {t}\u00b0C, just above the "
                    f"18\u00b0C minimum, so call {obj} to check the heater is on.")
        return (f"No press from {name} by 10pm; the room is estimated at {t}\u00b0C, above the 18\u00b0C "
                f"minimum, so a quick call to check {obj} is alright.")
    if ctx["band"] == "cold":
        action = "keep the heater on all night" if ctx["heater"] else "switch the heater on before bed"
        return f"{later}{name}'s room is estimated at {t}\u00b0C{when2}, below the 18\u00b0C minimum for COPD, so ask {obj} to {action}."
    if ctx["band"] == "watch":
        return f"{later}{name}'s room is estimated at {t}\u00b0C{when2}, just above the 18\u00b0C minimum for COPD, worth a call to check the heater."
    return f"{name}'s room is estimated at {t}\u00b0C tonight, above the 18\u00b0C minimum for COPD, nothing needed tonight."


def _valid_sentence(text, urgent=False, must_contain=None):
    """must_contain is a string, or a list of groups where each group is a tuple of alternatives."""
    t = " ".join(text.split())
    if not t:
        return False, "empty"
    if not t.rstrip().endswith((".", "!", "?")):
        return False, "truncated"
    if must_contain:
        groups = must_contain if isinstance(must_contain, list) else [must_contain]
        for group in groups:
            alts = group if isinstance(group, (list, tuple)) else (group,)
            if not any(str(a) in t for a in alts):
                return False, "missing " + str(alts[0])
    if len(t.split()) > (25 if urgent else 30):
        return False, "too long"
    if any(ch in t for ch in "\U0001F600\U0001F642\u2764\U0001F525\u26A0"):
        return False, "emoji"
    low = t.lower()
    for bad in ("sure,", "here is", "here's", "certainly", "as an ai"):
        if low.startswith(bad):
            return False, "preamble"
    # The guardrail covers Bedrock. Gemini and the template get the same rule here:
    # no clinical advice, in any provider's words.
    for bad in ("medication", "medicine", "inhaler", "dose", " mg", "prescription", "treatment",
                "manage her copd", "manage his copd", "manage the copd", "diagnos"):
        if bad in low:
            return False, "clinical advice"
    return True, "ok"


def _gemini_sentence(prompt, urgent, must_contain):
    """Gemini through the plain REST endpoint, no SDK."""
    import json as _json
    import urllib.request as _req
    errors = []
    for model in GEMINI_MODELS:
        body = _json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 600, "thinkingConfig": {"thinkingBudget": 0}},
        }).encode()
        url = ("https://generativelanguage.googleapis.com/v1beta/models/" + model +
               ":generateContent?key=" + GEMINI_API_KEY)
        try:
            r = _req.Request(url, data=body, headers={"Content-Type": "application/json"})
            with _req.urlopen(r, timeout=20) as resp:
                d = _json.loads(resp.read().decode())
            text = d["candidates"][0]["content"]["parts"][0]["text"].strip().strip('"').strip()
            ok, why = _valid_sentence(text, urgent, must_contain)
            if not ok:
                raise ValueError("invalid model output: " + why)
            return text, model
        except Exception as e:
            errors.append(f"{model}: {type(e).__name__}: {str(e)[:180]}")
    raise RuntimeError("; ".join(errors) if errors else "gemini not configured")


def generate_sentence(ctx, urgent=False, stage="nudge"):
    """Bedrock Nova, then Gemini, then the deterministic template.

    Every return records which provider actually wrote the sentence, so no screen
    can present one as the other.
    """
    started = time.time()
    prompt = compose_prompt(ctx, urgent, stage)
    must = [str(ctx["room_low_c"])]
    target = ctx.get("target_night") or {}
    if target and not ctx.get("target_is_tonight"):
        # A sentence about another night has to say which night it is about.
        alts = (target["weekday"], target["weekday"][:3])
        if target.get("label") == "tomorrow night":
            alts = alts + ("tomorrow",)
        must.append(alts)
    errors = []

    try:
        import boto3
    except Exception as e:  # pragma: no cover
        boto3 = None
        errors.append("boto3: " + str(e))

    if boto3:
        for region in BEDROCK_REGIONS:
            model = MODEL_BY_REGION.get(region, BEDROCK_MODEL)
            t0 = time.time()
            try:
                client = boto3.client("bedrock-runtime", region_name=region)
                resp = client.converse(
                    modelId=model,
                    messages=[{"role": "user", "content": [{"text": prompt}]}],
                    inferenceConfig={"maxTokens": 160, "temperature": 0.3, "topP": 0.9},
                    **({"guardrailConfig": {"guardrailIdentifier": GUARDRAIL_ID, "guardrailVersion": GUARDRAIL_VERSION}}
                       if GUARDRAIL_ID else {}),
                )
                text = resp["output"]["message"]["content"][0]["text"].strip().strip('"').strip()
                ok, why = _valid_sentence(text, urgent, must)
                if not ok:
                    raise ValueError("invalid model output: " + why)
                return text, {
                    "source": "bedrock", "model": model, "region": region,
                    "usage": resp.get("usage"), "latency_ms": int((time.time() - t0) * 1000),
                    "tried": errors,
                }
            except Exception as e:
                errors.append(f"bedrock {region}: {type(e).__name__}: {str(e)[:150]}")

    if GEMINI_API_KEY:
        t0 = time.time()
        try:
            text, model = _gemini_sentence(prompt, urgent, must)
            return text, {
                "source": "gemini", "model": model, "region": "generativelanguage",
                "latency_ms": int((time.time() - t0) * 1000), "tried": errors,
            }
        except Exception as e:
            errors.append("gemini: " + str(e)[:200])

    return fallback_sentence(ctx, urgent, stage), {
        "source": "fallback", "model": None, "region": None,
        "errors": errors, "error": errors[-1] if errors else "no provider",
        "latency_ms": int((time.time() - started) * 1000),
    }


# ------------------------------------------------------------------ the week
def build_week_context(profile, days):
    """Seven stored nights in, one plain summary out. Nothing is recomputed from the forecast."""
    nights = []
    for d in days:
        ctx = d.get("context") or {}
        if not ctx and not d.get("quiet"):
            continue
        nights.append({
            "date": d.get("date"),
            "room_low_c": ctx.get("room_low_c"),
            "band": ctx.get("band"),
            "target_night": (ctx.get("target_night") or {}).get("label"),
            "pressed": bool(d.get("pressed_at")),
            "nudged": bool(d.get("escalated_at")),
            "second": bool(d.get("escalation_second_at")),
            "quiet": bool(d.get("quiet")),
        })
    known = [n for n in nights if n["room_low_c"] is not None]
    coldest = min(known, key=lambda n: n["room_low_c"]) if known else None
    return {
        "parent_name": profile["name"],
        "pronoun": profile.get("pronoun", "her"),
        "nights": nights,
        "nights_known": len(known),
        "cold_nights": len([n for n in known if n["band"] == "cold"]),
        "watch_nights": len([n for n in known if n["band"] == "watch"]),
        "quiet_nights": len([n for n in nights if n["quiet"]]),
        "presses": len([n for n in nights if n["pressed"]]),
        "nudges": len([n for n in nights if n["nudged"]]),
        "seconds": len([n for n in nights if n["second"]]),
        "coldest_c": coldest["room_low_c"] if coldest else None,
        "coldest_date": coldest["date"] if coldest else None,
        "coldest_weekday": (datetime.strptime(coldest["date"], "%Y-%m-%d").strftime("%A") if coldest else None),
        "threshold_c": THRESHOLDS["gold_2026_copd"],
        "is_estimate": True,
    }


def week_facts(w):
    coldest = (f"coldest night {w['coldest_weekday']} at {w['coldest_c']} \u00b0C estimated"
               if w["coldest_c"] is not None else "no room estimate stored")
    return (f"Parent {w['parent_name']}. Last {w['nights_known']} nights stored. "
            f"{w['cold_nights']} below the 18 \u00b0C minimum, {w['watch_nights']} in the watch band. "
            f"{coldest}. Pressed the button on {w['presses']} of them. "
            f"Ladder fired {w['nudges']} times, second check {w['seconds']} times. "
            f"{w['quiet_nights']} quiet nights with nothing sent.")


def week_prompt(w):
    return ("You write ONE sentence for an adult child summarising their elderly parent's last seven nights.\n"
            f"Facts: {week_facts(w)}\n"
            "Rules: exactly one sentence. Under 35 words. Plain English, no preamble, no quotes, no emoji. "
            "Say the room temperature is an estimate. Name the coldest night and its number exactly as given, "
            "with one decimal place. If the ladder fired, say so plainly. If nothing happened, say the week was quiet. "
            "Never give medical advice. Do not invent facts.\n"
            "Sentence:")


def _times(n):
    return {0: "never", 1: "once", 2: "twice"}.get(n, f"{n} times")


def fallback_week(w):
    """Plain, specific, and honest about how little is stored when the week is young."""
    name = w["parent_name"]
    n = w["nights_known"]
    if n == 0:
        return f"No nights stored for {name} yet, so there is nothing to summarise."
    coldest = (f"the coldest was {w['coldest_weekday']} at an estimated {w['coldest_c']}\u00b0C"
               if w["coldest_c"] is not None else "no estimate stored")
    if n == 1:
        press = "and she pressed" if w["presses"] else "with no press"
        ladder = (f", and the ladder fired {_times(w['nudges'])}" if w["nudges"] else "")
        return (f"One night stored so far: {w['coldest_weekday']}, an estimated {w['coldest_c']}\u00b0C, "
                f"{press}{ladder}.")
    cold = (f"{w['cold_nights']} of {n} nights below the 18\u00b0C minimum" if w["cold_nights"]
            else (f"{w['watch_nights']} of {n} nights in the watch band, none below 18\u00b0C" if w["watch_nights"]
                  else f"none of the {n} nights below the watch band"))
    press = (f"{name} pressed on {w['presses']} of them" if w["presses"]
             else f"{name} did not press on any of them")
    ladder = ""
    if w["nudges"] or w["seconds"]:
        ladder = f", the ladder fired {_times(w['nudges'])}"
        if w["seconds"]:
            ladder += f" and the second check {_times(w['seconds'])}"
    return f"This week: {cold}, {coldest}, {press}{ladder}."


def generate_week_sentence(w):
    """Same order as the daily sentence: Bedrock, then Gemini, then the template."""
    prompt = week_prompt(w)
    must = [str(w["coldest_c"])] if w["coldest_c"] is not None else None
    errors = []
    try:
        import boto3
    except Exception:
        boto3 = None
    if boto3:
        for region in BEDROCK_REGIONS:
            model = MODEL_BY_REGION.get(region, BEDROCK_MODEL)
            try:
                client = boto3.client("bedrock-runtime", region_name=region)
                resp = client.converse(
                    modelId=model,
                    messages=[{"role": "user", "content": [{"text": prompt}]}],
                    inferenceConfig={"maxTokens": 180, "temperature": 0.3, "topP": 0.9},
                    **({"guardrailConfig": {"guardrailIdentifier": GUARDRAIL_ID, "guardrailVersion": GUARDRAIL_VERSION}}
                       if GUARDRAIL_ID else {}),
                )
                text = resp["output"]["message"]["content"][0]["text"].strip().strip('"').strip()
                ok, why = _valid_sentence(text, False, must)
                if not ok:
                    raise ValueError("invalid model output: " + why)
                return text, {"source": "bedrock", "model": model, "region": region, "tried": errors}
            except Exception as e:
                errors.append(f"bedrock {region}: {type(e).__name__}: {str(e)[:120]}")
    if GEMINI_API_KEY:
        try:
            text, model = _gemini_sentence(prompt, False, must)
            return text, {"source": "gemini", "model": model, "region": "generativelanguage", "tried": errors}
        except Exception as e:
            errors.append("gemini: " + str(e)[:160])
    return fallback_week(w), {"source": "fallback", "errors": errors, "error": errors[-1] if errors else "no provider"}


# ---------------------------------------------------------------------- voice
REMINDER_TEXT_EN = {
    "escalation": "{name}, your room is estimated at {t} degrees tonight. Please switch the heater on and keep the room warm.",
    "escalation_second": "{name}, this is the second check, it is past midnight and you have not pressed. The room is estimated at {t} degrees. If you are awake, please press the button or say that you are warm.",
    "morning": "{name}, your room is estimated at {t} degrees tonight.",
}


def reminder_text_en(ctx, kind="escalation"):
    return REMINDER_TEXT_EN[kind].format(name=ctx["parent_name"], t=ctx["room_low_c"])


def synthesize_reminder(ctx, lang, kind="escalation"):
    """Polly mp3 for the parent's language, with the real language of the audio recorded.

    Text on the parent's screen is always translated by Amazon Translate. Audio is
    Polly, which on this account only has a real voice for Hindi and Marathi; other
    languages get the Hindi voice and the screen says so.
    """
    import boto3
    english = reminder_text_en(ctx, kind)
    try:
        text_local = translate_text(english, lang)
    except Exception as e:
        text_local = english
        translate_error = f"{type(e).__name__}: {str(e)[:160]}"
    else:
        translate_error = None

    spoken_lang = lang if lang in VOICES else "hi"
    spoken_text = text_local if spoken_lang == lang else None
    if spoken_text is None:
        try:
            spoken_text = translate_text(english, "hi")
        except Exception:
            spoken_text = english

    client = boto3.client("polly", region_name=POLLY_REGION)
    tried = []
    for code in [spoken_lang]:
        v = VOICES[code]
        try:
            r = client.synthesize_speech(Text=spoken_text, VoiceId=v["voice_id"], LanguageCode=v["language_code"],
                                         OutputFormat="mp3", Engine=v["engine"])
            audio = r["AudioStream"].read()
            tried.append({"lang": code, "bytes": len(audio), "bytes_per_char": round(len(audio) / max(1, len(spoken_text)), 1)})
            if len(audio) > 150 * len(spoken_text):
                return audio, {
                    "lang": lang, "voice_lang": code, "voice_label": v["label"],
                    "text": text_local, "spoken_text": spoken_text, "bytes": len(audio),
                    "fallback": code != lang, "tried": tried, "translate_error": translate_error,
                }
        except Exception as e:
            tried.append({"lang": code, "error": f"{type(e).__name__}: {str(e)[:160]}"})
    return None, {"lang": lang, "voice_lang": None, "text": text_local, "spoken_text": spoken_text,
                  "tried": tried, "error": "no usable audio", "translate_error": translate_error}
