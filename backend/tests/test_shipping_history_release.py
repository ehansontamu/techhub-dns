"""History is read-only; release only unsent packing drafts, with stale-tab protection."""
from contextlib import contextmanager
from datetime import datetime
import json
from unittest.mock import patch

import pytest
from flask import Flask, g, request
from sqlalchemy import event

from test_shipments import db, service, destination_orders, combined_plan, plan, box, RECIPIENT
from app.models.order import Order
from app.models.shipment import Shipment
from app.models.shipment_order import ShipmentOrder
from app.models.print_job import PrintJob
from app.models.audit_log import SystemAuditLog
from app.schemas.shipment import PackingDraft
from app.utils.exceptions import ConflictError, ValidationError


def test_release_all_members_preserves_qa_and_audit_and_allows_omitting_former_primary(db):
    destination_orders(db)
    svc = service(db)
    shipment = svc.save_draft("order-1", combined_plan(db), "packer")
    old_id, old_revision, old_packing = shipment.id, shipment.revision, shipment.draft
    released = svc.release_draft("order-2", old_id, old_revision, "reselector")
    assert set(released) == {"order-1", "order-2"}
    assert db.query(Shipment).count() == db.query(ShipmentOrder).count() == 0
    assert all(row["shipment_id"] is None for row in svc.shipping_queue()["orders"])
    assert all(db.get(Order, identifier).status == "shipping" and db.get(Order, identifier).qa_completed_at for identifier in released)
    logs = db.query(SystemAuditLog).filter_by(action="shipping_packing_released").all()
    assert len(logs) == 2 and all(log.user_id == "reselector" for log in logs)
    snapshot = next(log.old_value for log in logs if log.entity_id == "order-1")
    assert snapshot["packing"] == old_packing and snapshot["shipment_id"] == old_id
    svc.carrier.create_shipment.assert_not_called()
    assert db.query(PrintJob).count() == 0
    draft = PackingDraft(expected_revision=0, recipient=old_packing["recipient"], contact_id="contact-1",
        boxes=[box(items=[{"product_id": "laptop", "quantity": 1}])])
    replacement = svc.save_draft("order-2", draft, "packer")
    assert replacement.id != old_id and replacement.revision > old_revision
    assert svc.get("order-1") is None


@pytest.mark.parametrize("status", ["creating", "processing_response", "finalizing", "created", "needs_review"])
def test_cannot_release_created_or_uncertain_shipments(db, status):
    svc = service(db)
    shipment = svc.save_draft("order-1", plan(), "packer")
    shipment.status = status
    db.commit()
    with pytest.raises(ConflictError, match="may already have been created"):
        svc.release_draft("order-1", shipment.id, shipment.revision, "staff")
    assert svc.shipping_queue()["orders"][0]["shipment_id"] == shipment.id


@pytest.mark.parametrize("field,value", [("packages", [{"tracking_number": "created"}]),
    ("master_tracking_number", "created"), ("carrier_response", {})])
def test_label_and_response_artifacts_prevent_release_despite_draft_status(db, field, value):
    svc = service(db)
    shipment = svc.save_draft("order-1", plan(), "packer")
    setattr(shipment, field, value)
    db.commit()
    with pytest.raises(ConflictError):
        svc.release_draft("order-1", shipment.id, shipment.revision, "staff")


def test_release_stale_revision_and_old_id_cannot_affect_replacement_or_submit_carrier(db):
    svc = service(db)
    shipment = svc.save_draft("order-1", plan(), "packer")
    old_id, old_revision = shipment.id, shipment.revision
    svc.quote_rates("order-1", old_revision, "staff")
    with pytest.raises(ConflictError, match="Packing changed"):
        svc.release_draft("order-1", old_id, old_revision, "staff")
    revision = svc.get("order-1").revision
    svc.release_draft("order-1", old_id, revision, "staff")
    replacement = svc.save_draft("order-1", plan(), "packer")
    assert replacement.revision > revision
    with pytest.raises(ConflictError):
        svc.release_draft("order-1", old_id, replacement.revision, "staff")
    with pytest.raises(ConflictError):
        svc.create("order-1", revision, "stale-tab")
    svc.carrier.create_shipment.assert_not_called()
    assert svc.get("order-1").id == replacement.id


