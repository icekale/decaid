from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import make_shot
from quality_lab import notify, reviews, store
from quality_lab.client import DecaidClient
from quality_lab.config import ConfigError, load_config
from quality_lab.incremental import IncrementalSync
from quality_lab.sync import perform_sync
from quality_lab.time_utils import to_utc_iso
from test_api_cli import SOURCE, _json, api

SECRET = "s3cret-value-0123456789"


class Receiver:
    def __init__(self):
        self.requests = []
        self.responses = []
        self.delay = 0.0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                       "body": body})
                if outer.delay:
                    time.sleep(outer.delay)
                status, location = outer.responses.pop(0) if outer.responses else (200, None)
                payload = b'{"code":200}' if status == 200 else b"{}"
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = _handle

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    def close(self):
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def receiver():
    server = Receiver()
    try:
        yield server
    finally:
        server.close()


def now_utc(minutes=0):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def live_shot(key, minutes=-5):
    return make_shot(key, timestamp=now_utc(minutes))


def webhook(url, secret=SECRET):
    return notify.Destination("webhook", url, secret)


def outbox(db):
    return [dict(row) for row in db.execute("SELECT * FROM notification_outbox ORDER BY id")]


def drain(db, destinations, minutes=0, zone="Asia/Shanghai", ui_base=None, include_bean=False):
    return notify.drain(db, source=SOURCE, destinations=destinations, ui_base_url=ui_base, zone=zone,
                        include_bean=include_bean, now=to_utc_iso(now_dt(minutes)), opener=notify.OPENER)


def now_dt(minutes=0):
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def test_channels_are_off_by_default_and_secrets_stay_out_of_repr():
    config = load_config({})
    assert config.notify_destinations == () and config.ui_base_url is None and config.notify_include_bean is False
    config = load_config({
        "QUALITY_LAB_NOTIFY_WEBHOOK_URL": "https://hooks.example.net/path-secret-token",
        "QUALITY_LAB_NOTIFY_WEBHOOK_SECRET": SECRET,
        "QUALITY_LAB_NOTIFY_BARK_KEY": "BarkKey123456",
        "QUALITY_LAB_NOTIFY_HOME_ASSISTANT_URL": "http://ha.lan:8123/api/webhook/ha-hook-id",
        "QUALITY_LAB_UI_BASE_URL": "https://decaid.example.net/quality/",
    })
    assert [item.channel for item in config.notify_destinations] == ["webhook", "bark", "home_assistant"]
    assert load_config({"QUALITY_LAB_NOTIFY_INCLUDE_BEAN": "true"}).notify_include_bean is True
    text = repr(config) + repr(config.notify_destinations)
    for secret in (SECRET, "path-secret-token", "BarkKey123456", "ha-hook-id", "decaid.example.net"):
        assert secret not in text
    bark = config.notify_destinations[1]
    assert bark.url == "https://api.day.app/BarkKey123456"


@pytest.mark.parametrize("environ", [
    {"QUALITY_LAB_NOTIFY_WEBHOOK_URL": "http://hooks.example.net/x"},
    {"QUALITY_LAB_NOTIFY_WEBHOOK_URL": "https://user:pw@hooks.example.net/x"},
    {"QUALITY_LAB_NOTIFY_WEBHOOK_URL": "https://hooks.example.net/x?token=1"},
    {"QUALITY_LAB_NOTIFY_WEBHOOK_URL": "https://hooks.example.net/x", "QUALITY_LAB_NOTIFY_WEBHOOK_SECRET": "short"},
    {"QUALITY_LAB_NOTIFY_BARK_KEY": "bad/key"},
    {"QUALITY_LAB_UI_BASE_URL": "http://decaid.example.net/quality"},
    {"QUALITY_LAB_UI_BASE_URL": "https://decaid.example.net/quality?x=1"},
    {"QUALITY_LAB_NOTIFY_INCLUDE_BEAN": "yes"},
])
def test_invalid_notification_settings_fail_without_echoing_values(environ):
    with pytest.raises(ConfigError) as caught:
        load_config(environ)
    assert "example.net" not in str(caught.value) and "short" not in str(caught.value)


