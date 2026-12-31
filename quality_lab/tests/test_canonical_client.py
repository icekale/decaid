from __future__ import annotations

import json

import pytest

from quality_lab.canonical import (
    SourceDataError,
    canonical_shot_hash,
    feature_input_hash,
    strict_json_loads,
)
from quality_lab.client import DecaidClient, DecaidClientError, DecaidNotFoundError, validate_base_url

from conftest import make_shot


def test_canonical_hash_ignores_key_order_and_whitespace():
    shot = make_shot()
    reordered = json.loads(json.dumps(shot, indent=4, sort_keys=False))
    reordered = dict(reversed(list(reordered.items())))
    assert canonical_shot_hash(shot) == canonical_shot_hash(reordered)


def test_canonical_hash_changes_with_content():
    shot = make_shot()
    changed = make_shot(annotations={"actualYield": 40.0})
    assert canonical_shot_hash(shot)[1] != canonical_shot_hash(changed)[1]


def test_feature_input_hash_ignores_annotations_but_tracks_measurements_and_profile():
    base = make_shot()
    annotated = make_shot(annotations={"actualYield": 40.0, "espressoNotes": "sweet"})
    assert feature_input_hash(base) == feature_input_hash(annotated)

    measurements = make_shot()["measurements"]
    measurements[0]["machine"]["flow"] = 3.0
    assert feature_input_hash(base) != feature_input_hash(make_shot(measurements=measurements))

    profile = make_shot()["workflow"]["profile"]
    profile["steps"][0]["pressure"] = 6.0
    assert feature_input_hash(base) != feature_input_hash(make_shot(profile=profile))

    changed = make_shot()
    changed["workflow"]["machine"] = {"flowCalibration": 1.01, "firmwareVersion": "1"}
    assert feature_input_hash(base) != feature_input_hash(changed)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"a": NaN}',
        b'{"a": Infinity}',
        b'{"a": 1e999}',
        b'{"a": 1, "a": 2}',
        b"\xff\xfe",
        b"{not json",
        br'["\ud800"]',
    ],
)
def test_strict_json_rejects_untrusted_payloads(raw):
    with pytest.raises(SourceDataError):
        strict_json_loads(raw)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com",
        "http://user:pw@example.com",
        "http://example.com/?x=1",
        "http://example.com/#frag",
        "not a url",
        "http://localhost:99999",
        "http://[not-an-ip]",
    ],
)
def test_validate_base_url_rejects_unsafe_urls(url):
    with pytest.raises(DecaidClientError):
        validate_base_url(url)


def test_client_only_sends_get_with_optional_bearer(fake_decaid):
    fake_decaid.shots["a/b c"] = make_shot("a/b c")
    client = DecaidClient(fake_decaid.url, token="secret-token", backoff_seconds=0)
    assert client.get_shot_ids() == ["a/b c"]
    assert client.get_shot("a/b c")["id"] == "a/b c"
    assert {request["method"] for request in fake_decaid.requests} == {"GET"}
    assert fake_decaid.requests[1]["path"] == "/api/v1/shots/a%2Fb%20c"
    assert fake_decaid.auth_headers == ["Bearer secret-token", "Bearer secret-token"]
    assert "secret-token" not in repr(client)

    anonymous = DecaidClient(fake_decaid.url, backoff_seconds=0)
    anonymous.get_shot_ids()
    assert fake_decaid.auth_headers[-1] is None


def test_client_has_no_write_methods():
    public = {name for name in dir(DecaidClient) if not name.startswith("_")}
    assert public == {"get_shot_ids", "get_shot", "get_recent_shots", "get_catalog", "get_dial_catalog"}


def test_client_retries_transient_errors(fake_decaid):
    fake_decaid.list_override = [(503, b'{"error":"busy"}'), None]
    client = DecaidClient(fake_decaid.url, max_retries=2, backoff_seconds=0)
    assert client.get_shot_ids() == []
    assert len(fake_decaid.requests) == 2


def test_client_does_not_retry_client_errors(fake_decaid):
    fake_decaid.list_override = (401, b'{"error":"unauthorized"}')
    client = DecaidClient(fake_decaid.url, max_retries=3, backoff_seconds=0)
    with pytest.raises(DecaidClientError) as excinfo:
        client.get_shot_ids()
    assert excinfo.value.status == 401
    assert "HTTP 401" in str(excinfo.value)
    assert len(fake_decaid.requests) == 1


def test_client_reports_not_found(fake_decaid):
    client = DecaidClient(fake_decaid.url, backoff_seconds=0)
    with pytest.raises(DecaidNotFoundError):
        client.get_shot("missing")


def test_error_messages_exclude_reflected_credentials(fake_decaid):
    fake_decaid.list_override = (401, b'{"error":"Bearer test-only"}')
    with pytest.raises(DecaidClientError) as caught:
        DecaidClient(fake_decaid.url, token="test-only").get_shot_ids()
    assert "test-only" not in str(caught.value)


def test_client_rejects_mismatched_and_non_object_shots(fake_decaid):
    fake_decaid.shots["x"] = make_shot("other")
    fake_decaid.shots["y"] = [1, 2]
    client = DecaidClient(fake_decaid.url, backoff_seconds=0)
    with pytest.raises(SourceDataError):
        client.get_shot("x")
    with pytest.raises(DecaidClientError):
        client.get_shot("y")


def test_client_rejects_invalid_id_list(fake_decaid):
    fake_decaid.list_override = (200, b'["ok", 5]')
    client = DecaidClient(fake_decaid.url, backoff_seconds=0)
    with pytest.raises(DecaidClientError):
        client.get_shot_ids()


def test_client_network_error_is_readable():
    client = DecaidClient("http://127.0.0.1:9", timeout=0.5, max_retries=0)
    with pytest.raises(DecaidClientError) as excinfo:
        client.get_shot_ids()
    assert "Decaid GET /api/v1/shots/ids failed" in str(excinfo.value)
