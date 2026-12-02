"""Persisted proof-link jobs survive errors/restarts without repeating delivery."""

import json
from datetime import datetime, timedelta
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.audit_log import SystemAuditLog
from app.models.order import Order, OrderStatus
from app.models.system_setting import SystemSetting
from app.services.delivery_proof_sync_service import DeliveryProofSyncService, QUEUE_PREFIX

NOW = datetime(2026, 11, 30, 17, 0)


@pytest.fixture
def proof_job(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    db = factory()
    order = Order(id="proof-order", inflow_order_id="TH5941", inflow_sales_order_id="sales-5941",
                  status=OrderStatus.DELIVERED.value, signature_captured_at=NOW,
                  signed_picklist_path="https://sharepoint.test/signed.pdf", bundle_path="https://sharepoint.test/bundle.pdf",
                  inflow_data={"inventoryStatus": "started"})
    record = {"id": "proof-5941", "signed_at": "2026-11-30T17:00:00Z", "signed_by": "runner",
              "signed_picklist_path": order.signed_picklist_path, "bundle_path": order.bundle_path,
              "photos": [], "skip_reason": "No camera", "completed_at": "2026-11-30T17:00:01Z", "completed_by": "runner"}
    order.delivery_evidence = [record]
    db.add(order)
    monkeypatch.setattr("app.services.delivery_proof_sync_service._utc_now", lambda: NOW)
    DeliveryProofSyncService.enqueue(db, order, record, "runner")
    db.commit()
    try:
        yield db, order, record, factory
    finally:
        db.close()
        engine.dispose()


def test_sync_releases_transaction_and_preserves_delivery_and_evidence(proof_job, monkeypatch):
    db, order, record, _factory = proof_job
    def update(sales_id, proof_url, **kwargs):
        assert not db.in_transaction()
        assert sales_id == "sales-5941" and proof_url == record["bundle_path"]
        assert kwargs["preserve_existing"] is False
        return {"inventoryStatus": "fulfilled", "customFields": {"custom5": proof_url}}
    client = Mock()
    client.update_proof_of_delivery_url_sync.side_effect = update
    monkeypatch.setattr("app.services.delivery_proof_sync_service.InflowService", lambda: client)
    assert DeliveryProofSyncService(db).process_pending() == 1
    db.refresh(order)
    assert order.status == OrderStatus.DELIVERED.value
    assert order.delivery_evidence == [record]
    assert order.inflow_data["customFields"]["custom5"] == record["bundle_path"]
    assert not DeliveryProofSyncService.is_pending(db, order.id)
    audit = db.query(SystemAuditLog).filter_by(action="inflow_pod_updated").one()
    assert audit.user_id == "runner"
    assert DeliveryProofSyncService(db).process_pending() == 0
    client.update_proof_of_delivery_url_sync.assert_called_once()


def test_failed_job_survives_a_new_session_and_retries_when_due(proof_job, monkeypatch):
    db, order, record, factory = proof_job
    client = Mock()
    client.update_proof_of_delivery_url_sync.side_effect = [httpx.ReadTimeout(""), {"customFields": {"custom5": record["bundle_path"]}}]
    monkeypatch.setattr("app.services.delivery_proof_sync_service.InflowService", lambda: client)
    assert DeliveryProofSyncService(db).process_job(QUEUE_PREFIX + order.id, now=NOW)
    payload = json.loads(db.query(SystemSetting).one().value)
    assert payload["status"] == "pending" and payload["attempts"] == 1
    assert "ReadTimeout" in payload["last_error"]
    assert order.status == OrderStatus.DELIVERED.value and order.delivery_evidence == [record]
    key = QUEUE_PREFIX + order.id
    db.close()
    retry_db = factory()
    try:
        service = DeliveryProofSyncService(retry_db)
        assert not service.process_job(key, now=NOW + timedelta(seconds=10))
        assert service.process_job(key, now=NOW + timedelta(seconds=16))
        assert retry_db.query(SystemSetting).count() == 0
        assert retry_db.query(SystemAuditLog).filter_by(action="inflow_pod_retry").count() == 1
    finally:
        retry_db.close()
    assert client.update_proof_of_delivery_url_sync.call_count == 2


def test_stale_worker_claim_can_be_recovered(proof_job, monkeypatch):
    db, order, record, _factory = proof_job
    job = db.query(SystemSetting).one()
    payload = json.loads(job.value)
    payload.update(status="running", claimed_at="2026-11-30T17:00:00Z", claim_token="dead-worker", attempts=1)
    job.value = json.dumps(payload)
    db.commit()
    client = Mock()
    client.update_proof_of_delivery_url_sync.return_value = {"customFields": {"custom5": record["bundle_path"]}}
    monkeypatch.setattr("app.services.delivery_proof_sync_service.InflowService", lambda: client)
    service = DeliveryProofSyncService(db)
    assert not service.process_job(QUEUE_PREFIX + order.id, now=NOW + timedelta(minutes=1))
    assert service.process_job(QUEUE_PREFIX + order.id, now=NOW + timedelta(minutes=3))
    client.update_proof_of_delivery_url_sync.assert_called_once()


def test_reopened_order_cancels_old_job_without_remote_write(proof_job, monkeypatch):
    db, order, _record, _factory = proof_job
    order.status = OrderStatus.PICKED.value
    order.signature_captured_at = None
    db.commit()
    client = Mock()
    monkeypatch.setattr("app.services.delivery_proof_sync_service.InflowService", lambda: client)
    assert not DeliveryProofSyncService(db).process_job(QUEUE_PREFIX + order.id, now=NOW)
    assert db.query(SystemSetting).count() == 0
    assert db.query(SystemAuditLog).filter_by(action="inflow_pod_cancelled").count() == 1
    client.update_proof_of_delivery_url_sync.assert_not_called()
    assert order.status == OrderStatus.PICKED.value


def test_job_creation_rolls_back_with_delivery(proof_job):
    db, order, record, _factory = proof_job
    db.query(SystemSetting).delete()
    order.status = OrderStatus.IN_DELIVERY.value
    db.commit()
    order.status = OrderStatus.DELIVERED.value
    DeliveryProofSyncService.enqueue(db, order, record, "runner")
    db.flush()
    db.rollback()
    assert order.status == OrderStatus.IN_DELIVERY.value
    assert db.query(SystemSetting).count() == 0


def test_scheduler_registers_persisted_job_recovery(monkeypatch):
    from app import scheduler
    scheduled = Mock()
    monkeypatch.setattr(scheduler, "BackgroundScheduler", lambda: scheduled)
    monkeypatch.setattr(scheduler.settings, "inflow_polling_sync_enabled", False)
    monkeypatch.setattr(scheduler.settings, "inflow_webhook_enabled", False)
    monkeypatch.setattr(scheduler.settings, "inventory_reorder_scheduled_refresh_enabled", False)
    monkeypatch.setattr(scheduler, "is_compatibility_publish_configured", lambda: False)
    scheduler.start_scheduler()
    job = next(call for call in scheduled.add_job.call_args_list if call.kwargs["id"] == "delivery_proof_sync")
    assert job.args[0] is scheduler.sync_pending_delivery_proofs
    assert job.kwargs["max_instances"] == 1 and job.kwargs["coalesce"] is True
    scheduled.start.assert_called_once()


def test_unconfirmed_link_remains_pending(proof_job, monkeypatch):
    db, order, _record, _factory = proof_job
    client = Mock()
    client.update_proof_of_delivery_url_sync.return_value = {"customFields": {"custom5": ""}}
    monkeypatch.setattr("app.services.delivery_proof_sync_service.InflowService", lambda: client)
    assert DeliveryProofSyncService(db).process_job(QUEUE_PREFIX + order.id, now=NOW)
    payload = json.loads(db.query(SystemSetting).one().value)
    assert payload["status"] == "pending"
    assert "did not confirm" in payload["last_error"]
    assert db.query(SystemAuditLog).filter_by(action="inflow_pod_updated").count() == 0


def test_old_worker_cannot_consume_a_replacement_proof_job(proof_job, monkeypatch):
    db, order, record, _factory = proof_job
    def update(*_args, **_kwargs):
        replacement = {**record, "id": "replacement", "signed_at": "2026-11-30T17:01:00Z"}
        order.signature_captured_at = NOW + timedelta(minutes=1)
        order.delivery_evidence = [record, replacement]
        DeliveryProofSyncService.enqueue(db, order, replacement, "other-runner")
        db.commit()
        return {"customFields": {"custom5": record["bundle_path"]}}
    client = Mock()
    client.update_proof_of_delivery_url_sync.side_effect = update
    monkeypatch.setattr("app.services.delivery_proof_sync_service.InflowService", lambda: client)
    assert DeliveryProofSyncService(db).process_job(QUEUE_PREFIX + order.id, now=NOW)
    payload = json.loads(db.query(SystemSetting).one().value)
    assert payload["record_id"] == "replacement" and payload["status"] == "pending"
    assert payload["actor"] == "other-runner"
    assert db.query(SystemAuditLog).filter_by(action="inflow_pod_updated").count() == 0


def test_matching_proof_url_does_not_repeat_the_inflow_write(monkeypatch):
    from app.services.inflow_service import InflowService
    service = InflowService()
    current = {"customFields": {"custom5": "https://sharepoint.test/proof.pdf"}}
    monkeypatch.setattr(service, "get_order_by_id_sync", Mock(return_value=current))
    client_factory = Mock(side_effect=AssertionError("Do not repeat an already saved URL write"))
    monkeypatch.setattr("app.services.inflow_service.httpx.Client", client_factory)
    assert service.update_proof_of_delivery_url_sync("sales-order", current["customFields"]["custom5"]) is current
    client_factory.assert_not_called()


def test_changed_inflow_order_link_cancels_queued_write(proof_job, monkeypatch):
    db, order, _record, _factory = proof_job
    order.inflow_sales_order_id = "different-sales-order"
    db.commit()
    client = Mock()
    monkeypatch.setattr("app.services.delivery_proof_sync_service.InflowService", lambda: client)
    assert not DeliveryProofSyncService(db).process_job(QUEUE_PREFIX + order.id, now=NOW)
    assert db.query(SystemSetting).count() == 0
    client.update_proof_of_delivery_url_sync.assert_not_called()
