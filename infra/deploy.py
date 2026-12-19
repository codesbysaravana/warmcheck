"""Deploy Warmcheck to AWS. Idempotent: safe to run again after a change.

Creates: DynamoDB table, 3 Lambdas, API Gateway HTTP API, Step Functions state
machine, two EventBridge Scheduler schedules, IAM roles, a CloudWatch dashboard.

    python3 infra/deploy.py
"""
import io
import json
import os
import subprocess
import sys
import time
import zipfile

import boto3
from botocore.exceptions import ClientError

REGION = os.environ.get("AWS_REGION", "ap-south-1")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = "warmcheck"
PREFIX = "warmcheck"
BEDROCK_REGION = "ap-northeast-1"
BEDROCK_MODEL = "amazon.nova-lite-v1:0"
PLACE_INDEX = "warmcheck-places"
XRAY_DIR = "/tmp/warmcheck-xray"
GUARDRAIL_NAME = "warmcheck-clinical"

session = boto3.session.Session(region_name=REGION)
ddb = session.client("dynamodb")
iam = session.client("iam")
lam = session.client("lambda")
apig = session.client("apigatewayv2")
sfn = session.client("stepfunctions")
sch = session.client("scheduler")
logs = session.client("logs")
cw = session.client("cloudwatch")
sts = session.client("sts")
ACCOUNT = sts.get_caller_identity()["Account"]
BUCKET = "warmcheck-web-" + ACCOUNT
location = session.client("location")
s3 = session.client("s3")
cf = session.client("cloudfront")
bedrock = session.client("bedrock")

LAMBDA_ROLE = PREFIX + "-lambda-role"
SFN_ROLE = PREFIX + "-sfn-role"
SCHED_ROLE = PREFIX + "-scheduler-role"
MORNING_FN = PREFIX + "-morning"
API_FN = PREFIX + "-api"
ESCALATE_FN = PREFIX + "-escalate"
SM_NAME = PREFIX + "-escalation"
API_NAME = PREFIX + "-api"


def log(*a):
    print(*a, flush=True)


