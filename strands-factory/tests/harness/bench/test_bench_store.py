"""BenchStore against in-memory DynamoDB/S3 fakes (see conftest)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from fake_bench import Clock, make_store
from strandly.bench import model
from strandly.bench.store import BenchError, MultipartUpload, summarize


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(clock):
    return make_store(clock)


def test_create_version_queues_v1_then_v2_and_moves_the_meta_pointer(store):
    v1 = store.create_version(repo="yaakovtayeb/ViMax", pr_number=11, interface_notes=" notes ", created_by="alice")
    assert (v1["task_id"], v1["version"], v1["status"]) == ("bench-yaakovtayeb-vimax-pr11", 1, "queued")
    assert v1["interface_notes"] == "notes"
    assert v1["artifacts_prefix"] == "s3://bucket/benchmarks/bench-yaakovtayeb-vimax-pr11/v1/"
    assert v1["test_path_rules"] == list(model.profile_for("yaakovtayeb/vimax").test_path_rules)
    v2 = store.create_version(repo="yaakovtayeb/ViMax", pr_number=11)
    assert v2["version"] == 2
    assert store.get_meta(v1["task_id"])["latest_version"] == 2
    assert store.get_version(v1["task_id"], 1)["status"] == "queued"  # v1 untouched
    assert [v["version"] for v in store.list_versions(v1["task_id"])] == [2, 1]


def test_create_version_retries_a_lost_race(store):
    store.table.fail_next_puts = 1
    assert store.create_version(repo="a/b", pr_number=1)["version"] == 2


def test_create_version_rejects_long_notes(store):
    with pytest.raises(BenchError):
        store.create_version(repo="a/b", pr_number=1, interface_notes="x" * (model.INTERFACE_NOTES_MAX_CHARS + 1))


def test_versions_are_immutable_once_final(store):
    v = store.create_version(repo="a/b", pr_number=1)
    store.update_version(v["task_id"], 1, expect=model.ACTIVE_STATUSES, status="ready")
    with pytest.raises(Exception, match="#status IN"):
        store.update_version(v["task_id"], 1, expect=model.ACTIVE_STATUSES, status="invalid")
    assert store.get_version(v["task_id"], 1)["status"] == "ready"


def test_list_tasks_newest_first_with_latest_and_hides_archived(store, clock):
    a = store.create_version(repo="a/b", pr_number=1)
    clock.now += timedelta(minutes=1)
    b = store.create_version(repo="a/b", pr_number=2)
    for t in (a, b):
        store.update_version(t["task_id"], 1, expect=model.ACTIVE_STATUSES, status="ready")
    rows = store.list_tasks()
    assert [r["task_id"] for r in rows] == [b["task_id"], a["task_id"]]
    assert rows[0]["latest"]["status"] == "ready" and "test_path_rules" not in rows[0]["latest"]
    store.archive(a["task_id"], by="alice")
    assert [r["task_id"] for r in store.list_tasks()] == [b["task_id"]]
    assert len(store.list_tasks(include_archived=True)) == 2


def test_archive_refuses_a_capture_in_flight(store):
    t = store.create_version(repo="a/b", pr_number=1)
    with pytest.raises(BenchError) as e:
        store.archive(t["task_id"], by="x")
    assert e.value.status == 409


def test_archive_and_restore_retag_artifacts_by_copying_in_place(store, clock):
    t = store.create_version(repo="a/b", pr_number=1)
    store.update_version(t["task_id"], 1, expect=model.ACTIVE_STATUSES, status="ready")
    store.put_artifact(model.artifacts_prefix(t["task_id"], 1) + "prompt.md", "hi")
    other = store.put_artifact("benchmarks/bench-a-b-pr10/v1/prompt.md", "untouched")  # prefix sibling
    store.archive(t["task_id"], by="alice")
    obj = store.s3.objects[model.artifacts_prefix(t["task_id"], 1) + "prompt.md"]
    assert obj["Tagging"] == "archived=true" and obj["copies"] == 1
    assert store.s3.objects["benchmarks/bench-a-b-pr10/v1/prompt.md"]["copies"] == 0, other
    assert store.get_meta(t["task_id"])["archived_by"] == "alice"
    assert store.archive(t["task_id"], by="bob")["archived_by"] == "alice"  # idempotent

    clock.now += timedelta(days=10)
    store.restore(t["task_id"], by="bob")
    assert obj["Tagging"] == "" and obj["copies"] == 2
    assert "archived_at" not in store.get_meta(t["task_id"])


def test_restore_refuses_after_the_retention_window(store, clock):
    t = store.create_version(repo="a/b", pr_number=1)
    store.update_version(t["task_id"], 1, expect=model.ACTIVE_STATUSES, status="invalid")
    store.archive(t["task_id"], by="a")
    clock.now += timedelta(days=29)
    with pytest.raises(BenchError, match="gone"):
        store.restore(t["task_id"], by="a")


def test_unknown_task_is_404(store):
    with pytest.raises(BenchError) as e:
        store.archive("bench-x-y-pr1", by="a")
    assert e.value.status == 404


def test_multipart_upload_sends_fixed_parts_and_a_short_last_part(store):
    up = store.multipart("benchmarks/t/v1/base.bundle")
    up.write(b"a" * (9 * 1024 * 1024))
    up.write(b"b" * (8 * 1024 * 1024))
    assert up.complete() == "s3://bucket/benchmarks/t/v1/base.bundle"
    body = store.s3.objects["benchmarks/t/v1/base.bundle"]["Body"]
    assert len(body) == 17 * 1024 * 1024 and up.size == len(body) and len(up.parts) == 3


def test_multipart_upload_of_an_empty_file_still_completes(store):
    up = store.multipart("k")
    up.complete()
    assert store.s3.objects["k"]["Body"] == b""
    assert isinstance(up, MultipartUpload)


def test_summarize_drops_test_lists():
    assert summarize({"task_id": "t", "f2p": ["x"], "counts": {"f2p": 1}}) == {"task_id": "t", "counts": {"f2p": 1}}
