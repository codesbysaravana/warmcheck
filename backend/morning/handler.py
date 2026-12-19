"""The 6am job: one sentence per parent, built from tonight's forecast and the house profile.

Triggered by EventBridge Scheduler at 06:00 Asia/Kolkata, and callable on demand
for the demo (the same function, the same code path).
"""
import json
import os
import time

import store
from warmcheck_core import (
    build_context, build_week_context, date_str, fetch_air, fetch_forecast, generate_sentence,
    generate_week_sentence, iso, lookahead, now_ist, overnight_stats,
)



try:  # X-Ray: subsegments for DynamoDB, Polly, Translate, Location and Bedrock
    from aws_xray_sdk.core import patch_all
    patch_all()
except Exception:
    pass

def run_parent(profile, house):
    pid = profile["parent_id"]
    started = time.time()
    forecast = fetch_forecast(profile["lat"], profile["lon"])
    air = fetch_air(profile["lat"], profile["lon"])
    stats = overnight_stats(forecast, air)
    # Every night in the week, not just tonight: the sentence is about the night that matters.
    outlook = lookahead(forecast, air, house)
    yday = store.yesterday_day(pid)
    ctx = build_context(profile, house, stats, (yday or {}).get("pressed_at"), outlook)
    if ctx.get("quiet"):
        # Nothing is wrong and nothing is coming: no sentence, no message, no model call.
        text, meta = None, {"source": "quiet", "model": None, "region": None, "quiet": True}
    else:
        text, meta = generate_sentence(ctx)
    today = date_str()
    store.put_day(pid, today, sentence=text, sentence_meta=meta, context=ctx,
                  generated_at=iso(now_ist()), forecast_stats=stats, outlook=outlook,
                  quiet=bool(ctx.get("quiet")))
    return {
        "parent_id": pid, "date": today, "sentence": text, "source": meta["source"],
        "model": meta.get("model"), "error": meta.get("error"), "latency_ms": meta.get("latency_ms"),
        "room_low_c": ctx["room_low_c"], "outdoor_min_c": ctx["outdoor_min_c"], "band": ctx["band"],
        "target_night": (outlook or {}).get("target"), "target_is_tonight": (outlook or {}).get("target_is_tonight"),
        "nights": (outlook or {}).get("nights"),
        "took_ms": int((time.time() - started) * 1000),
    }


def run_week(profile):
    """Sunday evening: the same stored nights, summarised in one plain sentence."""
    pid = profile["parent_id"]
    days = store.recent_days(pid, 7)
    w = build_week_context(profile, days)
    text, meta = generate_week_sentence(w)
    store.put({"pk": "PARENT#" + pid, "sk": "WEEKLY#" + date_str(), "parent_id": pid,
               "date": date_str(), "sentence": text, "sentence_meta": meta,
               "generated_at": iso(now_ist()), "week": {k: v for k, v in w.items() if k != "nights"}})
    return {"parent_id": pid, "sentence": text, "source": meta.get("source"), "error": meta.get("error"),
            "nights_known": w["nights_known"], "cold_nights": w["cold_nights"], "presses": w["presses"]}


def handler(event, context):
    event = event or {}
    if (event.get("kind") or "") == "weekly":
        results = []
        for profile in store.list_parents():
            try:
                results.append(run_week(profile))
            except Exception as e:
                results.append({"parent_id": profile.get("parent_id"), "error": f"{type(e).__name__}: {str(e)[:200]}"})
        store.record_run("weekly", "ok" if all("error" not in r for r in results) else "partial",
                         {"trigger": event.get("source", "unknown"), "results": results})
        print(json.dumps({"event": "weekly_summary", "results": results}))
        return {"ok": True, "ran_at": iso(now_ist()), "results": results}
    parents = store.list_parents()
    only = event.get("parentId")
    if only:
        parents = [p for p in parents if p["parent_id"] == only]
    results = []
    for profile in parents:
        house = store.get_house(profile["parent_id"])
        try:
            results.append(run_parent(profile, house))
        except Exception as e:
            results.append({"parent_id": profile["parent_id"], "error": f"{type(e).__name__}: {str(e)[:300]}"})
    store.record_run("morning", "ok" if all("error" not in r for r in results) else "partial",
                     {"trigger": event.get("source", "unknown"), "results": results})
    print(json.dumps({"event": "morning_job", "results": results}))
    return {"ok": True, "ran_at": iso(now_ist()), "results": results}