# ------------------------------------------------------------------ dynamodb
def ensure_table():
    try:
        ddb.describe_table(TableName=TABLE)
        log("dynamodb: table exists")
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        ddb.create_table(
            TableName=TABLE,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                  {"AttributeName": "sk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                       {"AttributeName": "sk", "KeyType": "RANGE"}],
        )
        ddb.get_waiter("table_exists").wait(TableName=TABLE)
        log("dynamodb: table created")


PARENTS = [
    {"parent_id": "amma", "name": "Lakshmi", "age": 74, "condition": "COPD",
     "city": "Shimla", "pronoun": "her", "child_name": "Karthik"},
    {"parent_id": "thatha", "name": "Kannan", "age": 79, "condition": "COPD",
     "city": "Ooty", "pronoun": "him", "child_name": "Meera"},
    {"parent_id": "dida", "name": "Anjali", "age": 81, "condition": "COPD",
     "city": "Kolkata", "pronoun": "her", "child_name": "Rohan"},
]
HOUSES = {
    "amma": {"floor": 2, "heater": False, "insulation": "poor"},
    "thatha": {"floor": 1, "heater": True, "insulation": "average"},
    "dida": {"floor": 3, "heater": True, "insulation": "average"},
}


def ensure_place_index():
    names = [e["IndexName"] for e in location.list_place_indexes().get("Entries", [])]
    if PLACE_INDEX in names:
        log("location: place index exists")
        return
    location.create_place_index(IndexName=PLACE_INDEX, DataSource="Esri", Description="city geocoding for warmcheck")
    log("location: place index created")


def geocode(city):
    r = location.search_place_index_for_text(IndexName=PLACE_INDEX, Text=city + ", India", MaxResults=1)
    if not r.get("Results"):
        raise LookupError("no geocode result for " + city)
    place = r["Results"][0]["Place"]
    lon, lat = place["Geometry"]["Point"]
    return round(float(lat), 5), round(float(lon), 5), place.get("Label", city)


def seed():
    from boto3.dynamodb.types import TypeSerializer
    from decimal import Decimal
    ser = TypeSerializer()
    def enc(v):
        if isinstance(v, float):
            return ser.serialize(Decimal(str(v)))
        if isinstance(v, dict):
            return {"M": {k: enc(x) for k, x in v.items()}}
        if isinstance(v, list):
            return {"L": [enc(x) for x in v]}
        return ser.serialize(v)
    for p in PARENTS:
        pk = "PARENT#" + p["parent_id"]
        existing = ddb.get_item(TableName=TABLE, Key={"pk": {"S": pk}, "sk": {"S": "PROFILE"}}).get("Item")
        if not existing:
            lat, lon, label = geocode(p["city"])
            item = {"pk": pk, "sk": "PROFILE", **p, "lat": lat, "lon": lon, "place_label": label}
            ddb.put_item(TableName=TABLE, Item={k: enc(v) for k, v in item.items()})
            log("seed: parent", p["parent_id"], p["city"], "->", lat, lon)
        elif "lat" not in existing:
            lat, lon, label = geocode(p["city"])
            ddb.update_item(TableName=TABLE, Key={"pk": {"S": pk}, "sk": {"S": "PROFILE"}},
                            UpdateExpression="SET lat = :la, lon = :lo, place_label = :pl",
                            ExpressionAttributeValues={":la": {"N": str(lat)}, ":lo": {"N": str(lon)}, ":pl": {"S": label}})
            log("seed: geocoded", p["parent_id"], lat, lon)
        h = {"pk": pk, "sk": "HOUSE", "parent_id": p["parent_id"], **HOUSES[p["parent_id"]]}
        ddb.put_item(TableName=TABLE, Item={k: enc(v) for k, v in h.items()})
    log("seed: houses ok")


# ----------------------------------------------------------------------- iam
def ensure_role(name, trust, policy_docs):
    assume = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": trust}, "Action": "sts:AssumeRole"}]}
    try:
        role = iam.get_role(RoleName=name)["Role"]
        iam.update_assume_role_policy(RoleName=name, PolicyDocument=json.dumps(assume))
    except ClientError as e:
        if e.response["Error"]["Code"] != "NoSuchEntity":
            raise
        role = iam.create_role(RoleName=name, AssumeRolePolicyDocument=json.dumps(assume),
                               Description="Warmcheck")["Role"]
        log("iam: created", name)
    for policy_name, doc in policy_docs.items():
        iam.put_role_policy(RoleName=name, PolicyName=policy_name, PolicyDocument=json.dumps(doc))
    return role["Arn"]


def lambda_role_policies(extra=()):
    stmts = [
        {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"], "Resource": "arn:aws:logs:*:*:*"},
        {"Effect": "Allow", "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Query", "dynamodb:Scan"],
         "Resource": f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{TABLE}"},
        {"Effect": "Allow", "Action": ["bedrock:InvokeModel", "bedrock:Converse", "bedrock:InvokeModelWithResponseStream"],
         "Resource": "*"},
        {"Effect": "Allow", "Action": ["polly:SynthesizeSpeech"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["translate:TranslateText", "translate:ListLanguages"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["geo:SearchPlaceIndexForText", "geo:GetPlace"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["transcribe:StartTranscriptionJob", "transcribe:GetTranscriptionJob",
                                       "transcribe:DeleteTranscriptionJob", "transcribe:ListTranscriptionJobs"],
         "Resource": "*"},
        {"Effect": "Allow", "Action": ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"],
         "Resource": [f"arn:aws:s3:::{BUCKET}/voice/*", f"arn:aws:s3:::{BUCKET}/warmcheck-*"]},
        {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": f"arn:aws:s3:::{BUCKET}"},
        {"Effect": "Allow", "Action": ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"], "Resource": "*"},
    ]
    stmts.extend(extra)
    return {"warmcheck-core": {"Version": "2012-10-17", "Statement": stmts}}


# -------------------------------------------------------------------- lambda
def xray_deps():
    if os.path.isdir(os.path.join(XRAY_DIR, "aws_xray_sdk")):
        return
    os.makedirs(XRAY_DIR, exist_ok=True)
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "--no-deps", "--target", XRAY_DIR,
                           "aws-xray-sdk", "wrapt", "jsonpickle"])
    log("xray: vendored sdk into", XRAY_DIR)


def package(name, extra_dirs=("shared",), web=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        base = os.path.join(ROOT, "backend", name)
        for f in sorted(os.listdir(base)):
            p = os.path.join(base, f)
            if os.path.isfile(p):
                z.write(p, f)
        for d in extra_dirs:
            dpath = os.path.join(ROOT, "backend", d)
            for f in sorted(os.listdir(dpath)):
                if f.endswith(".py"):
                    z.write(os.path.join(dpath, f), f)
        if web:
            wdir = os.path.join(ROOT, "frontend")
            for f in sorted(os.listdir(wdir)):
                z.write(os.path.join(wdir, f), "web/" + f)
        xray_deps()
        for base, _dirs, files in os.walk(XRAY_DIR):
            for f in files:
                full = os.path.join(base, f)
                rel = os.path.relpath(full, XRAY_DIR)
                if rel.startswith("bin/") or rel.endswith(".pyc"):
                    continue
                z.write(full, rel)
    return buf.getvalue()


def _retry(fn, *args, **kwargs):
    last = None
    for attempt in range(25):
        try:
            return fn(*args, **kwargs)
        except ClientError as err:
            last = err
            code = err.response["Error"]["Code"]
            if code in ("ResourceConflictException", "ResourceInUseException") or "cannot be assumed" in str(err):
                time.sleep(4)
                continue
            raise
    raise last


def ensure_lambda(name, zip_bytes, role_arn, env, memory=512, timeout=30):
    try:
        lam.get_function(FunctionName=name)
        exists = True
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        exists = False

    if exists:
        _retry(lam.update_function_configuration, FunctionName=name, Role=role_arn,
               Environment={"Variables": env}, MemorySize=memory, Timeout=timeout,
               Runtime="python3.12", Handler="handler.handler", TracingConfig={"Mode": "Active"})
        _retry(lam.update_function_code, FunctionName=name, ZipFile=zip_bytes)
        _retry(lam.get_waiter("function_updated_v2").wait, FunctionName=name)
        log("lambda: updated", name)
    else:
        _retry(lam.create_function, FunctionName=name, Runtime="python3.12", Role=role_arn,
               Handler="handler.handler", Code={"ZipFile": zip_bytes}, Timeout=timeout,
               MemorySize=memory, Environment={"Variables": env}, Publish=True,
               TracingConfig={"Mode": "Active"})
        _retry(lam.get_waiter("function_active_v2").wait, FunctionName=name)
        log("lambda: created", name)
    return lam.get_function(FunctionName=name)["Configuration"]["FunctionArn"]


def put_retention(name, days=7):
    try:
        logs.create_log_group(logGroupName=f"/aws/lambda/{name}")
    except ClientError:
        pass
    logs.put_retention_policy(logGroupName=f"/aws/lambda/{name}", retentionInDays=days)


# -------------------------------------------------------------- step functions
def state_machine_def(escalate_arn):
    return {
        "Comment": "Warmcheck escalation ladder: 10pm nudge, midnight second check, then nothing.",
        "StartAt": "Prepare",
        "States": {
            "Prepare": {
                "Type": "Pass",
                "Parameters": {
                    "parentIds.$": "$.parentIds",
                    "stage.$": "$.stage",
                    "date.$": "States.ArrayGetItem(States.StringSplit($$.Execution.StartTime, 'T'), 0)",
                },
                "Next": "ForEachParent",
            },
            "ForEachParent": {
                "Type": "Map",
                "ItemsPath": "$.parentIds",
                "MaxConcurrency": 4,
                "ItemSelector": {
                    "parentId.$": "$$.Map.Item.Value",
                    "date.$": "$.date",
                    "stage.$": "$.stage",
                },
                "ItemProcessor": {
                    "StartAt": "GetToday",
                    "States": {
                        "GetToday": {
                            "Type": "Task",
                            "Resource": "arn:aws:states:::dynamodb:getItem",
                            "Parameters": {
                                "TableName": TABLE,
                                "Key": {
                                    "pk": {"S.$": "States.Format('PARENT#{}', $.parentId)"},
                                    "sk": {"S.$": "States.Format('DAY#{}', $.date)"},
                                },
                            },
                            "ResultPath": "$.today",
                            "Next": "PressedTonight",
                        },
                        "PressedTonight": {
                            "Type": "Choice",
                            "Choices": [
                                # The midnight check belongs to the night before, so the lambda
                                # decides there; the 10pm check reads today's press.
                                {"Variable": "$.stage", "StringEquals": "second", "Next": "Escalate"},
                                {"Variable": "$.today.Item.pressed_at.S", "IsPresent": True, "Next": "AlreadyWarm"},
                            ],
                            "Default": "Escalate",
                        },
                        "AlreadyWarm": {
                            "Type": "Pass",
                            "Parameters": {"escalated": False, "reason": "pressed tonight", "parentId.$": "$.parentId"},
                            "End": True,
                        },
                        "Escalate": {
                            "Type": "Task",
                            "Resource": "arn:aws:states:::lambda:invoke",
                            "Parameters": {
                                "FunctionName": escalate_arn,
                                "Payload": {"parentId.$": "$.parentId", "date.$": "$.date", "stage.$": "$.stage"},
                            },
                            "ResultSelector": {"result.$": "$.Payload"},
                            "End": True,
                        },
                    },
                },
                "End": True,
            },
        },
    }


def ensure_state_machine(role_arn, escalate_arn):
    definition = json.dumps(state_machine_def(escalate_arn))
    try:
        arn = sfn.list_state_machines()["stateMachines"]
        arn = [m for m in arn if m["name"] == SM_NAME]
        if arn:
            existing = arn[0]["stateMachineArn"]
            sfn.update_state_machine(stateMachineArn=existing, definition=definition, roleArn=role_arn,
                                     tracingConfiguration={"enabled": True})
            log("stepfunctions: updated", SM_NAME)
            return existing
    except ClientError:
        pass
    sm = sfn.create_state_machine(name=SM_NAME, definition=definition, roleArn=role_arn, type="STANDARD",
                                  tracingConfiguration={"enabled": True})
    log("stepfunctions: created", SM_NAME)
    return sm["stateMachineArn"]


# -------------------------------------------------------------- eventbridge
def ensure_schedule(name, expr, target_arn, role_arn, input_json, description):
    kwargs = dict(Name=name, ScheduleExpression=expr, ScheduleExpressionTimezone="Asia/Kolkata",
                  FlexibleTimeWindow={"Mode": "OFF"},
                  Target={"Arn": target_arn, "RoleArn": role_arn, "Input": json.dumps(input_json)},
                  State="ENABLED", Description=description)
    try:
        sch.get_schedule(Name=name)
        sch.update_schedule(**kwargs)
        log("scheduler: updated", name, expr)
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        for attempt in range(15):
            try:
                sch.create_schedule(**kwargs)
                break
            except ClientError as err:
                if "assume the role" in str(err) and attempt < 14:
                    log("scheduler: waiting for iam role to propagate…")
                    time.sleep(5)
                    continue
                raise
        log("scheduler: created", name, expr)


# --------------------------------------------------------------- api gateway
def ensure_api(lambda_arn):
    api_id = None
    for a in apig.get_apis()["Items"]:
        if a["Name"] == API_NAME:
            api_id = a["ApiId"]
    if not api_id:
        api_id = apig.create_api(Name=API_NAME, ProtocolType="HTTP",
                                 CorsConfiguration={"AllowOrigins": ["*"], "AllowMethods": ["*"], "AllowHeaders": ["*"]})["ApiId"]
        log("apigateway: created api", api_id)

    integrations = apig.get_integrations(ApiId=api_id)["Items"]
    integ = [i for i in integrations if i.get("IntegrationUri") == lambda_arn]
    if integ:
        integration_id = integ[0]["IntegrationId"]
    else:
        integration_id = apig.create_integration(ApiId=api_id, IntegrationType="AWS_PROXY",
                                                 IntegrationUri=lambda_arn, PayloadFormatVersion="2.0")["IntegrationId"]
        log("apigateway: created integration")

    routes = [("GET", "/"), ("GET", "/parent"), ("GET", "/api/state"), ("POST", "/api/press"),
              ("GET", "/api/audio"), ("POST", "/api/voice"), ("POST", "/api/parents"), ("GET", "/api/runs"),
              ("GET", "/api/health"), ("GET", "/api/weekly"),
              ("GET", "/api/labels"),
              ("POST", "/api/demo/morning"), ("POST", "/api/demo/escalate"), ("POST", "/api/demo/reset")]
    existing = {(r["RouteKey"]) for r in apig.get_routes(ApiId=api_id)["Items"]}
    for method, path in routes:
        key = f"{method} {path}"
        if key in existing:
            continue
        apig.create_route(ApiId=api_id, RouteKey=key, Target=f"integrations/{integration_id}")
        log("apigateway: route", key)

    try:
        apig.create_stage(ApiId=api_id, StageName="$default", AutoDeploy=True)
        log("apigateway: stage created")
    except ClientError as e:
        if "already exists" not in str(e):
            raise

    try:
        lam.add_permission(FunctionName=API_FN, StatementId="apigw-invoke",
                           Action="lambda:InvokeFunction", Principal="apigateway.amazonaws.com",
                           SourceArn=f"arn:aws:execute-api:{REGION}:{ACCOUNT}:{api_id}/*/*")
        log("lambda: permission for apigateway added")
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceConflictException":
            raise
    return api_id


# ------------------------------------------------------------------- guardrail
def ensure_guardrail():
    try:
        for g in bedrock.list_guardrails().get("guardrails", []):
            if g["name"] == GUARDRAIL_NAME:
                log("bedrock: guardrail exists", g["id"])
                return g["id"]
    except Exception as e:
        log("bedrock: cannot list guardrails:", str(e)[:120])
    r = bedrock.create_guardrail(
        name=GUARDRAIL_NAME,
        description="Blocks clinical advice: no diagnosis, no medication, no dosing, room advice only",
        topicPolicyConfig={"topicsConfig": [{
            "name": "clinical-advice",
            "definition": "Diagnosis, medication names, dosing, or any medical instruction. Only advice about the room is allowed.",
            "examples": ["Take two tablets before bed", "Increase your inhaler dose", "You probably have pneumonia"],
            "type": "DENY",
        }]},
        blockedInputMessaging="I can only talk about the room.",
        blockedOutputsMessaging="I can only talk about the room.",
    )
    log("bedrock: guardrail created", r["guardrailId"])
    return r["guardrailId"]


# ---------------------------------------------------------------- s3 + cdn
def ensure_web(api_url):
    try:
        s3.head_bucket(Bucket=BUCKET)
    except ClientError:
        kwargs = {"Bucket": BUCKET}
        if REGION != "us-east-1":
            kwargs["CreateBucketConfiguration"] = {"LocationConstraint": REGION}
        s3.create_bucket(**kwargs)
        log("s3: bucket created", BUCKET)

    for src, key in (("child.html", "index.html"), ("parent.html", "parent.html"), ("new.html", "new.html"), ("week.html", "week.html")):
        body = open(os.path.join(ROOT, "frontend", src), encoding="utf-8").read().replace("__API_BASE__", api_url)
        s3.put_object(Bucket=BUCKET, Key=key, Body=body.encode(), ContentType="text/html; charset=utf-8",
                      CacheControl="no-cache")
    og = os.path.join(ROOT, "docs", "og.png")
    if os.path.exists(og):
        with open(og, "rb") as f:
            s3.put_object(Bucket=BUCKET, Key="og.png", Body=f.read(), ContentType="image/png",
                          CacheControl="max-age=300")
    log("s3: screens uploaded to", BUCKET)

    oacs = cf.list_origin_access_controls().get("OriginAccessControlList", {}).get("Items", [])
    oac = [o for o in oacs if o["Name"] == "warmcheck-oac"]
    if oac:
        oac_id = oac[0]["Id"]
    else:
        oac_id = cf.create_origin_access_control(OriginAccessControlConfig={
            "Name": "warmcheck-oac", "OriginAccessControlOriginType": "s3",
            "SigningBehavior": "always", "SigningProtocol": "sigv4"})["OriginAccessControl"]["Id"]
        log("cloudfront: oac created")

    dists = cf.list_distributions().get("DistributionList", {}).get("Items", [])
    dist = [d for d in dists if d.get("Comment") == "warmcheck screens"]
    if dist:
        dist_id, domain = dist[0]["Id"], dist[0]["DomainName"]
        log("cloudfront: distribution exists", dist_id, domain)
    else:
        cfg = {
            "CallerReference": "warmcheck-" + ACCOUNT,
            "Comment": "warmcheck screens",
            "Enabled": True,
            "DefaultRootObject": "index.html",
            "Origins": {"Quantity": 1, "Items": [{
                "Id": "s3-warmcheck",
                "DomainName": f"{BUCKET}.s3.{REGION}.amazonaws.com",
                "OriginAccessControlId": oac_id,
                "S3OriginConfig": {"OriginAccessIdentity": ""},
            }]},
            "DefaultCacheBehavior": {
                "TargetOriginId": "s3-warmcheck",
                "ViewerProtocolPolicy": "redirect-to-https",
                "AllowedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"], "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
                "CachePolicyId": "658327ea-f89d-4fab-a63d-7e88639e58f6",
                "Compress": True,
            },
            "CustomErrorResponses": {"Quantity": 1, "Items": [{
                "ErrorCode": 403, "ResponsePagePath": "/index.html", "ResponseCode": "200", "ErrorCachingMinTTL": 0}]},
            "HttpVersion": "http2",
            "IsIPV6Enabled": True,
            "PriceClass": "PriceClass_200",
        }
        try:
            r = cf.create_distribution(DistributionConfig=cfg)
            dist_id, domain = r["Distribution"]["Id"], r["Distribution"]["DomainName"]
            log("cloudfront: distribution created", dist_id, domain)
        except ClientError as e:
            if e.response["Error"]["Code"] != "AccessDenied":
                raise
            log("cloudfront: BLOCKED on this account —", str(e)[:160])
            log("cloudfront: falling back to S3 website hosting")
            s3.put_public_access_block(Bucket=BUCKET, PublicAccessBlockConfiguration={
                "BlockPublicAcls": False, "IgnorePublicAcls": False,
                "BlockPublicPolicy": False, "RestrictPublicBuckets": False})
            s3.put_bucket_website(Bucket=BUCKET, WebsiteConfiguration={
                "IndexDocument": {"Suffix": "index.html"},
                "ErrorDocument": {"Key": "index.html"}})
            s3.put_bucket_policy(Bucket=BUCKET, Policy=json.dumps({"Version": "2012-10-17", "Statement": [{
                "Sid": "PublicReadForScreens", "Effect": "Allow", "Principal": "*",
                "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{BUCKET}/*"}]}))
            return f"http://{BUCKET}.s3-website.{REGION}.amazonaws.com", "s3-website"

    policy = {"Version": "2012-10-17", "Statement": [{
        "Sid": "AllowCloudFrontServicePrincipal",
        "Effect": "Allow",
        "Principal": {"Service": "cloudfront.amazonaws.com"},
        "Action": "s3:GetObject",
        "Resource": f"arn:aws:s3:::{BUCKET}/*",
        "Condition": {"StringEquals": {"AWS:SourceArn": f"arn:aws:cloudfront::{ACCOUNT}:distribution/{dist_id}"}},
    }]}
    s3.put_bucket_policy(Bucket=BUCKET, Policy=json.dumps(policy))
    log("s3: bucket policy allows the distribution")
    return "https://" + domain, dist_id


# ----------------------------------------------------------------- dashboard
def ensure_dashboard():
    widgets = [
        {"type": "metric", "x": 0, "y": 0, "width": 12, "height": 6,
         "properties": {"title": "Warmcheck Lambdas: invocations and errors", "region": REGION, "view": "timeSeries", "stat": "Sum",
                        "metrics": [["AWS/Lambda", "Invocations", "FunctionName", MORNING_FN],
                                    ["AWS/Lambda", "Invocations", "FunctionName", ESCALATE_FN],
                                    ["AWS/Lambda", "Invocations", "FunctionName", API_FN],
                                    ["AWS/Lambda", "Errors", "FunctionName", MORNING_FN],
                                    ["AWS/Lambda", "Errors", "FunctionName", ESCALATE_FN]]}},
        {"type": "metric", "x": 12, "y": 0, "width": 12, "height": 6,
         "properties": {"title": "Escalation state machine", "region": REGION, "view": "timeSeries", "stat": "Sum",
                        "metrics": [["AWS/States", "ExecutionsStarted", "StateMachineArn", f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:{SM_NAME}"],
                                    ["AWS/States", "ExecutionsSucceeded", "StateMachineArn", f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:{SM_NAME}"],
                                    ["AWS/States", "ExecutionsFailed", "StateMachineArn", f"arn:aws:states:{REGION}:{ACCOUNT}:stateMachine:{SM_NAME}"]]}},
    ]
    cw.put_dashboard(DashboardName="warmcheck", DashboardBody=json.dumps({"widgets": widgets}))
    log("cloudwatch: dashboard warmcheck")


def main():
    log("account", ACCOUNT, "region", REGION)
    ensure_table()
    ensure_place_index()
    seed()
    guardrail_id = ensure_guardrail()

    core_policy = lambda_role_policies()
    role_arn = ensure_role(LAMBDA_ROLE, ["lambda.amazonaws.com"], core_policy)

    base_env = {"WARMCHECK_TABLE": TABLE, "BEDROCK_REGION": BEDROCK_REGION,
                "BEDROCK_MODEL": BEDROCK_MODEL, "POLLY_REGION": REGION,
                "PLACE_INDEX": PLACE_INDEX, "GUARDRAIL_ID": guardrail_id,
                "GEMINI_API_KEY": os.environ.get("GEMINI_API_KEY", ""),
                "GEMINI_MODELS": os.environ.get("GEMINI_MODELS", "gemini-3-flash-preview")}

    morning_arn = ensure_lambda(MORNING_FN, package("morning"), role_arn, dict(base_env), memory=512, timeout=60)
    escalate_arn = ensure_lambda(ESCALATE_FN, package("escalate"), role_arn, dict(base_env), memory=512, timeout=60)
    api_arn = ensure_lambda(API_FN, package("api", web=True), role_arn,
                            dict(base_env, DEFAULT_PARENT="amma"), memory=512, timeout=29)

    sfn_policy = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["dynamodb:GetItem"], "Resource": f"arn:aws:dynamodb:{REGION}:{ACCOUNT}:table/{TABLE}"},
        {"Effect": "Allow", "Action": ["lambda:InvokeFunction"], "Resource": [escalate_arn, escalate_arn + ":*"]},
        {"Effect": "Allow", "Action": ["logs:CreateLogDelivery", "logs:GetLogDelivery", "logs:UpdateLogDelivery",
                                       "logs:DeleteLogDelivery", "logs:ListLogDeliveries", "logs:PutResourcePolicy",
                                       "logs:DescribeResourcePolicies", "logs:DescribeLogGroups"], "Resource": "*"},
    ]}
    sfn_role = ensure_role(SFN_ROLE, ["states.amazonaws.com"], {"warmcheck-sfn": sfn_policy})
    sm_arn = ensure_state_machine(sfn_role, escalate_arn)

    # the API lambda needs to call the morning lambda and start the state machine
    extra = [
        {"Effect": "Allow", "Action": ["lambda:InvokeFunction"], "Resource": [morning_arn, morning_arn + ":*"]},
        {"Effect": "Allow", "Action": ["states:StartExecution"], "Resource": sm_arn},
        {"Effect": "Allow", "Action": ["states:DescribeExecution"], "Resource": f"arn:aws:states:{REGION}:{ACCOUNT}:execution:{SM_NAME}:*"},
    ]
    ensure_role(LAMBDA_ROLE, ["lambda.amazonaws.com"], lambda_role_policies(extra))
    lam.update_function_configuration(FunctionName=API_FN, Environment={"Variables": dict(
        base_env, DEFAULT_PARENT="amma", MORNING_FUNCTION=MORNING_FN, STATE_MACHINE_ARN=sm_arn,
        VOICE_BUCKET=BUCKET)})
    lam.get_waiter("function_updated_v2").wait(FunctionName=API_FN)

    sched_policy = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["lambda:InvokeFunction"], "Resource": [morning_arn, morning_arn + ":*"]},
        {"Effect": "Allow", "Action": ["states:StartExecution"], "Resource": sm_arn},
    ]}
    sched_role = ensure_role(SCHED_ROLE, ["scheduler.amazonaws.com"], {"warmcheck-scheduler": sched_policy})
    ensure_schedule("warmcheck-morning-0600", "cron(0 6 * * ? *)", morning_arn, sched_role,
                    {"source": "scheduler"}, "Warmcheck 6am sentence for every parent")
    ensure_schedule("warmcheck-escalation-2200", "cron(0 22 * * ? *)", sm_arn, sched_role,
                    {"parentIds": [p["parent_id"] for p in PARENTS], "stage": "nudge"},
                    "Warmcheck 10pm nudge for every parent who has not pressed")
    ensure_schedule("warmcheck-weekly-1900", "cron(0 19 ? * SUN *)", morning_arn, sched_role,
                    {"source": "scheduler", "kind": "weekly"},
                    "Warmcheck Sunday evening summary of the nights already stored")
    ensure_schedule("warmcheck-escalation-0000", "cron(0 0 * * ? *)", sm_arn, sched_role,
                    {"parentIds": [p["parent_id"] for p in PARENTS], "stage": "second"},
                    "Warmcheck midnight second check, the last message of the night")

    for fn in (MORNING_FN, ESCALATE_FN, API_FN):
        put_retention(fn)
    ensure_dashboard()

    api_id = ensure_api(api_arn)
    url = f"https://{api_id}.execute-api.{REGION}.amazonaws.com"
    cdn_url, dist_id = ensure_web(url)
    lam.update_function_configuration(FunctionName=API_FN, Environment={"Variables": dict(
        base_env, DEFAULT_PARENT="amma", MORNING_FUNCTION=MORNING_FN, STATE_MACHINE_ARN=sm_arn, CDN_URL=cdn_url,
        VOICE_BUCKET=BUCKET)})
    lam.get_waiter("function_updated_v2").wait(FunctionName=API_FN)
    out = {"url": url, "cdn": cdn_url, "distribution": dist_id, "api_id": api_id, "table": TABLE, "morning": morning_arn,
           "escalate": escalate_arn, "api": api_arn, "state_machine": sm_arn,
           "dashboard": f"https://{REGION}.console.aws.amazon.com/cloudwatch/home?region={REGION}#dashboards:name=warmcheck"}
    log(json.dumps(out, indent=2))
    with open(os.path.join(ROOT, "infra", "deployed.json"), "w") as f:
        json.dump(out, f, indent=2)
    return out


if __name__ == "__main__":
    main()