def test_local_http_is_allowed_for_tests_and_lan_only():
    assert load_config({"QUALITY_LAB_UI_BASE_URL": "http://127.0.0.1:8787/"}).ui_base_url == "http://127.0.0.1:8787/"
    assert load_config({"QUALITY_LAB_NOTIFY_HOME_ASSISTANT_URL": "http://homeassistant.local:8123/api/webhook/x"})
    assert load_config({"QUALITY_LAB_NOTIFY_HOME_ASSISTANT_URL": "http://192.168.5.10:8123/api/webhook/x"})


def test_fingerprint_changes_with_destination_and_deep_link_encodes_identity():
    a = notify.Destination("webhook", "https://a.example/1")
    assert a.fingerprint == notify.Destination("webhook", "https://a.example/1").fingerprint
    assert a.fingerprint != notify.Destination("webhook", "https://a.example/2").fingerprint
    link = notify.deep_link("https://decaid.example/quality/", "decaid-local-1a2b", "c/d e&f#g", "taste")
    assert link == "https://decaid.example/quality/#source=decaid-local-1a2b&shot=c%2Fd%20e%26f%23g&view=taste"
    assert notify.deep_link(None, "s", "x", "taste") is None


def test_first_sync_is_history_and_later_live_shot_is_queued_once(db, fake_decaid, receiver):
    fake_decaid.shots = {"old": make_shot("old", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert outbox(db) == []
    assert db.execute("SELECT count(*) FROM notification_baseline").fetchone()[0] == 1
    fake_decaid.shots["new"] = live_shot("new")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    rows = outbox(db)
    assert [(row["source_shot_id"], row["status"]) for row in rows] == [("new", "pending")]
    assert rows[0]["fingerprint"] == dest[0].fingerprint
    assert receiver.url not in json.dumps(rows) and SECRET not in json.dumps(rows)


def test_incremental_first_poll_on_empty_source_establishes_baseline(db, fake_decaid):
    fake_decaid.shots = {}
    worker = IncrementalSync(DecaidClient(fake_decaid.url, max_retries=0), SOURCE)
    assert worker.poll(db)["status"] == "ok"
    assert db.execute("SELECT count(*) FROM notification_baseline WHERE source_instance = ?",
                      (SOURCE,)).fetchone()[0] == 1


def test_backfill_revision_restore_and_untimed_shots_are_not_queued(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["old"] = make_shot("old", timestamp="2026-01-11T08:00:00+08:00")
    fake_decaid.shots["naive"] = make_shot("naive", timestamp=now_utc(-1).replace("+00:00", ""))
    fake_decaid.shots["future"] = live_shot("future", minutes=10)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert outbox(db) == []
    fake_decaid.shots["seed"]["annotations"]["enjoyment"] = 5
    fake_decaid.shots["old"]["annotations"]["actualYield"] = 40
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert outbox(db) == []
    del fake_decaid.shots["old"]
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["old"] = make_shot("old", timestamp="2026-01-11T08:00:00+08:00")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert outbox(db) == []


def test_old_or_missing_baseline_sources_are_isolated(db, fake_decaid, receiver):
    dest = (webhook(receiver.url + "/hook"),)
    fake_decaid.shots = {"a": make_shot("a", timestamp="2026-01-10T08:00:00+08:00")}
    perform_sync(db, DecaidClient(fake_decaid.url), "source-a", destinations=dest)
    fake_decaid.shots["b"] = live_shot("b")
    perform_sync(db, DecaidClient(fake_decaid.url), "source-b", destinations=dest)
    assert outbox(db) == []
    fake_decaid.shots["c"] = live_shot("c")
    perform_sync(db, DecaidClient(fake_decaid.url), "source-a", destinations=dest)
    assert {(row["source_instance"], row["source_shot_id"]) for row in outbox(db)} == {
        ("source-a", "b"), ("source-a", "c")}


def test_send_success_signs_payload_and_omits_bean_by_default(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["new"] = live_shot("new")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert drain(db, dest, ui_base="https://decaid.example/quality/")["sent"] == 1
    request = receiver.requests[0]
    body = request["body"]
    assert request["method"] == "POST" and request["headers"]["Content-Type"] == "application/json"
    timestamp = request["headers"]["X-Quality-Lab-Timestamp"]
    expected = "sha256=" + hmac.new(SECRET.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    assert request["headers"]["X-Quality-Lab-Signature"] == expected
    payload = json.loads(body)
    assert payload["event_id"] == notify._event_id(SOURCE, "new", notify.KIND, dest[0].fingerprint)
    assert payload["type"] == "shot.created"
    assert payload["shot"]["id"] == "new" and "coffee" not in body.decode() and "batch" not in payload["shot"]
    assert payload["links"]["taste"].startswith("https://decaid.example/quality/#source=")
    assert "view=taste" in payload["links"]["taste"] and "view=report" in payload["links"]["report"]
    assert outbox(db)[0]["status"] == "sent"


def test_bark_and_home_assistant_use_documented_request_shapes(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    destinations = (notify.Destination("bark", receiver.url + "/KEY123456"),
                    notify.Destination("home_assistant", receiver.url + "/api/webhook/ha-id"))
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=destinations)
    fake_decaid.shots["new"] = live_shot("new")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=destinations)
    assert drain(db, destinations, ui_base="https://decaid.example/quality/")["sent"] == 2
    by_path = {request["path"].split("?")[0]: request for request in receiver.requests}
    bark = next(request for request in receiver.requests if request["path"].startswith("/KEY123456/"))
    assert bark["method"] == "GET"
    parts = urllib.parse.urlsplit(bark["path"])
    assert len(parts.path.split("/")) == 4
    query = urllib.parse.parse_qs(parts.query)
    assert query["group"] == ["quality-lab"] and query["url"][0].startswith("https://decaid.example/quality/#")
    ha = by_path["/api/webhook/ha-id"]
    assert ha["method"] == "POST" and json.loads(ha["body"])["shot"]["id"] == "new"


def test_retries_then_gives_up_without_storing_urls_or_bodies(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook?token=queryleak"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["new"] = live_shot("new")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    receiver.responses = [(503, None)] * 4
    drain(db, dest)
    row = outbox(db)[0]
    assert row["status"] == "pending" and row["attempts"] == 1 and row["last_error"] == "http_503"
    assert drain(db, dest, minutes=0)["sent"] == 0
    drain(db, dest, minutes=2)
    assert outbox(db)[0]["attempts"] == 2
    drain(db, dest, minutes=10)
    assert outbox(db)[0]["attempts"] == 3 and outbox(db)[0]["status"] == "pending"
    drain(db, dest, minutes=30)
    row = outbox(db)[0]
    assert row["status"] == "failed" and row["attempts"] == 4
    stored = json.dumps(outbox(db)) + json.dumps(db.execute("SELECT * FROM notification_baseline").fetchall(), default=str)
    assert "queryleak" not in stored and "127.0.0.1" not in stored and SECRET not in stored


def test_redirects_are_not_followed_and_are_permanent_failures(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["new"] = live_shot("new")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    receiver.responses = [(302, receiver.url + "/elsewhere")]
    drain(db, dest)
    assert outbox(db)[0]["status"] == "failed" and outbox(db)[0]["last_error"] == "http_302"
    assert [request["path"] for request in receiver.requests] == ["/hook"]


def test_rated_or_removed_shots_are_cancelled_before_sending(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["rated"] = live_shot("rated")
    fake_decaid.shots["gone"] = live_shot("gone")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    row = store.get_shot_row(db, SOURCE, "rated")
    version = reviews.current(db, SOURCE, "rated")["version"]
    reviews.save(db, SOURCE, "rated", {"source_instance": SOURCE, "base_revision_id": row["current_revision_id"],
                                      "expected_version": version, "review": {"state": "accepted", "rating": 7}})
    db.execute("UPDATE source_shots SET soft_deleted_at = ? WHERE source_shot_id = 'gone'", ("2026-01-01T00:00:00Z",))
    drain(db, dest)
    reasons = {row["source_shot_id"]: (row["status"], row["last_error"]) for row in outbox(db)}
    assert reasons == {"rated": ("cancelled", "ineligible"), "gone": ("cancelled", "deleted")}
    assert receiver.requests == []


def test_one_sync_queues_at_most_three_shots_and_one_digest(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    for i in range(5):
        fake_decaid.shots[f"n{i}"] = live_shot(f"n{i}", minutes=-i - 1)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    rows = outbox(db)
    assert sorted((row["kind"], row["item_count"]) for row in rows) == [
        ("shot.created", 1), ("shot.created", 1), ("shot.created", 1), ("shots.digest", 2)]
    assert drain(db, dest)["sent"] == 4
    assert len(receiver.requests) == 4
    digest = json.loads(next(request["body"] for request in receiver.requests if b"shots.digest" in request["body"]))
    assert digest["message"] == "另有 2 杯新萃取待品饮"
    moved = (webhook(receiver.url + "/other"),)
    assert drain(db, moved)["sent"] == 0
    assert {row["last_error"] for row in outbox(db) if row["status"] == "cancelled"} == set()


def test_destination_change_cancels_only_unsent_rows(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["n0"] = live_shot("n0")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    receiver.responses = [(500, None)] * 4
    drain(db, dest)
    moved = (webhook(receiver.url + "/other"),)
    assert drain(db, moved)["sent"] == 0
    assert {row["last_error"] for row in outbox(db)} == {"superseded"}


def test_server_limits_pending_delivery_to_the_active_source(db, fake_decaid, receiver):
    dest = _queue_one(db, fake_decaid, receiver)
    notify.drain(db, source="other", destinations=dest, ui_base_url=None, zone="Asia/Shanghai",
                 include_bean=False, now=to_utc_iso(now_dt()))
    assert receiver.requests == []
    assert outbox(db)[0]["status"] == "pending"
    assert drain(db, dest)["sent"] == 1


def test_disabled_destinations_retire_pending_retries(db, fake_decaid, receiver):
    dest = _queue_one(db, fake_decaid, receiver)
    receiver.responses = [(503, None)]
    assert drain(db, dest)["retry"] == 1
    drain(db, ())
    assert drain(db, dest, minutes=2)["sent"] == 0
    assert outbox(db)[0]["last_error"] == "superseded"


def test_notifications_only_include_positive_measured_dose(db, fake_decaid, receiver):
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    for key, grams in [("new", 18), ("zero", 0), ("measured", 17.5)]:
        fake_decaid.shots[key] = live_shot(key)
        fake_decaid.shots[key]["annotations"]["actualDoseWeight"] = grams
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    drain(db, dest)
    shots = [json.loads(request["body"])["shot"] for request in receiver.requests]
    assert {shot["id"]: shot["dose_g"] for shot in shots} == {"new": None, "zero": None, "measured": 17.5}


def test_rows_past_expiry_are_cancelled_not_sent(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["late"] = live_shot("late")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    db.execute("UPDATE notification_outbox SET created_at = '2000-01-01T00:00:00.000000Z' WHERE status='pending'")
    assert drain(db, dest)["sent"] == 0
    assert outbox(db)[0]["status"] == "cancelled" and outbox(db)[0]["last_error"] == "expired"
    assert receiver.requests == []


def test_pending_rows_survive_restart_with_a_new_connection(db, db_path, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["new"] = live_shot("new")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    db.close()
    reopened = store.connect(db_path)
    try:
        assert drain(reopened, dest)["sent"] == 1
        assert outbox(reopened)[0]["status"] == "sent"
    finally:
        reopened.close()


def test_v4_database_migrates_to_v5_and_keeps_history(db_path, fake_decaid):
    connection = store.connect(db_path)
    store.init_db(connection)
    fake_decaid.shots = {"keep": make_shot("keep", timestamp="2026-01-10T08:00:00+08:00")}
    perform_sync(connection, DecaidClient(fake_decaid.url), SOURCE)
    connection.execute("DROP TABLE notification_outbox")
    connection.execute("DROP TABLE notification_baseline")
    connection.execute("PRAGMA user_version = 4")
    connection.close()
    upgraded = store.connect(db_path)
    try:
        store.init_db(upgraded)
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == 7 == store.SCHEMA_VERSION
        assert upgraded.execute("SELECT source_shot_id FROM source_shots WHERE source_instance = ?",
                                (SOURCE,)).fetchall()[0][0] == "keep"
        assert [tuple(row) for row in upgraded.execute("SELECT source_instance FROM notification_baseline")] == [(SOURCE,)]
        fake_decaid.shots["later"] = live_shot("later")
        perform_sync(upgraded, DecaidClient(fake_decaid.url), SOURCE,
                     destinations=(webhook(fake_decaid.url + "/hook"),))
        assert [row["source_shot_id"] for row in outbox(upgraded)] == ["later"]
    finally:
        upgraded.close()


def test_health_reports_channel_state_without_destinations(api, fake_decaid):
    base, server = api
    server.config = load_config({
        "QUALITY_LAB_SOURCE_ID": SOURCE, "QUALITY_LAB_DB": str(server.config.db_path),
        "DECAID_BASE_URL": fake_decaid.url, "QUALITY_LAB_NOTIFY_BARK_KEY": "BarkKey123456",
        "QUALITY_LAB_NOTIFY_WEBHOOK_URL": "https://hooks.example.net/path-token",
    })
    status, _, body = _json(base + "/health")
    assert status == 200
    text = json.dumps(body)
    assert "BarkKey123456" not in text and "path-token" not in text and "hooks.example" not in text
    channels = {item["channel"]: item["enabled"] for item in body["notifications"]["channels"]}
    assert channels == {"webhook": True, "home_assistant": False, "bark": True}
    assert body["notifications"]["outbox"] == {"pending": 0, "sent": 0, "failed": 0, "cancelled": 0}
    assert body["notifications"]["baseline_established"] is False
    assert _json(base + "/api/v1/sync", "POST")[0] == 200
    assert _json(base + "/health")[2]["notifications"]["baseline_established"] is True


def _queue_one(db, fake_decaid, receiver, key="new", minutes=-5):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots[key] = live_shot(key, minutes=minutes)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    return dest


def test_restored_shot_cancels_its_pending_notification(db, fake_decaid, receiver):
    dest = _queue_one(db, fake_decaid, receiver)
    del fake_decaid.shots["new"]
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert store.get_shot_row(db, SOURCE, "new")["soft_deleted_at"] is not None
    fake_decaid.shots["new"] = live_shot("new", minutes=-5)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert drain(db, dest)["sent"] == 0
    assert outbox(db)[0]["status"] == "cancelled" and outbox(db)[0]["last_error"] == "restored"
    assert receiver.requests == []


def test_timestamp_or_telemetry_revision_cancels_but_annotation_edit_keeps_pending(db, fake_decaid, receiver):
    dest = _queue_one(db, fake_decaid, receiver)
    fake_decaid.shots["new"]["annotations"]["enjoyment"] = 7
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["new"]["measurements"][0]["machine"]["pressure"] = 2.0
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert drain(db, dest)["cancelled"] == 1
    assert outbox(db)[0]["last_error"] == "revised"
    dest = _queue_one(db, fake_decaid, receiver, key="other")
    fake_decaid.shots["other"]["annotations"]["enjoyment"] = 6
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert drain(db, dest)["sent"] == 1
    fake_decaid.shots["timed"] = live_shot("timed", minutes=-6)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    fake_decaid.shots["timed"]["timestamp"] = now_utc(-2)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert drain(db, dest)["cancelled"] == 1
    assert {row["last_error"] for row in outbox(db) if row["source_shot_id"] == "timed"} == {"revised"}


def test_partial_sync_does_not_establish_baseline_until_success(db, fake_decaid, receiver):
    fake_decaid.shots = {"a": make_shot("a", timestamp="2026-01-10T08:00:00+08:00")}
    fake_decaid.shots["bad"] = make_shot("bad", timestamp="2026-01-10T08:00:00+08:00")
    fake_decaid.shot_overrides["bad"] = (500, b'{"error":"boom"}')
    result = perform_sync(db, DecaidClient(fake_decaid.url, max_retries=0), SOURCE)
    assert result["status"] == "partial"
    assert db.execute("SELECT count(*) FROM notification_baseline").fetchone()[0] == 0
    fake_decaid.shot_overrides.pop("bad")
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE)
    assert db.execute("SELECT count(*) FROM notification_baseline").fetchone()[0] == 1


class _RaisingOpener:
    def __init__(self, failures):
        self.failures = list(failures)
        self.calls = []

    def open(self, request, timeout=None):
        self.calls.append(request.full_url)
        if self.failures:
            raise self.failures.pop(0)
        raise urllib.error.URLError("unreachable")


def test_http_exception_becomes_retryable_and_does_not_stall_queue(db, fake_decaid, receiver):
    dest = _queue_one(db, fake_decaid, receiver)
    fake_decaid.shots["second"] = live_shot("second", minutes=-4)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    opener = _RaisingOpener([http.client.RemoteDisconnected("closed"), ValueError("unexpected")])
    counts = notify.drain(db, source=SOURCE, destinations=dest, ui_base_url=None, zone="Asia/Shanghai", include_bean=False,
                          now=to_utc_iso(now_dt()), opener=opener)
    assert counts == {"sent": 0, "retry": 2, "failed": 0, "cancelled": 0}
    assert sorted(row["last_error"] for row in outbox(db)) == ["internal", "network"]
    assert len(opener.calls) == 2


@pytest.mark.parametrize("url", [
    "https://hooks.example.net:99999/x",
    "https://hooks.example.net:0/x",
    "https://hooks.example.net:port/x",
    "https://hooks.example.net:/x",
    "http://localhost:0/hook",
    "https://exa mple.org/hook",
    "https://example.org/hook#",
    "https://example.org/hook?",
    "https://example.org/hook\n",
    "https://user@example.org/hook",
])
def test_invalid_notification_urls_are_config_errors(url):
    with pytest.raises(ConfigError):
        load_config({"QUALITY_LAB_NOTIFY_WEBHOOK_URL": url})


def test_blank_values_are_rejected_but_empty_compose_defaults_are_unset():
    assert load_config({"QUALITY_LAB_NOTIFY_WEBHOOK_URL": "", "QUALITY_LAB_UI_BASE_URL": ""}).notify_destinations == ()
    with pytest.raises(ConfigError):
        load_config({"QUALITY_LAB_UI_BASE_URL": "   "})
    with pytest.raises(ConfigError):
        load_config({"QUALITY_LAB_NOTIFY_WEBHOOK_URL": "https://example.org/hook",
                     "QUALITY_LAB_NOTIFY_WEBHOOK_SECRET": " " + SECRET})
    with pytest.raises(ConfigError):
        load_config({"QUALITY_LAB_UI_BASE_URL": "https://decaid.example.net/quality/#"})


def test_maintenance_shots_do_not_consume_the_per_sync_allowance(db, fake_decaid, receiver):
    fake_decaid.shots = {"seed": make_shot("seed", timestamp="2026-01-10T08:00:00+08:00")}
    dest = (webhook(receiver.url + "/hook"),)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    for i in range(4):
        cleaning = live_shot(f"clean{i}", minutes=-(i + 1) / 60)
        cleaning["workflow"]["profile"]["title"] = "Cleaning/Forward flush"
        fake_decaid.shots[f"clean{i}"] = cleaning
    fake_decaid.shots["drink"] = live_shot("drink", minutes=-1)
    perform_sync(db, DecaidClient(fake_decaid.url), SOURCE, destinations=dest)
    assert [(row["source_shot_id"], row["kind"], row["item_count"]) for row in outbox(db)] == [
        ("drink", "shot.created", 1)]
