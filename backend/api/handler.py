"""Warmcheck API: the two screens, the press, the audio, and the demo triggers.

Routes (API Gateway HTTP API, payload v2):
  GET  /                     child screen
  GET  /parent               parent screen
  GET  /api/state            everything both screens render
  POST /api/press            parent pressed "I'm warm"
  GET  /api/audio            the escalation voice reminder (mp3)
  GET  /api/runs             recent job runs
  POST /api/demo/morning     run the real 6am job now
  POST /api/demo/escalate    start the real 10pm Step Functions escalation now
  POST /api/demo/reset       clear today's press + escalation (demo only)
  GET  /api/health
"""
import base64
import json
import os
import urllib.request
from datetime import datetime, timedelta

import time

import boto3

import store
from warmcheck_core import (IST, LANGUAGE_NAME, THRESHOLDS, build_week_context, date_str, geocode_city,
                            generate_week_sentence, iso, language_for_city, now_ist, translate_text)

MORNING_FN = os.environ.get("MORNING_FUNCTION", "")
VOICE_BUCKET = os.environ.get("VOICE_BUCKET", "")
VOICE_PREFIX = "voice/"

# Amazon Transcribe takes a language code per job. One code per parent language.
TRANSCRIBE_LANG = {"hi": "hi-IN", "ta": "ta-IN", "bn": "bn-IN", "ml": "ml-IN", "kn": "kn-IN",
                   "te": "te-IN", "gu": "gu-IN", "pa": "pa-IN", "mr": "mr-IN"}
# The only thing the parent has to say. Matched in their own language and in English.
WARM_WORDS = {
    "hi": ["गरम", "गर्म", "garam"], "mr": ["गरम", "garam"], "bn": ["গরম", "gorom"],
    "ta": ["சூட", "sudu", "soodu", "sūṭu"], "ml": ["ചൂട", "choodu"], "kn": ["ಬಿಸಿ", "bisi"],
    "te": ["వేడి", "vedi"], "gu": ["ગરમ", "garam"], "pa": ["ਗਰਮ", "garam"],
    "en": ["warm", "hot"],
}
CDN_URL = os.environ.get("CDN_URL", "")
SFN_ARN = os.environ.get("STATE_MACHINE_ARN", "")
DEFAULT_PARENT = os.environ.get("DEFAULT_PARENT", "amma")
WEB = os.path.join(os.path.dirname(__file__), "web")



try:  # X-Ray: subsegments for DynamoDB, Polly, Translate, Location and Bedrock
    from aws_xray_sdk.core import patch_all
    patch_all()
except Exception:
    pass

def response(code, body, ctype="application/json", is_b64=False):
    if not isinstance(body, str):
        body = json.dumps(body, default=str)
    return {
        "statusCode": code,
        "headers": {"content-type": ctype, "cache-control": "no-store"},
        "body": body,
        "isBase64Encoded": is_b64,
    }


def page(name):
    with open(os.path.join(WEB, name), "r", encoding="utf-8") as f:
        return f.read().replace("__API_BASE__", "")


