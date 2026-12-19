"""The 10pm escalation: no press tonight -> urgent sentence + Polly voice reminder.

Invoked by the Step Functions state machine after its DynamoDB check finds no
press for today. Also callable directly for the demo.
"""
import base64
import json
import os
import time
from datetime import timedelta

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
    stage = event.get("stage") or "nudge"
    # Midnight belongs to the night that started at 10pm: the press check reads yesterday's
    # day, but the message itself is written to the day the parent is in now, which is what
    # both screens are showing at that moment.
    night_date = (now_ist() - timedelta(days=1)).strftime("%Y-%m-%d") if stage == "second" else None
    date = event.get("date") or date_str()
    started = time.time()

    profile = store.get_profile(pid)
    house = store.get_house(pid)
    day = store.get_day(pid, night_date or date) or {}

    if day.get("pressed_at"):
        result = {"escalated": False, "reason": "pressed tonight", "pressed_at": day["pressed_at"],
                  "parent_id": pid, "stage": stage}
        store.record_run("escalation", "skipped", result)
        return result
    if stage == "second" and day.get("escalation_second_at"):
        result = {"escalated": False, "reason": "second message already sent", "parent_id": pid, "stage": stage}
        store.record_run("escalation", "skipped", result)
        return result

    if (day.get("context") or {}).get("quiet") or day.get("quiet"):
        result = {"escalated": False, "reason": "quiet night, nothing wrong and nothing coming",
                  "parent_id": pid, "stage": stage}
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
    text, meta = generate_sentence(ctx, urgent=True, stage=stage)
    audio, audio_meta = synthesize_reminder(ctx, ctx.get("language") or "hi",
                                            "escalation_second" if stage == "second" else "escalation")

    # The ladder: a nudge at 10pm, a different message at midnight, then nothing.
    # A second stage never overwrites what the first one said.
    fields = {"context": ctx}
    if stage == "second":
        fields.update({
            "escalation_second_at": iso(now_ist()),
            "escalation_second_sentence": text,
            "escalation_second_meta": meta,
            "audio_second_meta": audio_meta,
        })
        if audio:
            fields["audio_second_b64"] = base64.b64encode(audio).decode()
    else:
        fields.update({
            "escalated_at": iso(now_ist()),
            "escalation_sentence": text,
            "escalation_meta": meta,
            "audio_meta": audio_meta,
        })
        if audio:
            fields["audio_b64"] = base64.b64encode(audio).decode()
    store.put_day(pid, date, **fields)

    result = {
        "escalated": True, "parent_id": pid, "date": date, "stage": stage,
        "sentence": text, "source": meta["source"], "error": meta.get("error"),
        "voice_lang": (audio_meta or {}).get("voice_lang"), "audio_bytes": len(audio) if audio else 0,
        "audio_tried": (audio_meta or {}).get("tried"), "text_local": (audio_meta or {}).get("text"),
        "spoken_text": (audio_meta or {}).get("spoken_text"), "language": (ctx or {}).get("language"),
        "took_ms": int((time.time() - started) * 1000),
    }
    store.record_run("escalation", "ok", result)
    print(json.dumps({"event": "escalation", "result": result}))
    return result
