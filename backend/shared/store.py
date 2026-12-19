"""DynamoDB single-table access for Warmcheck.

Table layout (pk / sk):
  PARENT#<id> / PROFILE        parent: name, age, condition, city, lat, lon, language, pronoun
  PARENT#<id> / HOUSE          house: floor, heater, insulation
  PARENT#<id> / DAY#<date>     one row per parent per day: press, sentence, context, escalation, audio
  RUNS        / <iso>#<id>     one row per job run, so the UI and the video can show what actually ran
"""
import os
import random
import time
from datetime import datetime, timedelta
from decimal import Decimal

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

from warmcheck_core import IST, TABLE, date_str, iso, now_ist

_serializer = TypeSerializer()
_deserializer = TypeDeserializer()
_client = None


def ddb():
    global _client
    if _client is None:
        _client = boto3.client("dynamodb")
    return _client


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == int(value) else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _to_dynamo(value):
    """DynamoDB has no float type; convert floats to Decimal recursively."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _to_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_dynamo(v) for v in value]
    return value


def put(item):
    ddb().put_item(TableName=TABLE, Item={k: _serializer.serialize(_to_dynamo(v)) for k, v in item.items()})


def get(pk, sk):
    r = ddb().get_item(TableName=TABLE, Key={"pk": {"S": pk}, "sk": {"S": sk}}, ConsistentRead=True)
    if "Item" not in r:
        return None
    return _plain({k: _deserializer.deserialize(v) for k, v in r["Item"].items()})


def scan_prefix(prefix):
    items, kw = [], {"FilterExpression": "begins_with(pk, :p)", "ExpressionAttributeValues": {":p": {"S": prefix}}}
    while True:
        r = ddb().scan(TableName=TABLE, **kw)
        items += [_plain({k: _deserializer.deserialize(v) for k, v in it.items()}) for it in r.get("Items", [])]
        if "LastEvaluatedKey" not in r:
            return items
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]


def list_parents():
    rows = [r for r in scan_prefix("PARENT#") if r.get("sk") == "PROFILE"]
    return sorted(rows, key=lambda x: x["parent_id"])


def get_profile(pid):
    return get("PARENT#" + pid, "PROFILE")


def get_house(pid):
    return get("PARENT#" + pid, "HOUSE")


def day_key(pid, date):
    return "PARENT#" + pid, "DAY#" + date


def get_day(pid, date):
    return get(*day_key(pid, date))


def put_day(pid, date, **fields):
    existing = get_day(pid, date) or {}
    item = dict(existing)
    item.update({"pk": "PARENT#" + pid, "sk": "DAY#" + date, "date": date})
    item.update(fields)
    item.pop("audio_b64", None) if not item.get("audio_b64") else None
    put(item)
    return item


def recent_days(pid, n=7):
    """The last n day rows for a parent, newest first. Missing days are skipped."""
    out = []
    today = now_ist()
    for i in range(n):
        d = (today - timedelta(days=i)).strftime("%Y-%m-%d")
        rec = get_day(pid, d)
        if rec:
            out.append(rec)
    return out


def yesterday_day(pid):
    y = (now_ist() - timedelta(days=1)).strftime("%Y-%m-%d")
    return get_day(pid, y)


def record_run(kind, status, detail=None):
    ts = iso(now_ist())
    rid = "%s#%06d" % (ts, random.randint(0, 999999))
    item = {"pk": "RUNS", "sk": rid, "kind": kind, "status": status, "at": ts, "detail": detail or {}}
    put(item)
    return item


def recent_runs(limit=12):
    items = scan_prefix("RUNS")
    items.sort(key=lambda x: x["sk"], reverse=True)
    return items[:limit]