def state(pid):
    profile = store.get_profile(pid)
    if not profile:
        return None
    house = store.get_house(pid)
    today = date_str()
    day = store.get_day(pid, today) or {}
    yday = store.yesterday_day(pid) or {}
    ctx = day.get("context") or {}
    return {
        "date": today,
        "now": iso(now_ist()),
        "parent": {
            "id": pid, "name": profile["name"], "age": profile["age"],
            "condition": profile["condition"], "city": profile["city"],
            "language": language_for_city(profile["city"]),
            "language_name": LANGUAGE_NAME.get(language_for_city(profile["city"]), "Hindi"),
        },
        "house": house,
        "sentence": {
            "text": day.get("sentence"),
            "source": (day.get("sentence_meta") or {}).get("source"),
            "model": (day.get("sentence_meta") or {}).get("model"),
            "region": (day.get("sentence_meta") or {}).get("region"),
            "latency_ms": (day.get("sentence_meta") or {}).get("latency_ms"),
            "error": (day.get("sentence_meta") or {}).get("error"),
            "generated_at": day.get("generated_at"),
        },
        "estimate": {
            "is_estimate": True,
            "room_low_c": ctx.get("room_low_c"),
            "outdoor_min_c": ctx.get("outdoor_min_c"),
            "humidity_pct": ctx.get("humidity_pct"),
            "pm25": ctx.get("pm25"),
            "wind_kmh": ctx.get("wind_kmh"),
            "band": ctx.get("band"),
            "breakdown": ctx.get("estimate_breakdown"),
            "window": ctx.get("window"),
            "thresholds": THRESHOLDS,
            "target_night": ctx.get("target_night"),
            "target_is_tonight": ctx.get("target_is_tonight"),
        },
        "outlook": {
            "target": (day.get("outlook") or {}).get("target"),
            "tonight": (day.get("outlook") or {}).get("tonight"),
            "target_is_tonight": (day.get("outlook") or {}).get("target_is_tonight"),
            "bad_nights": (day.get("outlook") or {}).get("bad_nights"),
            "horizon": (day.get("outlook") or {}).get("horizon"),
            "nights": (day.get("outlook") or {}).get("nights") or [],
        },
        "quiet": {"is_quiet": bool(day.get("quiet")), "reason": (day.get("context") or {}).get("quiet") and
                  "every night in the forecast is estimated above the watch band"},
        "pressed": {"at": day.get("pressed_at")},
        "pressed_yesterday": {"at": yday.get("pressed_at")},
        "escalated": {
            "at": day.get("escalated_at"),
            "sentence": day.get("escalation_sentence"),
            "source": (day.get("escalation_meta") or {}).get("source"),
            "text_local": (day.get("audio_meta") or {}).get("text"),
            "voice_lang": (day.get("audio_meta") or {}).get("voice_lang"),
            "voice_label": (day.get("audio_meta") or {}).get("voice_label"),
            "spoken_text": (day.get("audio_meta") or {}).get("spoken_text"),
            "language": ctx.get("language"),
            "language_name": LANGUAGE_NAME.get(ctx.get("language") or "hi"),
            "has_audio": bool(day.get("audio_b64")),
            "fallback_voice": (day.get("audio_meta") or {}).get("fallback"),
        },
        "escalated_second": {
            "at": day.get("escalation_second_at"),
            "sentence": day.get("escalation_second_sentence"),
            "source": (day.get("escalation_second_meta") or {}).get("source"),
            "text_local": (day.get("audio_second_meta") or {}).get("text"),
            "voice_label": (day.get("audio_second_meta") or {}).get("voice_label"),
            "has_audio": bool(day.get("audio_second_b64")),
            "fallback_voice": (day.get("audio_second_meta") or {}).get("fallback"),
            "language_name": LANGUAGE_NAME.get(ctx.get("language") or "hi"),
        },
        "runs": store.recent_runs(6),
    }


def _norm(t):
    return " ".join((t or "").lower().split())


# "I am not warm" contains the word for warm. A negation in the same breath means
# no press: the button is the safe default, never a wrong one.
NEGATIONS = {
    "hi": ["नहीं", "nahi"], "mr": ["नाही", "nahi"], "bn": ["না", "na "],
    "ta": ["இல்ல", "illai"], "ml": ["ഇല്ല", "illa"], "kn": ["ಇಲ್ಲ", "illa"],
    "te": ["లేదు", "ledu"], "gu": ["નથી", "nathi"], "pa": ["ਨਹੀਂ", "nahi"],
    "en": ["not", "don't", "dont", "never"],
}


