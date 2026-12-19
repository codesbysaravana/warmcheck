"""The 10pm escalation: no press tonight -> urgent sentence + Polly voice reminder.

Invoked by the Step Functions state machine after its DynamoDB check finds no
press for today. Also callable directly for the demo.
"""
import base64
import json
import os
import time

import store
from warmcheck_core import (
    build_context, date_str, fetch_air, fetch_forecast, focus_tonight, generate_sentence, iso,
    now_ist, overnight_stats, synthesize_reminder,
)



try:  # X-Ray: subsegments for DynamoDB, Polly, Translate, Location and Bedrock
    from aws_xray_sdk.core import patch_all
    patch_all()
except Exception:
    pass

def handler(event, context):
    event = event or {}
    pid = event.get("parentId") or "amma"
    date = event.get("date") or date_str()
    started = time.time()

    profile = store.get_profile(pid)
    house = store.get_house(pid)
    day = store.get_day(pid, date) or {}

    if day.get("pressed_at"):
        result = {"escalated": False, "reason": "pressed tonight", "pressed_at": day["pressed_at"], "parent_id": pid}
        store.record_run("escalation", "skipped", result)
        return result

    ctx = day.get("context")
    if not ctx:
        forecast = fetch_forecast(profile["lat"], profile["lon"])
        air = fetch_air(profile["lat"], profile["lon"])
        yday = store.yesterday_day(pid)
        ctx = build_context(profile, house, overnight_stats(forecast, air), (yday or {}).get("pressed_at"))

    # No press tonight is about tonight, so the escalation uses tonight's estimate even
    # when the morning sentence was written about a colder night later in the week.
    ctx = focus_tonight(ctx)
    text, meta = generate_sentence(ctx, urgent=True)
    audio, audio_meta = synthesize_reminder(ctx, ctx.get("language") or "hi")

    fields = {
        "escalated_at": iso(now_ist()),
        "escalation_sentence": text,
        "escalation_meta": meta,
        "audio_meta": audio_meta,
        "context": ctx,
    }
    if audio:
        fields["audio_b64"] = base64.b64encode(audio).decode()
    store.put_day(pid, date, **fields)

    result = {
        "escalated": True, "parent_id": pid, "date": date,
        "sentence": text, "source": meta["source"], "error": meta.get("error"),
        "voice_lang": (audio_meta or {}).get("voice_lang"), "audio_bytes": len(audio) if audio else 0,
        "audio_tried": (audio_meta or {}).get("tried"), "text_local": (audio_meta or {}).get("text"),
        "spoken_text": (audio_meta or {}).get("spoken_text"), "language": (ctx or {}).get("language"),
        "took_ms": int((time.time() - started) * 1000),
    }
    store.record_run("escalation", "ok", result)
    print(json.dumps({"event": "escalation", "result": result}))
    return result
