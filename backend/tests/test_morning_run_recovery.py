"""One-time recovery closes only a reviewed run and preserves pending reconciliation."""

import os
import sys
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")

from app.database import Base
from app.models.audit_log import SystemAuditLog
from app.models.delivery_run import DeliveryRun, DeliveryRunStatus
from app.models.order import Order, OrderStatus
from app.models.system_setting import SystemSetting
from app.models.user import User
from app.models.vehicle_checkout import VehicleCheckout
from app.utils.exceptions import ConflictError, ValidationError
from scripts.recover_morning_run_20261130 import RUN_ID, close_reviewed_run, review_run


@pytest.fixture
def recovery_db(monkeypatch):
    # No recovery mode may call an external service.
    def reject_network(*_args, **_kwargs):
        raise AssertionError("Recovery must not contact external services")
    monkeypatch.setattr("httpx.Client.request", reject_network)
    monkeypatch.setattr("httpx.AsyncClient.request", reject_network)
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, autoflush=False)()
    run = DeliveryRun(id=RUN_ID, name="Morning Run 1", runner="Runner One", vehicle="van")
    other_run = DeliveryRun(id="other-run", name="Other Run", runner="Other Runner", vehicle="golf_cart")
    orders = [Order(
        id=f"order-{i:02}", inflow_order_id=f"TH{i}", delivery_run_id=RUN_ID,
        status=OrderStatus.DELIVERED.value,
        inflow_data={"inventoryStatus": "started", "packLines": []},
        delivery_evidence=[{"bundle_path": "sharepoint://proof.pdf", "status": "complete"}],
    ) for i in range(12)]
    admin = User(id="admin", tamu_oid="admin-oid", email="admin@example.com")
    checkout = VehicleCheckout(id="checkout", vehicle="van", checked_out_by="Runner One")
    failure = SystemAuditLog(
        id="failure", entity_type="delivery_run", entity_id=RUN_ID,
        action="completion_failed", timestamp=datetime(2026, 11, 30, 16, 59),
        audit_metadata={"failed_orders": [{"inflow_order_id": "TH1", "error": ""}]},
    )
    db.add_all([run, other_run, *orders, admin, checkout, failure,
                SystemSetting(key="admin_emails", value='["admin@example.com"]')])
    db.commit()
    try:
        yield db, run, orders, checkout, other_run
    finally:
        db.close()
        engine.dispose()


def test_review_does_not_mutate_and_apply_preserves_orders_and_checkout(recovery_db):
    db, run, orders, checkout, other_run = recovery_db
    originals = [(o.status, o.inflow_data, o.delivery_evidence, o.updated_at) for o in orders]
    checkout_time = checkout.checked_out_at
    _run, reviewed = review_run(db)
    assert run.status == DeliveryRunStatus.ACTIVE.value
    assert len(db.new) == 0 and len(db.dirty) == 0
    assert reviewed["last_reported_inflow_failures"][0]["inflow_order_id"] == "TH1"
    audit = close_reviewed_run(db, "admin@example.com", "Free the van; reconcile Inflow separately", reviewed["review_token"])
    db.commit()
    db.expire_all()
    assert run.status == DeliveryRunStatus.COMPLETED.value
    assert run.end_time is not None
    assert [(o.status, o.inflow_data, o.delivery_evidence, o.updated_at) for o in orders] == originals
    assert checkout.checked_out_at == checkout_time
    assert checkout.checked_in_at is None
    assert other_run.status == DeliveryRunStatus.ACTIVE.value
    assert audit.action == "force_completed"
    assert audit.user_id == "admin" and audit.user_role == "admin"
    assert audit.audit_metadata["inflow_fulfillment_bypassed"] is True
    assert audit.audit_metadata["reviewed_state"] == reviewed
    with pytest.raises(ValidationError, match="already"):
        close_reviewed_run(db, "admin@example.com", "Repeated closure attempt", reviewed["review_token"])
    assert db.query(SystemAuditLog).filter_by(action="force_completed").count() == 1


@pytest.mark.parametrize("changed_state", ["not_delivered", "membership", "vehicle", "no_failure", "snapshot"])
def test_apply_rejects_changed_or_ineligible_review(recovery_db, changed_state):
    db, run, orders, _checkout, _other_run = recovery_db
    _run, reviewed = review_run(db)
    if changed_state == "not_delivered":
        orders[0].status = OrderStatus.IN_DELIVERY.value
    elif changed_state == "membership":
        orders[0].delivery_run_id = None
    elif changed_state == "vehicle":
        run.vehicle = "golf_cart"
    elif changed_state == "no_failure":
        db.query(SystemAuditLog).delete()
    else:
        orders[0].inflow_data = {"inventoryStatus": "fulfilled"}
    db.commit()
    with pytest.raises((ValidationError, ConflictError)):
        close_reviewed_run(db, "admin@example.com", "Recover the stalled delivery run", reviewed["review_token"])
    db.rollback()
    assert run.status == DeliveryRunStatus.ACTIVE.value
    assert db.query(SystemAuditLog).filter_by(action="force_completed").count() == 0


def test_nonadmin_and_invalid_review_token_cannot_close_run(recovery_db):
    db, run, _orders, _checkout, _other_run = recovery_db
    _run, reviewed = review_run(db)
    with pytest.raises(ValidationError, match="admin allowlist"):
        close_reviewed_run(db, "outsider@example.com", "Recover the stalled run", reviewed["review_token"])
    with pytest.raises(ConflictError, match="review token"):
        close_reviewed_run(db, "admin@example.com", "Recover the stalled run", "incorrect-token")
    assert run.status == DeliveryRunStatus.ACTIVE.value
    assert db.query(SystemAuditLog).filter_by(action="force_completed").count() == 0


def test_closure_and_audit_roll_back_together(recovery_db):
    db, run, _orders, _checkout, _other_run = recovery_db
    _run, reviewed = review_run(db)
    close_reviewed_run(db, "admin@example.com", "Recover the stalled run", reviewed["review_token"])
    db.flush()
    db.rollback()
    assert run.status == DeliveryRunStatus.ACTIVE.value
    assert run.end_time is None
    assert db.query(SystemAuditLog).filter_by(action="force_completed").count() == 0
