"""MySQL-backed incident aggregation, analysis queue and alert outbox.

Same behaviour as the former SQLite store; only the dialect differs. The SQL is
kept in one place so both the queue semantics and the retention rules stay
identical.
"""

from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from recordhub.external.observability.logging import (
    fingerprint,
    incident_scope,
    raw_error,
    recent_evidence,
)
from recordhub.external.persistence.mysql_organization import MySqlConnection


class _Db:
    """Cursor facade so the shared SQL keeps its ``?`` placeholders."""

    def __init__(self, cursor) -> None:
        self._cursor = cursor

    def execute(self, sql: str, params=()):
        statement = sql.replace("?", "%s").replace("INSERT OR IGNORE", "INSERT IGNORE")
        self._cursor.execute(statement, tuple(params))
        return self._cursor


class IncidentStore:
    def __init__(
        self,
        connection: MySqlConnection,
        *,
        retention_days: int = 3,
        summary_minutes: int = 360,
        clock=time.time,
    ) -> None:
        self.connection = connection
        self.clock, self.retention_days = clock, retention_days
        self.interval = summary_minutes * 60
        self.lock = threading.RLock()
        self.cleanup()

    @contextmanager
    def transaction(self):
        with self.lock, self.connection.cursor_transaction() as cursor:
            yield _Db(cursor)

    def cleanup(self):
        cutoff = self.clock() - self.retention_days * 86400
        with self.transaction() as db:
            db.execute("DELETE FROM outbox WHERE created < ?", (cutoff,))
            db.execute("DELETE FROM analyses WHERE created < ?", (cutoff,))
            db.execute("DELETE FROM incidents WHERE updated < ?", (cutoff,))
            for item in db.execute(
                "SELECT id,evidence FROM incidents WHERE evidence IS NOT NULL"
            ).fetchall():
                evidence = json.loads(item["evidence"])
                kept = [
                    entry
                    for entry in evidence
                    if datetime.fromisoformat(entry["timestamp"]).timestamp() >= cutoff
                ]
                if len(kept) != len(evidence):
                    db.execute(
                        "UPDATE incidents SET evidence=? WHERE id=?",
                        (json.dumps(kept, ensure_ascii=False), item["id"]),
                    )

    @staticmethod
    def _quiet_delay(timestamp, urgent):
        """非紧急告警落在 23:00–08:00 时，推迟到 08:00 再发。"""
        if urgent:
            return 0
        local = datetime.fromtimestamp(timestamp, timezone(timedelta(hours=8)))
        if 8 <= local.hour < 23:
            return 0
        target = local.replace(hour=8, minute=0, second=0, microsecond=0)
        if local.hour >= 23:
            target += timedelta(days=1)
        return target.timestamp()

    @staticmethod
    def _enqueue(db, incident_id, delivery_id, text, now, not_before=0):
        chunks, chunk, size = [], [], 0
        for char in text:
            count = len(char.encode("utf-8"))
            if size + count > 7600:
                chunks.append("".join(chunk))
                chunk, size = [], 0
            chunk.append(char)
            size += count
        if chunk:
            chunks.append("".join(chunk))
        parts = [
            f"【RecordHub 告警】事故 {incident_id} ({index + 1}/{len(chunks)})\n{part}"
            for index, part in enumerate(chunks)
        ]
        db.execute(
            "INSERT OR IGNORE INTO outbox(id,incident_id,created,status,parts,retry_at) "
            "VALUES(?,?,?,'ready',?,?)",
            (delivery_id, incident_id, now, json.dumps(parts, ensure_ascii=False), not_before),
        )

    def _round(self, db, incident, now, urgent):
        analysis_id = uuid4().hex
        stamps = [
            datetime.fromisoformat(entry["timestamp"]).timestamp()
            for entry in json.loads(incident["evidence"])
        ]
        source_time = (
            min(stamps)
            if stamps
            else datetime.fromisoformat(json.loads(incident["event"])["timestamp"]).timestamp()
        )
        db.execute(
            "INSERT INTO analyses(id,incident_id,created,queued_at,status,event,raw,"
            "evidence,urgent,count) VALUES(?,?,?,?,'pending',?,?,?,?,?)",
            (
                analysis_id,
                incident["id"],
                source_time,
                now,
                incident["event"],
                incident["raw"],
                incident["evidence"],
                int(urgent),
                incident["count"],
            ),
        )
        db.execute(
            "UPDATE incidents SET last_report=?,reported_count=count WHERE id=?",
            (now, incident["id"]),
        )
        if urgent:
            self._enqueue(db, incident["id"], analysis_id + ":raw", incident["raw"], source_time)
        return incident["id"]

    def record(self, event, *, urgent=False):
        now = self.clock()
        key = fingerprint(event)
        scope = json.dumps(incident_scope(event), sort_keys=True, ensure_ascii=False)
        encoded = json.dumps(event, ensure_ascii=False)
        evidence = json.dumps(recent_evidence(event, self.retention_days), ensure_ascii=False)
        with self.transaction() as db:
            old = db.execute("SELECT * FROM incidents WHERE fingerprint=?", (key,)).fetchone()
            if old and old["resolved"]:
                db.execute("UPDATE incidents SET fingerprint=NULL WHERE id=?", (old["id"],))
                old = None
            if old:
                db.execute(
                    "UPDATE incidents SET count=count+1,updated=?,event=?,raw=?,evidence=?,"
                    "resolved=0,urgent=max(urgent,?) WHERE id=?",
                    (now, encoded, raw_error(event), evidence, int(urgent), old["id"]),
                )
                item = db.execute("SELECT * FROM incidents WHERE id=?", (old["id"],)).fetchone()
                if urgent and not old["urgent"]:
                    db.execute(
                        "UPDATE analyses SET status='cancelled' WHERE incident_id=? "
                        "AND status IN ('pending','running')",
                        (old["id"],),
                    )
                    db.execute(
                        "UPDATE outbox SET status='cancelled' WHERE incident_id=? AND status='ready'",
                        (old["id"],),
                    )
                    self._round(db, item, now, True)
                elif now - old["last_report"] >= self.interval:
                    self._round(db, item, now, urgent)
                return old["id"]
            incident_id = uuid4().hex
            db.execute(
                "INSERT INTO incidents(id,fingerprint,scope,count,last_report,updated,event,"
                "raw,evidence,urgent) VALUES(?,?,?,1,?,?,?,?,?,?)",
                (
                    incident_id,
                    key,
                    scope,
                    now,
                    now,
                    encoded,
                    raw_error(event),
                    evidence,
                    int(urgent),
                ),
            )
            item = db.execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone()
            return self._round(db, item, now, urgent)

    def schedule_summaries(self):
        now = self.clock()
        with self.transaction() as db:
            for item in db.execute(
                "SELECT * FROM incidents WHERE resolved=0 AND count>reported_count "
                "AND last_report<=? AND updated>=?",
                (now - self.interval, now - self.retention_days * 86400),
            ).fetchall():
                self._round(db, item, now, False)

    def recover(self, event):
        scope = json.dumps(incident_scope(event), sort_keys=True, ensure_ascii=False)
        now = self.clock()
        with self.transaction() as db:
            for item in db.execute(
                "SELECT * FROM incidents WHERE scope=? AND resolved=0", (scope,)
            ).fetchall():
                delivered = db.execute(
                    "SELECT 1 AS hit FROM outbox WHERE incident_id=? AND status='sent'",
                    (item["id"],),
                ).fetchone()
                db.execute(
                    "UPDATE outbox SET status='cancelled' WHERE incident_id=? "
                    "AND status IN ('ready','sending')",
                    (item["id"],),
                )
                if delivered:
                    self._enqueue(
                        db,
                        item["id"],
                        uuid4().hex + ":recovered",
                        f"【已恢复】对应业务范围已明确执行成功。\n执行编号：{event['execution_id']}"
                        f"\n事件编号：{event['event_id']}",
                        now,
                        self._quiet_delay(now, False),
                    )
                db.execute(
                    "UPDATE analyses SET status='cancelled' WHERE incident_id=? "
                    "AND status IN ('pending','running')",
                    (item["id"],),
                )
                db.execute("UPDATE incidents SET resolved=1 WHERE id=?", (item["id"],))

    def claim_analysis(self, owner, timeout):
        now = self.clock()
        with self.transaction() as db:
            item = db.execute(
                "SELECT * FROM analyses WHERE status='pending' "
                "OR (status='running' AND lease<?) ORDER BY urgent DESC,created LIMIT 1",
                (now,),
            ).fetchone()
            if item is None:
                return None
            db.execute(
                "UPDATE analyses SET status='running',attempted=1,owner=?,lease=? WHERE id=?",
                (owner, now + timeout + 30, item["id"]),
            )
            return dict(item)

    def finish_analysis(self, item, owner, text):
        with self.transaction() as db:
            current = db.execute(
                "SELECT * FROM analyses WHERE id=? AND owner=? AND status='running'",
                (item["id"], owner),
            ).fetchone()
            if not current:
                return
            not_before = self._quiet_delay(item["created"], bool(item["urgent"]))
            if text:
                self._enqueue(
                    db,
                    item["incident_id"],
                    item["id"] + ":analysis",
                    text,
                    item["created"],
                    not_before,
                )
            elif not item["urgent"]:
                self._enqueue(
                    db,
                    item["incident_id"],
                    item["id"] + ":raw",
                    item["raw"],
                    item["created"],
                    not_before,
                )
            db.execute(
                "UPDATE analyses SET status='done',event=NULL,raw=NULL,evidence=NULL WHERE id=?",
                (item["id"],),
            )

    def claim_delivery(self, owner):
        now = self.clock()
        with self.transaction() as db:
            db.execute(
                "UPDATE outbox SET status='unknown',error='需要人工核对：超过上游去重窗口' "
                "WHERE status IN ('ready','sending') AND uncertain_since IS NOT NULL "
                "AND uncertain_since<=?",
                (now - 3600,),
            )
            item = db.execute(
                "SELECT * FROM outbox WHERE (status='ready' AND retry_at<=?) "
                "OR (status='sending' AND lease<?) ORDER BY created,id LIMIT 1",
                (now, now),
            ).fetchone()
            if item is None:
                return None
            db.execute(
                "UPDATE outbox SET status='sending',owner=?,lease=? WHERE id=?",
                (owner, now + 90, item["id"]),
            )
            return dict(item)

    def before_send(self, item, owner):
        with self.transaction() as db:
            return (
                db.execute(
                    "UPDATE outbox SET uncertain_since=COALESCE(uncertain_since,?),lease=? "
                    "WHERE id=? AND owner=? AND status='sending'",
                    (self.clock(), self.clock() + 90, item["id"], owner),
                ).rowcount
                == 1
            )

    def sent_part(self, item, owner, next_part, done):
        with self.transaction() as db:
            db.execute(
                "UPDATE outbox SET next_part=?,status=?,uncertain_since=NULL,lease=? "
                "WHERE id=? AND owner=?",
                (
                    next_part,
                    "sent" if done else "sending",
                    self.clock() + 90,
                    item["id"],
                    owner,
                ),
            )

    def delivery_failed(self, item, owner, *, definite=False):
        with self.transaction() as db:
            db.execute(
                "UPDATE outbox SET status='ready',retry_at=?,lease=0,"
                "uncertain_since=CASE WHEN ? THEN NULL ELSE uncertain_since END,error=? "
                "WHERE id=? AND owner=?",
                (
                    self.clock() + 60,
                    int(definite),
                    "接口明确拒绝" if definite else "发送结果不明",
                    item["id"],
                    owner,
                ),
            )

    def pending(self):
        with self.lock:
            rows = self.connection.query(
                "SELECT (SELECT count(*) FROM analyses WHERE status IN ('pending','running')) "
                "+ (SELECT count(*) FROM outbox WHERE status='sending' "
                "OR (status='ready' AND retry_at<=%s)) AS total",
                (self.clock(),),
            )
            return int(rows[0]["total"]) if rows else 0

    def release(self, owner):
        with self.transaction() as db:
            db.execute(
                "UPDATE analyses SET lease=0 WHERE owner=? AND status='running'", (owner,)
            )
            db.execute(
                "UPDATE outbox SET lease=0 WHERE owner=? AND status='sending'", (owner,)
            )
