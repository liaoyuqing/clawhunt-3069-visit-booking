"""HTTP 端到端：TestClient 打真实路由，落到真实数据库连接上。"""

from __future__ import annotations

import datetime as dt
import os
import re

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import VisitBooking, VisitSlot, SlotStatus
from support import FICTIONAL_MOBILE, ORG_ID, SITE_ID, FICTIONAL_COMPANY, FICTIONAL_NAME

API = "/api/v1"


@pytest.fixture()
def client(engine, session_factory, cipher) -> TestClient:
    app = create_app(
        settings=Settings(
            database_url="sqlite://",
            pii_key=os.environ["SITE_PII_KEY"],
        ),
        engine=engine,
        session_factory=session_factory,
        cipher=cipher,
    )
    with TestClient(app) as test_client:
        yield test_client


def _slot_payload(**overrides) -> dict:
    payload = {
        "org_id": str(ORG_ID),
        "site_id": str(SITE_ID),
        "date": (dt.date.today() + dt.timedelta(days=4)).isoformat(),
        "start_time": "10:00:00",
        "end_time": "11:00:00",
        "capacity": 3,
    }
    payload.update(overrides)
    return payload


def _booking_payload(slot_id, **overrides) -> dict:
    payload = {
        "org_id": str(ORG_ID),
        "site_id": str(SITE_ID),
        "slot_id": str(slot_id),
        "visitor_name": FICTIONAL_NAME,
        "mobile": FICTIONAL_MOBILE,
        "company_name": FICTIONAL_COMPANY,
        "visitor_count": 2,
        "interest_space_slug": "quiet-zone",
        "purpose": "office",
        "note": "想看看独立工位",
        "source": "site",
    }
    payload.update(overrides)
    return payload


def test_health(client: TestClient) -> None:
    response = client.get(f"{API}/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "module": "visit-booking"}


def test_create_slot_and_list(client: TestClient) -> None:
    created = client.post(f"{API}/visit-slots", json=_slot_payload())
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["capacity"] == 3
    assert body["booked_count"] == 0
    assert body["remaining"] == 3
    assert body["status"] == "open"

    listed = client.get(
        f"{API}/visit-slots",
        params={"site_id": str(SITE_ID), "date": body["date"], "only_available": True},
    )
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [body["id"]]


def test_create_booking_masks_mobile_and_stores_ciphertext(
    client: TestClient, engine, cipher
) -> None:
    slot = client.post(f"{API}/visit-slots", json=_slot_payload()).json()
    response = client.post(f"{API}/visit-bookings", json=_booking_payload(slot["id"]))
    assert response.status_code == 201, response.text
    created = response.json()

    assert created["masked_mobile"] == "138****0001"
    assert re.fullmatch(r"[0-9]{6}", created["verify_code"])
    assert created["manage_token"]
    assert created["status"] == "pending"
    assert re.fullmatch(r"VB[0-9]{8}[0-9]{4}", created["booking_no"])

    with engine.connect() as connection:
        raw = connection.execute(
            sa.text(
                "SELECT mobile, mobile_hash, verify_code FROM visit_booking "
                "WHERE booking_no = :no"
            ),
            {"no": created["booking_no"]},
        ).one()

    ciphertext, mobile_hash, stored_code = raw
    assert ciphertext != FICTIONAL_MOBILE
    assert ciphertext.startswith("v1.")
    assert FICTIONAL_MOBILE not in ciphertext
    assert cipher.decrypt(ciphertext) == FICTIONAL_MOBILE
    assert cipher.blind_index(FICTIONAL_MOBILE) == mobile_hash
    assert re.fullmatch(r"[0-9a-f]{64}", mobile_hash)
    assert stored_code == created["verify_code"]

    fetched = client.get(f"{API}/visit-bookings/{created['booking_no']}")
    assert fetched.status_code == 200
    assert fetched.json()["masked_mobile"] == "138****0001"


def test_full_slot_returns_409(client: TestClient) -> None:
    slot = client.post(f"{API}/visit-slots", json=_slot_payload(capacity=1)).json()
    first = client.post(f"{API}/visit-bookings", json=_booking_payload(slot["id"]))
    assert first.status_code == 201

    second = client.post(
        f"{API}/visit-bookings",
        json=_booking_payload(slot["id"], mobile="13800000002"),
    )
    assert second.status_code == 409
    assert second.json()["code"] == "slot_full"


def test_illegal_transition_returns_409(client: TestClient) -> None:
    slot = client.post(f"{API}/visit-slots", json=_slot_payload(capacity=5)).json()
    booking = client.post(f"{API}/visit-bookings", json=_booking_payload(slot["id"])).json()
    number = booking["booking_no"]

    cancelled = client.post(
        f"{API}/visit-bookings/{number}/transition",
        json={"target_status": "cancelled", "reason": "临时有事"},
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["cancelled_reason"] == "临时有事"

    illegal = client.post(
        f"{API}/visit-bookings/{number}/transition",
        json={"target_status": "confirmed"},
    )
    assert illegal.status_code == 409
    body = illegal.json()
    assert body["code"] == "illegal_transition"
    assert body["current"] == "cancelled"
    assert body["target"] == "confirmed"


def test_check_in_requires_correct_code(client: TestClient) -> None:
    slot = client.post(f"{API}/visit-slots", json=_slot_payload(capacity=5)).json()
    booking = client.post(f"{API}/visit-bookings", json=_booking_payload(slot["id"])).json()
    number = booking["booking_no"]

    client.post(f"{API}/visit-bookings/{number}/transition", json={"target_status": "confirmed"})

    missing = client.post(
        f"{API}/visit-bookings/{number}/transition", json={"target_status": "checked_in"}
    )
    assert missing.status_code == 422

    wrong = client.post(
        f"{API}/visit-bookings/{number}/transition",
        json={"target_status": "checked_in", "verify_code": "000000"},
    )
    assert wrong.status_code == 400
    assert wrong.json()["code"] == "verify_code_mismatch"

    ok = client.post(
        f"{API}/visit-bookings/{number}/transition",
        json={"target_status": "checked_in", "verify_code": booking["verify_code"]},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "checked_in"
    assert ok.json()["allowed_next"] == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"visitor_count": 6},
        {"visitor_count": 0},
        {"note": "长" * 201},
        {"mobile": "12345678901"},
        {"purpose": "shopping"},
        {"source": "fax"},
        {"consent_version": "x" * 40},
    ],
)
def test_invalid_payload_returns_422(client: TestClient, overrides: dict) -> None:
    slot = client.post(f"{API}/visit-slots", json=_slot_payload(capacity=5)).json()
    response = client.post(
        f"{API}/visit-bookings", json=_booking_payload(slot["id"], **overrides)
    )
    assert response.status_code == 422, response.text