def _is_warm(transcript, lang):
    t = _norm(transcript)
    for w in NEGATIONS.get(lang, []) + NEGATIONS["en"]:
        if w and w.lower() in t:
            return False, "negated: " + w
    words = list(WARM_WORDS.get(lang, [])) + WARM_WORDS["en"]
    for w in words:
        if w and w.lower() in t:
            return True, w
    return False, None


def _transcribe(audio, media_format, lang_code, pid):
    """One short clip through Amazon Transcribe. Returns (transcript, detail)."""
    s3 = boto3.client("s3")
    tr = boto3.client("transcribe")
    stamp = int(time.time() * 1000)
    key = "%s%s-%d.%s" % (VOICE_PREFIX, pid, stamp, media_format)
    job = "warmcheck-%s-%d" % (pid, stamp)
    s3.put_object(Bucket=VOICE_BUCKET, Key=key, Body=audio,
                  ContentType="audio/webm" if media_format == "webm" else "audio/mpeg")
    started = time.time()
    tr.start_transcription_job(
        TranscriptionJobName=job,
        Media={"MediaFileUri": "s3://%s/%s" % (VOICE_BUCKET, key)},
        MediaFormat=media_format,
        LanguageCode=lang_code,
    )
    status = None
    deadline = started + 16
    while time.time() < deadline:
        d = tr.get_transcription_job(TranscriptionJobName=job)["TranscriptionJob"]
        status = d["TranscriptionJobStatus"]
        if status in ("COMPLETED", "FAILED"):
            break
        time.sleep(1.2)
    transcript, detail = "", {"job": job, "status": status, "language_code": lang_code}
    if status == "COMPLETED":
        # Transcribe writes the transcript to its own bucket and hands back a signed URL.
        with urllib.request.urlopen(d["Transcript"]["TranscriptFileUri"], timeout=10) as tr_resp:
            body = json.loads(tr_resp.read().decode())
        transcript = (body["results"]["transcripts"] or [{}])[0].get("transcript", "")
    elif status == "FAILED":
        detail["failure"] = (d.get("FailureReason") or "")[:200]
    detail["seconds"] = round(time.time() - started, 1)
    # Leave nothing behind: the clip and the job both go.
    for fn in (lambda: s3.delete_object(Bucket=VOICE_BUCKET, Key=key),
               lambda: tr.delete_transcription_job(TranscriptionJobName=job)):
        try:
            fn()
        except Exception:
            pass
    return transcript, detail


