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

# Clinical thresholds. Every one of these is quoted in docs/sources.md and
# shown in the UI where it is used.
THRESHOLDS = {
    "gold_2026_copd": 18.0,      # GOLD 2026 report, p.56: bedroom >18C in cold weather for COPD
    "who_housing": 18.0,         # WHO housing and health guidelines: 18C minimum, higher for older/cardiorespiratory
    "mu_2017_copd": 18.2,        # Mu et al 2017, 106 COPD patients: >=18.2C and RH <70%
    "mu_2017_rh_max": 70.0,
    "osman_2008_copd": 21.0,     # Osman et al 2008: >=9h/day at >=21C -> better health status
}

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


# --------------------------------------------------------------------- weather
def _get_json(url, timeout=9):
    req = urllib.request.Request(url, headers={"User-Agent": "warmcheck/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def fetch_forecast(lat, lon, tz="Asia/Kolkata"):
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon,
        "hourly": "temperature_2m,relative_humidity_2m,wind_speed_10m",
        "daily": "sunrise,sunset,temperature_2m_min",
        "timezone": tz, "forecast_days": 2,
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


def build_context(profile, house, stats, pressed_yesterday_at=None):
    room_low, breakdown = estimate_room_low(
        stats["outdoor_min_c"], house["heater"], house["floor"], house["insulation"]
    )
    return {
        "parent_name": profile["name"],
        "age": profile["age"],
        "condition": profile["condition"],
        "city": profile["city"],
        "language": profile.get("language", "hi"),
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


# ------------------------------------------------------------------ sentences
def _facts_line(ctx):
    heater = "heater on" if ctx["heater"] else "no heater"
    pressed = "pressed yesterday" if ctx["pressed_yesterday"] else "did not press yesterday"
    return (
        f"Parent {ctx['parent_name']}, age {ctx['age']}, has {ctx['condition']}. City {ctx['city']}. "
        f"Forecast overnight low {ctx['outdoor_min_c']} C, humidity {ctx['humidity_pct']}%, pm2.5 {ctx['pm25']}. "
        f"Room on floor {ctx['floor']}, {heater}, {ctx['insulation']} insulation. "
        f"Estimated room overnight low {ctx['room_low_c']} C (an estimate, there is no sensor). "
        f"Clinical minimum for COPD is 18 C. {pressed}."
    )


def compose_prompt(ctx, urgent=False):
    if urgent:
        return (
            "You write ONE sentence for an adult child about their elderly parent's bedroom tonight. "
            "It is 10pm and the parent has not pressed the warm button.\n"
            f"Facts: {_facts_line(ctx)}\n"
            "Rules: exactly one sentence. Under 25 words. Plain English. No preamble, no quotes, no emoji, "
            "no exclamation mark. Say the room temperature is an estimate. Say the parent has not pressed tonight. "
            "Name one concrete action for the child. Do not invent facts.\n"
            "Sentence:"
        )
    return (
        "You write ONE sentence for an adult child about their elderly parent's bedroom tonight.\n"
        f"Facts: {_facts_line(ctx)}\n"
        "Rules: exactly one sentence. Under 30 words. Plain English. No preamble, no quotes, no emoji, "
        "no exclamation mark. Say the room temperature is an estimate. If the estimate is below 18 C, "
        "name one concrete action. Do not invent facts.\n"
        "Sentence:"
    )


def fallback_sentence(ctx, urgent=False):
    t = ctx["room_low_c"]
    name = ctx["parent_name"]
    obj = "him" if ctx["pronoun"] == "him" else "her"
    if urgent:
        return (
            f"No press from {name} by 10pm and the room is estimated at {t}\u00b0C, "
            f"{'below' if t < 18 else 'near'} the 18\u00b0C minimum for COPD, so call {obj} now."
        )
    if ctx["band"] == "cold":
        action = "keep the heater on all night" if ctx["heater"] else "switch the heater on before bed"
        return f"{name}'s room is estimated at {t}\u00b0C tonight, below the 18\u00b0C minimum for COPD, so ask {obj} to {action}."
    if ctx["band"] == "watch":
        return f"{name}'s room is estimated at {t}\u00b0C tonight, just above the 18\u00b0C minimum for COPD, worth a call to check the heater."
    return f"{name}'s room is estimated at {t}\u00b0C tonight, above the 18\u00b0C minimum for COPD, nothing needed tonight."


def _valid_sentence(text, urgent=False):
    t = " ".join(text.split())
    if not t:
        return False, "empty"
    if len(t.split()) > (25 if urgent else 30):
        return False, "too long"
    if any(ch in t for ch in "\U0001F600\U0001F642\u2764\U0001F525\u26A0"):
        return False, "emoji"
    low = t.lower()
    for bad in ("sure,", "here is", "here's", "certainly", "as an ai"):
        if low.startswith(bad):
            return False, "preamble"
    return True, "ok"


def generate_sentence(ctx, urgent=False):
    """Bedrock Nova first, deterministic string if every region refuses.

    The account's Bedrock access can be gated ("your account is currently being
    verified"), so each region is tried once and the failure of every region is
    recorded with the sentence. The fallback is a plain template: same facts,
    no model.
    """
    started = time.time()
    errors = []
    try:
        import boto3
    except Exception as e:  # pragma: no cover
        return fallback_sentence(ctx, urgent), {"source": "fallback", "errors": [str(e)], "latency_ms": 0}
    prompt = compose_prompt(ctx, urgent)
    for region in BEDROCK_REGIONS:
        model = MODEL_BY_REGION.get(region, BEDROCK_MODEL)
        t0 = time.time()
        try:
            client = boto3.client("bedrock-runtime", region_name=region)
            resp = client.converse(
                modelId=model,
                messages=[{"role": "user", "content": [{"text": prompt}]}],
                inferenceConfig={"maxTokens": 160, "temperature": 0.3, "topP": 0.9},
            )
            text = resp["output"]["message"]["content"][0]["text"].strip().strip('"').strip()
            ok, why = _valid_sentence(text, urgent)
            if not ok:
                raise ValueError("invalid model output: " + why)
            return text, {
                "source": "bedrock",
                "model": model,
                "region": region,
                "usage": resp.get("usage"),
                "latency_ms": int((time.time() - t0) * 1000),
                "tried": errors,
            }
        except Exception as e:
            errors.append(f"{region}: {type(e).__name__}: {str(e)[:180]}")
    return fallback_sentence(ctx, urgent), {
        "source": "fallback",
        "model": None,
        "region": None,
        "errors": errors,
        "error": errors[-1] if errors else "unknown",
        "latency_ms": int((time.time() - started) * 1000),
    }


# ---------------------------------------------------------------------- voice
VOICE = {
    "hi": {"voice_id": "Kajal", "language_code": "hi-IN", "engine": "neural", "label": "Hindi"},
    "ta": {"voice_id": "Kajal", "language_code": "ta-IN", "engine": "neural", "label": "Tamil"},
}

REMINDER_TEXT = {
    "hi": "{name}, आज रात आपका कमरा लगभग {t} डिग्री तक ठंडा हो सकता है। कृपया हीटर चालू करके कमरा गर्म रखें।",
    "ta": "{name}, இன்று இரவு உங்கள் அறை சுமார் {t} டிகிரி வரை குளிராக இருக்கும். தயவுசெய்து ஹீட்டரை இயக்கி வைத்துக் கொள்ளுங்கள்.",
}


def reminder_text(ctx, lang):
    return REMINDER_TEXT.get(lang, REMINDER_TEXT["hi"]).format(name=ctx["parent_name"], t=ctx["room_low_c"])


def synthesize_reminder(ctx, lang):
    """Polly mp3 bytes. Tamil is attempted and falls back to Hindi when the voice returns no audio."""
    import boto3
    client = boto3.client("polly", region_name=POLLY_REGION)
    tried = []
    order = [lang] + (["hi"] if lang != "hi" else [])
    for code in order:
        v = VOICE[code]
        text = reminder_text(ctx, code)
        try:
            r = client.synthesize_speech(
                Text=text, VoiceId=v["voice_id"], LanguageCode=v["language_code"],
                OutputFormat="mp3", Engine=v["engine"],
            )
            audio = r["AudioStream"].read()
            tried.append({"lang": code, "bytes": len(audio), "bytes_per_char": round(len(audio) / max(1, len(text)), 1)})
            # A real rendering of a sentence runs at roughly 300-450 bytes of mp3 per
            # character. The Tamil voice on this account returns about 100, i.e. it
            # clips the sentence, so it is treated as unusable and Hindi is used.
            if len(audio) > 150 * len(text):
                return audio, {"lang": code, "text": text, "bytes": len(audio), "voice": v, "tried": tried, "fallback": code != lang}
        except Exception as e:
            tried.append({"lang": code, "error": f"{type(e).__name__}: {str(e)[:160]}"})
    return None, {"lang": None, "tried": tried, "error": "no usable audio"}
