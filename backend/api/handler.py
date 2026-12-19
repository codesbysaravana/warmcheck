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
from datetime import datetime, timedelta

import boto3

import store
from warmcheck_core import IST, LANGUAGE_NAME, THRESHOLDS, date_str, iso, language_for_city, now_ist, translate_text

MORNING_FN = os.environ.get("MORNING_FUNCTION", "")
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
        "runs": store.recent_runs(6),
    }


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

    if path == "/api/audio":
        day = store.get_day(pid, date_str()) or {}
        audio = day.get("audio_b64")
        if not audio:
            return response(404, {"error": "no voice reminder today"})
        return response(200, audio, "audio/mpeg", is_b64=True)

    if path == "/api/labels":
        profile = store.get_profile(pid)
        if not profile:
            return response(404, {"error": "unknown parent"})
        lang = language_for_city(profile["city"])
        out = {}
        for key, text in (("press", "I'm warm"), ("sub", "Tap once tonight, when your room is warm."), ("saved", "Saved")):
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
        ex = sfn.start_execution(
            stateMachineArn=SFN_ARN,
            name="demo-%s-%d" % (date_str().replace("-", ""), int(now_ist().timestamp())),
            input=json.dumps({"parentId": pid, "source": "demo"}),
        )
        return response(200, {"started": True, "executionArn": ex["executionArn"], "startedAt": iso(now_ist())})

    if path == "/api/demo/reset" and method == "POST":
        today = date_str()
        day = store.get_day(pid, today) or {}
        for k in ("pressed_at", "escalated_at", "escalation_sentence", "escalation_meta", "audio_b64", "audio_meta"):
            day.pop(k, None)
        day.update({"pk": "PARENT#" + pid, "sk": "DAY#" + today, "date": today})
        store.put(day)
        return response(200, {"reset": True, "state": state(pid)})

    return response(404, {"error": "not found", "path": path, "method": method})