def handler(event, context):
    http = (event.get("requestContext") or {}).get("http") or {}
    method = http.get("method", "GET")
    path = event.get("rawPath", "/")
    qs = event.get("queryStringParameters") or {}
    pid = qs.get("parent") or DEFAULT_PARENT

    if path in ("/", "/child", "/index.html"):
        if CDN_URL:
            return {"statusCode": 302, "headers": {"location": CDN_URL.rstrip("/") + "/index.html", "cache-control": "no-store"}, "body": ""}
        return response(200, page("child.html"), "text/html; charset=utf-8")
    if path in ("/parent", "/parent.html"):
        if CDN_URL:
            return {"statusCode": 302, "headers": {"location": CDN_URL.rstrip("/") + "/parent.html", "cache-control": "no-store"}, "body": ""}
        return response(200, page("parent.html"), "text/html; charset=utf-8")
    if path == "/api/health":
        return response(200, {"ok": True, "at": iso(now_ist())})

    if path == "/api/state":
        s = state(pid)
        if not s:
            return response(404, {"error": "unknown parent", "parent": pid})
        return response(200, s)

    if path == "/api/press" and method == "POST":
        today = date_str()
        day = store.get_day(pid, today) or {}
        if day.get("pressed_at"):
            return response(200, {"pressed": True, "already": True, "at": day["pressed_at"], "state": state(pid)})
        at = iso(now_ist())
        store.put_day(pid, today, pressed_at=at)
        store.record_run("press", "ok", {"parent_id": pid, "at": at})
        return response(200, {"pressed": True, "at": at, "state": state(pid)})

    if path == "/api/voice" and method == "POST":
        profile = store.get_profile(pid)
        if not profile:
            return response(404, {"error": "unknown parent"})
        lang = language_for_city(profile["city"])
        try:
            body = json.loads(event.get("body") or "{}")
            raw = body.get("audio_b64") or ""
            if event.get("isBase64Encoded") and not raw:
                raw = event["body"]
            audio = base64.b64decode(raw)
        except Exception as e:
            return response(400, {"error": "bad audio payload", "detail": str(e)[:120]})
        if len(audio) < 600:
            return response(400, {"error": "clip too short", "bytes": len(audio)})
        fmt = "webm" if str(body.get("format", "webm")).lower().startswith("webm") else "mp3"
        try:
            transcript, detail = _transcribe(audio, fmt, TRANSCRIBE_LANG.get(lang, "hi-IN"), pid)
        except Exception as e:
            return response(502, {"error": "transcribe failed", "detail": f"{type(e).__name__}: {str(e)[:200]}"})
        matched, word = _is_warm(transcript, lang)
        out = {"transcript": transcript, "matched": matched, "word": word,
               "language": lang, "transcribe": detail, "bytes": len(audio)}
        if matched:
            today = date_str()
            day = store.get_day(pid, today) or {}
            if day.get("pressed_at"):
                out.update({"pressed": True, "already": True, "at": day["pressed_at"]})
            else:
                at = iso(now_ist())
                store.put_day(pid, today, pressed_at=at, pressed_by="voice")
                store.record_run("press", "ok", {"parent_id": pid, "at": at, "by": "voice",
                                                 "transcript": transcript[:120], "seconds": detail.get("seconds")})
                out.update({"pressed": True, "at": at})
        out["state"] = state(pid)
        return response(200, out)

    if path == "/api/weekly":
        profile = store.get_profile(pid)
        if not profile:
            return response(404, {"error": "unknown parent", "parent": pid})
        days = store.recent_days(pid, 7)
        w = build_week_context(profile, days)
        text, meta = generate_week_sentence(w)
        return response(200, {
            "parent": {"id": pid, "name": profile["name"], "city": profile["city"],
                       "language": language_for_city(profile["city"]),
                       "language_name": LANGUAGE_NAME.get(language_for_city(profile["city"]), "Hindi")},
            "sentence": {"text": text, "source": meta.get("source"), "model": meta.get("model"),
                         "error": meta.get("error"), "generated_at": iso(now_ist())},
            "week": w,
            "nights": w["nights"],
        })

    if path == "/api/parents" and method == "POST":
        try:
            body = json.loads(event.get("body") or "{}")
        except Exception as e:
            return response(400, {"error": "bad json", "detail": str(e)[:120]})
        name = " ".join(str(body.get("name") or "").split())
        city = " ".join(str(body.get("city") or "").split())
        if not name or not city:
            return response(400, {"error": "name and city are required"})
        slug = "".join(ch for ch in name.lower().replace(" ", "-") if ch.isalnum() or ch == "-")[:24]
        if not slug:
            return response(400, {"error": "name must contain letters"})
        try:
            lat, lon, label = geocode_city(city)
        except Exception as e:
            return response(422, {"error": "could not find that city", "detail": str(e)[:160], "city": city})
        # Location Service fuzzy-matches anything, so a nonsense city comes back as a real
        # place in another country. Only accept a result that names the city that was typed.
        typed = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in city.lower()).split()
        found = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in (label or "").lower()).split()
        if not typed or not (all(t in found for t in typed) or typed[0] in found):
            return response(422, {"error": "could not find that city", "city": city, "place": label,
                                  "detail": "the place index matched " + str(label) + ", which does not name " + city})
        try:
            floor = max(0, min(3, int(body.get("floor", 0))))
        except Exception:
            floor = 0
        try:
            age = max(50, min(110, int(body.get("age") or 75)))
        except Exception:
            age = 75
        insulation = str(body.get("insulation") or "average").lower()
        if insulation not in ("good", "average", "poor"):
            insulation = "average"
        profile = {
            "pk": "PARENT#" + slug, "sk": "PROFILE", "parent_id": slug, "name": name, "age": age,
            "condition": " ".join(str(body.get("condition") or "COPD").split())[:40] or "COPD",
            "city": city, "pronoun": str(body.get("pronoun") or "her"),
            "child_name": " ".join(str(body.get("child_name") or "").split())[:40],
            "lat": lat, "lon": lon, "place_label": label, "created_at": iso(now_ist()),
        }
        house = {"pk": "PARENT#" + slug, "sk": "HOUSE", "parent_id": slug, "floor": floor,
                 "heater": bool(body.get("heater")), "insulation": insulation}
        store.put(profile)
        store.put(house)
        store.record_run("onboard", "ok", {"parent_id": slug, "city": city, "place": label})
        return response(200, {"created": True, "parent_id": slug, "place": label,
                              "language": language_for_city(city), "state": state(slug)})

    if path == "/api/audio":
        day = store.get_day(pid, date_str()) or {}
        second = (qs.get("stage") or "") == "second"
        audio = day.get("audio_second_b64") if second else day.get("audio_b64")
        if not audio:
            return response(404, {"error": "no voice reminder today"})
        return response(200, audio, "audio/mpeg", is_b64=True)

    if path == "/api/labels":
        profile = store.get_profile(pid)
        if not profile:
            return response(404, {"error": "unknown parent"})
        lang = language_for_city(profile["city"])
        out = {}
        for key, text in (("press", "I'm warm"), ("sub", "Tap once tonight, when your room is warm."),
                          ("saved", "Saved"), ("say", "Say it instead"),
                          ("listening", "Listening"), ("heard", "I heard"),
                          ("nope", "I did not catch that, tap the button")):
            try:
                out[key] = translate_text(text, lang)
            except Exception:
                out[key] = text
        return response(200, {"language": lang, "language_name": LANGUAGE_NAME.get(lang, "Hindi"), "labels": out})

    if path == "/api/runs":
        return response(200, {"runs": store.recent_runs(12)})

    if path == "/api/demo/morning" and method == "POST":
        lam = boto3.client("lambda")
        r = lam.invoke(FunctionName=MORNING_FN, InvocationType="RequestResponse",
                       Payload=json.dumps({"source": "demo", "parentId": pid}).encode())
        payload = json.loads(r["Payload"].read().decode() or "{}")
        if r.get("FunctionError"):
            return response(500, {"error": "morning job failed", "detail": payload})
        return response(200, {"ran": payload, "state": state(pid)})

    if path == "/api/demo/escalate" and method == "POST":
        sfn = boto3.client("stepfunctions")
        stage = qs.get("stage") or "nudge"
        ex = sfn.start_execution(
            stateMachineArn=SFN_ARN,
            name="demo-%s-%d" % (date_str().replace("-", ""), int(now_ist().timestamp())),
            input=json.dumps({"parentId": pid, "source": "demo", "stage": stage,
                              "parentIds": [pid]}),
        )
        return response(200, {"started": True, "executionArn": ex["executionArn"], "startedAt": iso(now_ist())})

    if path == "/api/demo/reset" and method == "POST":
        today = date_str()
        day = store.get_day(pid, today) or {}
        for k in ("pressed_at", "pressed_by", "escalated_at", "escalation_sentence", "escalation_meta",
                  "audio_b64", "audio_meta", "escalation_second_at", "escalation_second_sentence",
                  "escalation_second_meta", "audio_second_b64", "audio_second_meta"):
            day.pop(k, None)
        day.update({"pk": "PARENT#" + pid, "sk": "DAY#" + today, "date": today})
        store.put(day)
        return response(200, {"reset": True, "state": state(pid)})

    return response(404, {"error": "not found", "path": path, "method": method})
