"""The benchmarks table (tasks + runs, single-table) and the S3 artifacts (spec §4).

Rows:

* ``pk=task#<id>, sk=meta`` — one per task: repo, PR, ``latest_version``, the archive flag, and
  ``gsi_pk="task"`` + ``created_at`` so the ``recent`` GSI lists tasks newest first.
* ``pk=task#<id>, sk=v#0001`` — one per version. Immutable once ``ready``/``invalid``.
* ``pk=run#<id>, sk=meta`` (``gsi_pk="run"``) and ``sk=case#…`` — benchmark runs (phase 3).

Archiving copies each artifact onto itself with the ``archived=true`` tag. A lifecycle rule
counts days from an object's creation, so the copy is what starts the 30 days at archive time.
The bucket is versioned: the replaced version is removed by its noncurrent-version rule.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from strandly.bench import model

logger = logging.getLogger(__name__)

GSI_NAME = "recent"
GSI_TASK = "task"
GSI_RUN = "run"
_MAX_VERSION_RETRIES = 5
INLINE_TESTS_MAX_BYTES = 150_000  # DynamoDB items cap at 400 KB; larger test lists live in S3
_PART_SIZE = 8 * 1024 * 1024  # every part but the last must be >= 5 MiB


class BenchError(Exception):
    """A request the store refuses (unknown task, wrong state); carries an HTTP-ish status."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def plain(value: Any) -> Any:
    """DynamoDB resource values → JSON-native (``Decimal`` → int/float, sets → sorted lists)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, set):
        return sorted(plain(v) for v in value)
    return value


def _strip_keys(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in plain(item).items() if k not in ("pk", "sk", "gsi_pk")}


def _conditional_failed(error: Exception) -> bool:
    code = getattr(error, "response", {}).get("Error", {}).get("Code")
    return code == "ConditionalCheckFailedException"


class BenchStore:
    """Boto3 resources are built lazily and injectable (``table=``, ``s3=``) for tests."""

    def __init__(
        self,
        table_name: str,
        bucket: str | None,
        *,
        region: str | None = None,
        table: Any | None = None,
        s3: Any | None = None,
        clock: Any = None,
    ):
        self.table_name = table_name
        self.bucket = bucket
        self.region = region
        self._table = table
        self._s3 = s3
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    # ---- clients -------------------------------------------------------------------

    @property
    def table(self) -> Any:
        if self._table is None:
            import boto3

            self._table = boto3.resource("dynamodb", region_name=self.region).Table(self.table_name)
        return self._table

    @property
    def s3(self) -> Any:
        if self._s3 is None:
            import boto3

            self._s3 = boto3.client("s3", region_name=self.region)
        return self._s3

    def _now(self) -> str:
        return self._clock().strftime("%Y-%m-%dT%H:%M:%SZ")

    # ---- tasks ---------------------------------------------------------------------

    def get_meta(self, task_id: str) -> dict[str, Any] | None:
        item = self.table.get_item(Key={"pk": f"task#{task_id}", "sk": "meta"}, ConsistentRead=True).get("Item")
        return _strip_keys(item) if item else None

    def latest_version_number(self, task_id: str) -> int:
        resp = self.table.query(
            KeyConditionExpression="pk = :pk AND begins_with(sk, :v)",
            ExpressionAttributeValues={":pk": f"task#{task_id}", ":v": "v#"},
            ScanIndexForward=False,
            Limit=1,
            ConsistentRead=True,
        )
        items = resp.get("Items") or []
        return int(items[0]["version"]) if items else 0

    def create_version(
        self,
        *,
        repo: str,
        pr_number: int,
        interface_notes: str = "",
        created_by: str | None = None,
    ) -> dict[str, Any]:
        """Queue the next version of ``repo#pr_number``'s task. Returns the new version record."""
        task_id = model.task_id_for(repo, pr_number)
        notes = (interface_notes or "").strip()
        if len(notes) > model.INTERFACE_NOTES_MAX_CHARS:
            raise BenchError(f"interface notes longer than {model.INTERFACE_NOTES_MAX_CHARS} characters")
        profile = model.profile_for(repo)
        now = self._now()
        for _ in range(_MAX_VERSION_RETRIES):
            version = self.latest_version_number(task_id) + 1
            record = {
                "task_id": task_id,
                "version": version,
                "repo": repo,
                "pr_number": pr_number,
                "pr_url": f"https://github.com/{repo}/pull/{pr_number}",
                "status": model.STATUS_QUEUED,
                "interface_notes": notes,
                "artifacts_prefix": f"s3://{self.bucket}/{model.artifacts_prefix(task_id, version)}",
                "capture_session_key": model.capture_session_key(task_id, version),
                "created_by": created_by or "",
                "created_at": now,
                "updated_at": now,
                **profile.to_record(),
            }
            try:
                self.table.put_item(
                    Item={"pk": f"task#{task_id}", "sk": model.version_sk(version), **record},
                    ConditionExpression="attribute_not_exists(pk)",
                )
            except Exception as e:  # noqa: BLE001 — retry only the version race
                if _conditional_failed(e):
                    continue
                raise
            self._touch_meta(task_id, repo=repo, pr_number=pr_number, version=version, now=now)
            return record
        raise BenchError(f"could not assign a version for {task_id}: too many concurrent captures", 409)

    def _touch_meta(self, task_id: str, *, repo: str, pr_number: int, version: int, now: str) -> None:
        try:
            self.table.update_item(
                Key={"pk": f"task#{task_id}", "sk": "meta"},
                UpdateExpression=(
                    "SET latest_version = :v, updated_at = :now, repo = :repo, pr_number = :pr, "
                    "gsi_pk = :g, created_at = if_not_exists(created_at, :now), task_id = :id"
                ),
                ConditionExpression="attribute_not_exists(latest_version) OR latest_version < :v",
                ExpressionAttributeValues={
                    ":v": version, ":now": now, ":repo": repo, ":pr": pr_number, ":g": GSI_TASK, ":id": task_id,
                },
            )
        except Exception as e:  # noqa: BLE001 — a newer version already moved the pointer
            if not _conditional_failed(e):
                raise

    def get_version(self, task_id: str, version: int) -> dict[str, Any] | None:
        item = self.table.get_item(
            Key={"pk": f"task#{task_id}", "sk": model.version_sk(version)}, ConsistentRead=True
        ).get("Item")
        return _strip_keys(item) if item else None

    def list_versions(self, task_id: str) -> list[dict[str, Any]]:
        out, start = [], None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": "pk = :pk AND begins_with(sk, :v)",
                "ExpressionAttributeValues": {":pk": f"task#{task_id}", ":v": "v#"},
                "ScanIndexForward": False,
            }
            if start:
                kwargs["ExclusiveStartKey"] = start
            resp = self.table.query(**kwargs)
            out += [_strip_keys(i) for i in resp.get("Items") or []]
            start = resp.get("LastEvaluatedKey")
            if not start:
                return out

    def list_tasks(self, *, include_archived: bool = False, limit: int = 200) -> list[dict[str, Any]]:
        """Task metas newest first, each with its latest version under ``latest``."""
        metas: list[dict[str, Any]] = []
        start = None
        while len(metas) < limit:
            kwargs: dict[str, Any] = {
                "IndexName": GSI_NAME,
                "KeyConditionExpression": "gsi_pk = :g",
                "ExpressionAttributeValues": {":g": GSI_TASK},
                "ScanIndexForward": False,
            }
            if start:
                kwargs["ExclusiveStartKey"] = start
            resp = self.table.query(**kwargs)
            for item in resp.get("Items") or []:
                meta = _strip_keys(item)
                if include_archived or not meta.get("archived_at"):
                    metas.append(meta)
            start = resp.get("LastEvaluatedKey")
            if not start:
                break
        metas = metas[:limit]
        for meta in metas:
            latest = self.get_version(meta["task_id"], int(meta.get("latest_version") or 0))
            meta["latest"] = summarize(latest) if latest else None
        return metas

    def update_version(self, task_id: str, version: int, *, expect: frozenset[str], **fields: Any) -> None:
        """Set ``fields`` on a version whose status is in ``expect`` (versions are immutable once final)."""
        fields = {**fields, "updated_at": self._now()}
        names = {f"#f{i}": k for i, k in enumerate(fields)}
        values = {f":f{i}": v for i, v in enumerate(fields.values())}
        statuses = {f":s{i}": s for i, s in enumerate(sorted(expect))}
        self.table.update_item(
            Key={"pk": f"task#{task_id}", "sk": model.version_sk(version)},
            UpdateExpression="SET " + ", ".join(f"#f{i} = :f{i}" for i in range(len(fields))),
            ConditionExpression=f"#status IN ({', '.join(statuses)})",
            ExpressionAttributeNames={**names, "#status": "status"},
            ExpressionAttributeValues={**values, **statuses},
        )

    # ---- archive / restore ---------------------------------------------------------

    def archive(self, task_id: str, *, by: str | None) -> dict[str, Any]:
        meta = self.get_meta(task_id)
        if meta is None:
            raise BenchError(f"unknown task {task_id}", 404)
        if meta.get("archived_at"):
            return meta
        active = [v for v in self.list_versions(task_id) if v.get("status") in model.ACTIVE_STATUSES]
        if active:
            raise BenchError(f"{task_id} v{active[0]['version']} is still {active[0]['status']}", 409)
        now = self._now()
        self._retag(task_id, archived=True, now=now)
        self.table.update_item(
            Key={"pk": f"task#{task_id}", "sk": "meta"},
            UpdateExpression="SET archived_at = :now, archived_by = :by, updated_at = :now",
            ExpressionAttributeValues={":now": now, ":by": by or ""},
        )
        return {**meta, "archived_at": now, "archived_by": by or ""}

    def restore(self, task_id: str, *, by: str | None) -> dict[str, Any]:
        meta = self.get_meta(task_id)
        if meta is None:
            raise BenchError(f"unknown task {task_id}", 404)
        archived_at = meta.get("archived_at")
        if not archived_at:
            return meta
        when = datetime.strptime(archived_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        # One day short of the rule: S3 runs lifecycle expiry once a day, so day 30 is not safe.
        if self._clock() - when >= timedelta(days=model.ARCHIVE_RETENTION_DAYS - 1):
            raise BenchError(f"{task_id} was archived on {archived_at}; its artifacts are gone", 409)
        self._retag(task_id, archived=False, now=self._now())
        self.table.update_item(
            Key={"pk": f"task#{task_id}", "sk": "meta"},
            UpdateExpression="REMOVE archived_at, archived_by SET restored_by = :by, updated_at = :now",
            ExpressionAttributeValues={":now": self._now(), ":by": by or ""},
        )
        meta.pop("archived_at", None)
        meta.pop("archived_by", None)
        return meta

    def _retag(self, task_id: str, *, archived: bool, now: str) -> int:
        if not self.bucket:
            return 0
        prefix = f"{model.ARTIFACTS_PREFIX}/{task_id}/"
        tagging = f"{model.ARCHIVED_TAG_KEY}={model.ARCHIVED_TAG_VALUE}" if archived else ""
        count = 0
        for key in self._keys(prefix):
            head = self.s3.head_object(Bucket=self.bucket, Key=key)
            self.s3.copy_object(
                Bucket=self.bucket,
                Key=key,
                CopySource={"Bucket": self.bucket, "Key": key},
                # Copying onto itself needs a metadata change; it also resets the expiry clock.
                MetadataDirective="REPLACE",
                Metadata={**(head.get("Metadata") or {}), "bench-archive-state": "archived" if archived else "active", "bench-retagged-at": now},
                ContentType=head.get("ContentType") or "binary/octet-stream",
                TaggingDirective="REPLACE",
                Tagging=tagging,
            )
            count += 1
        return count

    def _keys(self, prefix: str) -> list[str]:
        keys, token = [], None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self.s3.list_objects_v2(**kwargs)
            keys += [o["Key"] for o in resp.get("Contents") or []]
            token = resp.get("NextContinuationToken")
            if not token:
                return keys

    # ---- artifacts -----------------------------------------------------------------

    def put_artifact(self, key: str, body: bytes | str, content_type: str = "text/plain; charset=utf-8") -> str:
        if not self.bucket:
            raise BenchError("no artifact bucket configured", 503)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
        return f"s3://{self.bucket}/{key}"

    def put_json(self, key: str, value: Any) -> str:
        return self.put_artifact(key, json.dumps(value, indent=2, sort_keys=True, default=str), "application/json")

    def get_artifact(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()

    def multipart(self, key: str, content_type: str = "application/octet-stream") -> MultipartUpload:
        if not self.bucket:
            raise BenchError("no artifact bucket configured", 503)
        return MultipartUpload(self.s3, self.bucket, key, content_type)

    # ---- runs (read side; the runner is phase 3) -----------------------------------

    def list_runs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        resp = self.table.query(
            IndexName=GSI_NAME,
            KeyConditionExpression="gsi_pk = :g",
            ExpressionAttributeValues={":g": GSI_RUN},
            ScanIndexForward=False,
            Limit=limit,
        )
        return [_strip_keys(i) for i in resp.get("Items") or []]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        items, start = [], None
        while True:
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": "pk = :pk",
                "ExpressionAttributeValues": {":pk": f"run#{run_id}"},
            }
            if start:
                kwargs["ExclusiveStartKey"] = start
            resp = self.table.query(**kwargs)
            items += resp.get("Items") or []
            start = resp.get("LastEvaluatedKey")
            if not start:
                break
        meta = next((i for i in items if i.get("sk") == "meta"), None)
        if meta is None:
            return None
        run = _strip_keys(meta)
        run["cases"] = [_strip_keys(i) for i in items if str(i.get("sk", "")).startswith("case#")]
        return run


class MultipartUpload:
    """Stream large artifacts (the git bundle) to S3 in fixed-size parts."""

    def __init__(self, s3: Any, bucket: str, key: str, content_type: str):
        self.s3, self.bucket, self.key = s3, bucket, key
        self.upload_id = s3.create_multipart_upload(Bucket=bucket, Key=key, ContentType=content_type)["UploadId"]
        self.parts: list[dict[str, Any]] = []
        self._buffer = b""
        self.size = 0

    def write(self, data: bytes) -> None:
        self._buffer += data
        self.size += len(data)
        while len(self._buffer) >= _PART_SIZE:
            self._send(self._buffer[:_PART_SIZE])

    def _send(self, chunk: bytes) -> None:
        number = len(self.parts) + 1
        resp = self.s3.upload_part(Bucket=self.bucket, Key=self.key, UploadId=self.upload_id, PartNumber=number, Body=chunk)
        self.parts.append({"ETag": resp["ETag"], "PartNumber": number})
        self._buffer = self._buffer[len(chunk):]

    def complete(self) -> str:
        if self._buffer or not self.parts:
            self._send(self._buffer)
        self.s3.complete_multipart_upload(
            Bucket=self.bucket, Key=self.key, UploadId=self.upload_id, MultipartUpload={"Parts": self.parts}
        )
        return f"s3://{self.bucket}/{self.key}"

    def abort(self) -> None:
        try:
            self.s3.abort_multipart_upload(Bucket=self.bucket, Key=self.key, UploadId=self.upload_id)
        except Exception:  # noqa: BLE001 — best effort; the bucket's 7-day rule cleans up anyway
            logger.warning("bench: could not abort multipart upload of %s", self.key)


_SUMMARY_FIELDS = (
    "task_id", "version", "repo", "pr_number", "pr_url", "issue_number", "status", "invalid_reason",
    "counts", "warnings", "created_by", "created_at", "updated_at", "merged_at", "title",
)


def summarize(record: dict[str, Any]) -> dict[str, Any]:
    """The list-view slice of a version record (no test id lists)."""
    return {k: record[k] for k in _SUMMARY_FIELDS if k in record}
