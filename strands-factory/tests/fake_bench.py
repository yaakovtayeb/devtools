"""In-memory fakes for the benchmarks store: just the DynamoDB/S3 surface ``BenchStore`` uses."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any


class ConditionFailed(Exception):
    response = {"Error": {"Code": "ConditionalCheckFailedException"}}


def _num(v: Any) -> Any:
    return Decimal(v) if isinstance(v, int) and not isinstance(v, bool) else v


class FakeTable:
    def __init__(self):
        self.items: dict[tuple[str, str], dict[str, Any]] = {}
        self.fail_next_puts = 0  # simulate a lost version race

    def _check(self, cond: str | None, item: dict | None, names: dict, values: dict) -> None:
        if not cond:
            return
        if cond == "attribute_not_exists(pk)":
            ok = item is None
        elif cond == "attribute_not_exists(latest_version) OR latest_version < :v":
            ok = item is None or "latest_version" not in item or item["latest_version"] < values[":v"]
        else:
            m = re.fullmatch(r"#status IN \((.*)\)", cond)
            assert m, f"fake does not understand {cond!r}"
            allowed = {values[k.strip()] for k in m.group(1).split(",")}
            ok = item is not None and item.get(names["#status"]) in allowed
        if not ok:
            raise ConditionFailed(cond)

    def put_item(self, Item, ConditionExpression=None):
        key = (Item["pk"], Item["sk"])
        if self.fail_next_puts:
            self.fail_next_puts -= 1
            # Another writer took this version first.
            self.items.setdefault(key, {"pk": Item["pk"], "sk": Item["sk"], "version": Decimal(int(Item["sk"][2:]))})
            raise ConditionFailed("race")
        self._check(ConditionExpression, self.items.get(key), {}, {})
        self.items[key] = {k: _num(v) for k, v in Item.items()}

    def get_item(self, Key, ConsistentRead=False):
        item = self.items.get((Key["pk"], Key["sk"]))
        return {"Item": dict(item)} if item else {}

    def update_item(self, Key, UpdateExpression, ExpressionAttributeValues=None, ExpressionAttributeNames=None, ConditionExpression=None):
        names, values = ExpressionAttributeNames or {}, ExpressionAttributeValues or {}
        key = (Key["pk"], Key["sk"])
        current = self.items.get(key)
        self._check(ConditionExpression, current, names, values)
        item = dict(current or {"pk": Key["pk"], "sk": Key["sk"]})
        for clause in re.findall(r"(SET|REMOVE) ((?:(?!\bSET\b|\bREMOVE\b).)*)", UpdateExpression):
            verb, body = clause
            for part in [p.strip() for p in re.split(r",(?![^(]*\))", body) if p.strip()]:
                if verb == "REMOVE":
                    item.pop(names.get(part, part), None)
                    continue
                left, right = [x.strip() for x in part.split("=", 1)]
                attr = names.get(left, left)
                m = re.fullmatch(r"if_not_exists\((\w+), (:\w+)\)", right)
                if m:
                    item.setdefault(attr, _num(values[m.group(2)]))
                else:
                    item[attr] = _num(values[right])
        self.items[key] = item

    def query(self, KeyConditionExpression, ExpressionAttributeValues, IndexName=None, ScanIndexForward=True, Limit=None, ExclusiveStartKey=None, ConsistentRead=False):
        vals = ExpressionAttributeValues
        if IndexName:
            rows = [i for i in self.items.values() if i.get("gsi_pk") == vals[":g"]]
            rows.sort(key=lambda i: i.get("created_at", ""), reverse=not ScanIndexForward)
        else:
            rows = [i for i in self.items.values() if i["pk"] == vals[":pk"]]
            if ":v" in vals:
                rows = [i for i in rows if i["sk"].startswith(vals[":v"])]
            rows.sort(key=lambda i: i["sk"], reverse=not ScanIndexForward)
        if Limit:
            rows = rows[:Limit]
        return {"Items": [dict(r) for r in rows]}


class FakeS3:
    def __init__(self):
        self.objects: dict[str, dict[str, Any]] = {}
        self.uploads: dict[str, list] = {}

    def put_object(self, Bucket, Key, Body, ContentType=None):
        self.objects[Key] = {"Body": Body, "ContentType": ContentType, "Tagging": "", "Metadata": {}, "copies": 0}

    def get_object(self, Bucket, Key):
        import io

        return {"Body": io.BytesIO(self.objects[Key]["Body"])}

    def head_object(self, Bucket, Key):
        o = self.objects[Key]
        return {"ContentType": o["ContentType"], "Metadata": dict(o["Metadata"])}

    def copy_object(self, Bucket, Key, CopySource, MetadataDirective, Metadata, ContentType, TaggingDirective, Tagging):
        assert CopySource == {"Bucket": Bucket, "Key": Key} and MetadataDirective == "REPLACE"
        o = self.objects[Key]
        o.update(Metadata=Metadata, ContentType=ContentType, Tagging=Tagging, copies=o["copies"] + 1)

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)]}

    def create_multipart_upload(self, Bucket, Key, ContentType):
        self.uploads[Key] = []
        return {"UploadId": f"up-{Key}"}

    def upload_part(self, Bucket, Key, UploadId, PartNumber, Body):
        self.uploads[Key].append(Body)
        return {"ETag": f"e{PartNumber}"}

    def complete_multipart_upload(self, Bucket, Key, UploadId, MultipartUpload):
        assert [p["PartNumber"] for p in MultipartUpload["Parts"]] == list(range(1, len(self.uploads[Key]) + 1))
        self.put_object(Bucket, Key, b"".join(self.uploads.pop(Key)), "application/octet-stream")

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self.uploads.pop(Key, None)


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now



def make_store(clock: Clock | None = None):
    from strandly.bench.store import BenchStore

    return BenchStore("bench", "bucket", table=FakeTable(), s3=FakeS3(), clock=clock or Clock())
