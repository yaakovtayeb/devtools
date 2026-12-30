"""Benchmarks infrastructure: the table, the archived-artifact rule, and the scoped grants."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

if sys.version_info < (3, 11):
    pytest.skip("the CDK app reads uv.lock with tomllib", allow_module_level=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra"))
from stacks.common import Naming  # noqa: E402
from stacks.dashboard_stack import DashboardStack  # noqa: E402
from stacks.data_stack import DataStack  # noqa: E402
from stacks.runtime_iam_stack import RuntimeIamStack  # noqa: E402
from stacks.sandbox_stack import SandboxStack  # noqa: E402
from test_chat_uploads import _actions, _statements  # noqa: E402

_ENV = cdk.Environment(account="111111111111", region="us-west-2")
_NAMING = Naming(name="example-agent", env="preview")
_BUCKET = "example-agent-preview-sessions-111111111111"
_TABLE = "example-agent-preview-benchmarks"
_TABLE_ARN = f"arn:aws:dynamodb:us-west-2:111111111111:table/{_TABLE}"


@pytest.fixture(scope="module")
def data() -> Template:
    return Template.from_stack(DataStack(cdk.App(), "Data", naming=_NAMING, env=_ENV))


def test_the_benchmarks_table_is_on_demand_with_pitr_and_the_recent_gsi(data: Template):
    (table,) = data.find_resources("AWS::DynamoDB::Table", {"Properties": {"TableName": _TABLE}}).values()
    props = table["Properties"]
    assert props["BillingMode"] == "PAY_PER_REQUEST"
    assert props["KeySchema"] == [{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}]
    assert props["PointInTimeRecoverySpecification"] == {"PointInTimeRecoveryEnabled": True}
    (gsi,) = props["GlobalSecondaryIndexes"]
    assert gsi["IndexName"] == "recent"
    assert gsi["KeySchema"] == [{"AttributeName": "gsi_pk", "KeyType": "HASH"}, {"AttributeName": "created_at", "KeyType": "RANGE"}]


def test_archived_benchmark_artifacts_expire_after_30_days_by_tag(data: Template):
    (bucket,) = data.find_resources("AWS::S3::Bucket", {"Properties": {"BucketName": _BUCKET}}).values()
    rules = {r["Id"]: r for r in bucket["Properties"]["LifecycleConfiguration"]["Rules"]}
    rule = rules["expire-benchmarks-archived"]
    assert rule["Prefix"] == "benchmarks/" and rule["ExpirationInDays"] == 30 and rule["Status"] == "Enabled"
    assert rule["TagFilters"] == [{"Key": "archived", "Value": "true"}]
    # No other rule touches benchmark artifacts.
    assert not [r for i, r in rules.items() if i != "expire-benchmarks-archived" and r.get("Prefix", "").startswith("bench")]


def test_the_runtime_writes_benchmarks_without_retagging():
    stack = RuntimeIamStack(cdk.App(), "RuntimeIam", naming=_NAMING, exec_role_names=["agent-role"], session_bucket=_BUCKET, env=_ENV)
    statements = {st.get("Sid"): st for st in _statements(Template.from_stack(stack))}
    assert statements["BenchmarksTable"]["Resource"] == [_TABLE_ARN, f"{_TABLE_ARN}/index/recent"]
    assert "dynamodb:DeleteItem" not in _actions(statements["BenchmarksTable"])
    assert _actions(statements["BenchmarksArtifacts"]) == ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload"]


def test_the_dashboard_gets_the_table_repos_routes_and_retag():
    stack = DashboardStack(
        cdk.App(), "Dashboard", naming=_NAMING, env=_ENV,
        portal_identity={"managedRepositories": ["yaakovtayeb/ViMax", "o/r"]},
    )
    t = Template.from_stack(stack)
    envs = [fn["Properties"].get("Environment", {}).get("Variables", {}) for fn in t.find_resources("AWS::Lambda::Function").values()]
    (read_api,) = [e for e in envs if "STRANDLY_BENCHMARKS_TABLE" in e]
    assert read_api["STRANDLY_BENCHMARKS_TABLE"] == _TABLE
    assert read_api["STRANDLY_BENCH_REPOS"] == "yaakovtayeb/ViMax,o/r"
    statements = {st.get("Sid"): st for st in _statements(t)}
    assert "s3:PutObjectTagging" in _actions(statements["BenchmarksArtifacts"])
    routes = {r["Properties"]["RouteKey"] for r in t.find_resources("AWS::ApiGatewayV2::Route").values()}
    for key in ("GET /api/benchmarks", "POST /api/benchmarks", "GET /api/benchmarks/{task_id}",
                "POST /api/benchmarks/{task_id}/archive", "POST /api/benchmarks/{task_id}/restore",
                "GET /api/benchmark-runs", "POST /api/benchmark-runs", "GET /api/benchmark-runs/{run_id}"):
        assert key in routes, key
    routes_json = json.dumps([r["Properties"] for r in t.find_resources("AWS::ApiGatewayV2::Route").values() if "bench" in r["Properties"]["RouteKey"]])
    assert '"AuthorizationType": "JWT"' in routes_json and "NONE" not in routes_json


def test_the_sandbox_gets_no_benchmark_access():
    stack = SandboxStack(cdk.App(), "Sandbox", naming=_NAMING,
                         asset_directory=str(Path(__file__).resolve().parents[2] / "sandbox"), env=_ENV)
    body = json.dumps(Template.from_stack(stack).to_json())
    assert "benchmarks" not in body and "benchmark-runs" not in body and _BUCKET not in body