def test_slot_payload_validation(client: TestClient) -> None:
    bad_window = client.post(
        f"{API}/visit-slots",
        json=_slot_payload(start_time="12:00:00", end_time="11:00:00"),
    )
    assert bad_window.status_code == 422

    bad_capacity = client.post(f"{API}/visit-slots", json=_slot_payload(capacity=0))
    assert bad_capacity.status_code == 422


def test_capacity_endpoint_rejects_shrink_below_booked(client: TestClient) -> None:
    slot = client.post(f"{API}/visit-slots", json=_slot_payload(capacity=3)).json()
    client.post(f"{API}/visit-bookings", json=_booking_payload(slot["id"]))
    client.post(
        f"{API}/visit-bookings",
        json=_booking_payload(slot["id"], mobile="13800000002"),
    )

    shrink = client.post(
        f"{API}/visit-slots/{slot['id']}/capacity", json={"capacity": 0}
    )
    assert shrink.status_code == 422

    too_small = client.post(
        f"{API}/visit-slots/{slot['id']}/capacity", json={"capacity": 1}
    )
    assert too_small.status_code == 409
    assert too_small.json()["code"] == "capacity_below_booked"

    grown = client.post(
        f"{API}/visit-slots/{slot['id']}/capacity", json={"capacity": 8}
    )
    assert grown.status_code == 200
    assert grown.json()["capacity"] == 8
    assert grown.json()["remaining"] == 6


def test_unknown_booking_returns_404(client: TestClient) -> None:
    response = client.get(f"{API}/visit-bookings/VB202612039999")
    assert response.status_code == 404
    assert response.json()["code"] == "booking_not_found"


def test_allowed_next_endpoint(client: TestClient) -> None:
    slot = client.post(f"{API}/visit-slots", json=_slot_payload(capacity=5)).json()
    booking = client.post(f"{API}/visit-bookings", json=_booking_payload(slot["id"])).json()
    response = client.get(f"{API}/visit-bookings/{booking['booking_no']}/allowed-next")
    assert response.status_code == 200
    assert response.json()["allowed_next"] == ["cancelled", "confirmed"]

def test_duplicate_slot_window_is_rejected(client: TestClient) -> None:
    first = client.post(f"{API}/visit-slots", json=_slot_payload())
    assert first.status_code == 201

    again = client.post(f"{API}/visit-slots", json=_slot_payload())
    assert again.status_code == 409
    assert again.json()["code"] == "duplicate_slot"

    other_scope = client.post(
        f"{API}/visit-slots", json=_slot_payload(space_scope="quiet-zone")
    )
    assert other_scope.status_code == 201

    same_scope = client.post(
        f"{API}/visit-slots", json=_slot_payload(space_scope="quiet-zone")
    )
    assert same_scope.status_code == 409
