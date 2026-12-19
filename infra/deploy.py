"""Deploy Warmcheck to AWS. Idempotent: safe to run again after a change.

Creates: DynamoDB table, 3 Lambdas, API Gateway HTTP API, Step Functions state
machine, two EventBridge Scheduler schedules, IAM roles, a CloudWatch dashboard.

    python3 infra/deploy.py
"""
import io
import json
import os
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
    {
        "parent_id": "amma", "name": "Lakshmi", "age": 74, "condition": "COPD",
        "city": "Shimla", "lat": 31.1048, "lon": 77.1734, "language": "hi",
        "pronoun": "her", "child_name": "Karthik",
    },
    {
        "parent_id": "thatha", "name": "Kannan", "age": 79, "condition": "COPD",
        "city": "Ooty", "lat": 11.4102, "lon": 76.6950, "language": "ta",
        "pronoun": "him", "child_name": "Meera",
    },
]
HOUSES = {
    "amma": {"floor": 2, "heater": False, "insulation": "poor"},
    "thatha": {"floor": 1, "heater": True, "insulation": "average"},
}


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
        if "Item" not in ddb.get_item(TableName=TABLE, Key={"pk": {"S": pk}, "sk": {"S": "PROFILE"}}):
            item = {"pk": pk, "sk": "PROFILE", **p}
            ddb.put_item(TableName=TABLE, Item={k: enc(v) for k, v in item.items()})
            log("seed: parent", p["parent_id"])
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
    ]
    stmts.extend(extra)
    return {"warmcheck-core": {"Version": "2012-10-17", "Statement": stmts}}


# -------------------------------------------------------------------- lambda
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
               Runtime="python3.12", Handler="handler.handler")
        _retry(lam.update_function_code, FunctionName=name, ZipFile=zip_bytes)
        _retry(lam.get_waiter("function_updated_v2").wait, FunctionName=name)
        log("lambda: updated", name)
    else:
        _retry(lam.create_function, FunctionName=name, Runtime="python3.12", Role=role_arn,
               Handler="handler.handler", Code={"ZipFile": zip_bytes}, Timeout=timeout,
               MemorySize=memory, Environment={"Variables": env}, Publish=True)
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
        "Comment": "Warmcheck 10pm escalation: if the parent has not pressed today, escalate.",
        "StartAt": "Prepare",
        "States": {
            "Prepare": {
                "Type": "Pass",
                "Parameters": {
                    "parentId.$": "$.parentId",
                    "date.$": "States.ArrayGetItem(States.StringSplit($$.Execution.StartTime, 'T'), 0)",
                },
                "Next": "GetToday",
            },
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
                "Choices": [{"Variable": "$.today.Item.pressed_at.S", "IsPresent": True, "Next": "AlreadyWarm"}],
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
                    "Payload": {"parentId.$": "$.parentId", "date.$": "$.date"},
                },
                "ResultSelector": {"result.$": "$.Payload"},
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
            sfn.update_state_machine(stateMachineArn=existing, definition=definition, roleArn=role_arn)
            log("stepfunctions: updated", SM_NAME)
            return existing
    except ClientError:
        pass
    sm = sfn.create_state_machine(name=SM_NAME, definition=definition, roleArn=role_arn, type="STANDARD")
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
              ("GET", "/api/audio"), ("GET", "/api/runs"), ("GET", "/api/health"),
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
    seed()

    core_policy = lambda_role_policies()
    role_arn = ensure_role(LAMBDA_ROLE, ["lambda.amazonaws.com"], core_policy)

    base_env = {"WARMCHECK_TABLE": TABLE, "BEDROCK_REGION": BEDROCK_REGION,
                "BEDROCK_MODEL": BEDROCK_MODEL, "POLLY_REGION": REGION}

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
        base_env, DEFAULT_PARENT="amma", MORNING_FUNCTION=MORNING_FN, STATE_MACHINE_ARN=sm_arn)})
    lam.get_waiter("function_updated_v2").wait(FunctionName=API_FN)

    sched_policy = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["lambda:InvokeFunction"], "Resource": [morning_arn, morning_arn + ":*"]},
        {"Effect": "Allow", "Action": ["states:StartExecution"], "Resource": sm_arn},
    ]}
    sched_role = ensure_role(SCHED_ROLE, ["scheduler.amazonaws.com"], {"warmcheck-scheduler": sched_policy})
    ensure_schedule("warmcheck-morning-0600", "cron(0 6 * * ? *)", morning_arn, sched_role,
                    {"source": "scheduler"}, "Warmcheck 6am sentence for every parent")
    ensure_schedule("warmcheck-escalation-2200", "cron(0 22 * * ? *)", sm_arn, sched_role,
                    {"parentId": "amma"}, "Warmcheck 10pm escalation when the parent has not pressed")

    for fn in (MORNING_FN, ESCALATE_FN, API_FN):
        put_retention(fn)
    ensure_dashboard()

    api_id = ensure_api(api_arn)
    url = f"https://{api_id}.execute-api.{REGION}.amazonaws.com"
    out = {"url": url, "api_id": api_id, "table": TABLE, "morning": morning_arn,
           "escalate": escalate_arn, "api": api_arn, "state_machine": sm_arn,
           "dashboard": f"https://{REGION}.console.aws.amazon.com/cloudwatch/home?region={REGION}#dashboards:name=warmcheck"}
    log(json.dumps(out, indent=2))
    with open(os.path.join(ROOT, "infra", "deployed.json"), "w") as f:
        json.dump(out, f, indent=2)
    return out


if __name__ == "__main__":
    main()