def test_atomic_release_claim_cannot_erase_started_creation(db):
    svc = service(db)
    shipment = svc.save_draft("order-1", plan(), "packer")
    identifier, revision = shipment.id, shipment.revision
    raced = False
    def before_update(connection, cursor, statement, parameters, context, executemany):
        nonlocal raced
        if not raced and statement.startswith("UPDATE shipments") and "releasing" in parameters:
            raced = True
            connection.exec_driver_sql("UPDATE shipments SET status = 'creating' WHERE id = ?", (identifier,))
    event.listen(db.bind, "before_cursor_execute", before_update)
    try:
        with pytest.raises(ConflictError, match="creation started"):
            svc.release_draft("order-1", identifier, revision, "staff")
        assert raced
        db.expire_all()
        assert svc.get("order-1").status == "creating"
        assert svc.shipping_queue()["orders"][0]["shipment_id"] == identifier
    finally:
        event.remove(db.bind, "before_cursor_execute", before_update)
        db.rollback()


def test_history_keeps_handed_off_shipments_and_excludes_credentials_and_labels(db):
    svc = service(db)
    shipment = svc.save_draft("order-1", plan(), "packer")
    shipment = svc.quote_rates("order-1", shipment.revision, "staff")
    shipment = svc.create("order-1", shipment.revision, "packer")
    shipment.request_payload = {"private_account": "DO-NOT-EXPOSE"}
    db.get(Order, "order-1").shipping_workflow_status = "shipped"
    db.commit()
    assert svc.shipping_queue()["orders"] == []
    result = svc.history()
    assert result["total"] == 1
    row = result["shipments"][0]
    assert row["status"] == "created" and row["master_tracking_number"] == "master-test"
    assert row["estimated_cost"] == "12.34" and row["package_count"] == 1
    assert row["orders"][0]["order_number"] == "TH-SANDBOX"
    assert all(key not in json.dumps(result) for key in ("DO-NOT-EXPOSE", "encoded_label", "request_payload", "carrier_response"))


def test_history_groups_batches_and_searches_member_orders_and_tracking(db):
    destination_orders(db)
    svc = service(db)
    shipment = svc.save_draft("order-1", combined_plan(db), "packer")
    db.get(Order, "order-2").inflow_order_id = "TH-FOLLOWER"
    shipment.master_tracking_number = "TRACK-1234"
    db.commit()
    for term in ("th-follower", "track-1234", ""):
        result = svc.history(search=term)
        assert result["total"] == len(result["shipments"]) == 1
        assert len(result["shipments"][0]["orders"]) == 2
    assert svc.history(search="%")["total"] == 0
    assert svc.history(search="does-not-exist")["shipments"] == []


def test_history_paginates_newest_first_and_validates_input(db):
    for index in range(26):
        identifier = f"history-{index:02}"
        db.add(Order(id=identifier, inflow_order_id=identifier, status="delivered"))
        db.flush()
        db.add(Shipment(id=identifier, order_id=identifier, draft={}, created_at=datetime(2026, 1, 1)))
    db.commit()
    svc = service(db)
    first, second = svc.history(1), svc.history(2)
    assert first["total"] == second["total"] == 26 and first["page_size"] == 25
    assert len(first["shipments"]) == 25 and len(second["shipments"]) == 1
    assert first["shipments"][0]["id"] == "history-25" and second["shipments"][0]["id"] == "history-00"
    for page, search in [(0, ""), (-1, ""), (1, "x" * 101)]:
        with pytest.raises(ValidationError):
            svc.history(page, search)


def test_routes_require_auth_and_validate_release_id_and_page(db):
    from app.api.routes.shipments import bp
    from app.api.middleware import register_error_handlers
    @contextmanager
    def session():
        yield db
    app = Flask(__name__)
    app.register_blueprint(bp)
    register_error_handlers(app)
    @app.before_request
    def identity():
        if request.headers.get("X-Test-User"):
            g.user_id = "staff"
    client = app.test_client()
    url = "/api/shipping/orders/order-1/packing/release"
    assert client.get("/api/shipping/history").status_code == 401
    assert client.post(url, json={}).status_code == 401
    shipment = service(db).save_draft("order-1", plan(), "packer")
    headers = {"X-Test-User": "1"}
    with patch("app.api.routes.shipments.get_db", session):
        assert client.get("/api/shipping/history", headers=headers).get_json()["total"] == 1
        assert client.get("/api/shipping/history?page=not-a-number", headers=headers).status_code == 400
        assert client.post(url, headers=headers, json={"expected_revision": shipment.revision}).status_code == 400
        result = client.post(url, headers=headers, json={"shipment_id": shipment.id, "expected_revision": shipment.revision})
        assert result.status_code == 200 and result.get_json() == {"order_ids": ["order-1"]}
