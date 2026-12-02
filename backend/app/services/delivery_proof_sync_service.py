"""Durable, retryable Inflow Proof of Delivery updates outside HTTP requests."""

import json
import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy.orm import Session

from app.models.order import Order, OrderStatus
from app.models.system_setting import SystemSetting
from app.services.audit_service import AuditService
from app.services.inflow_service import InflowService
from app.services.order_service import OrderService
from app.utils.timezone import to_utc_iso_z

logger = logging.getLogger(__name__)
QUEUE_PREFIX = "__delivery_pod_sync:"
CLAIM_LIFETIME = timedelta(minutes=2)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


class DeliveryProofSyncService:
    """Use the existing persisted operational-state table as a small outbox.

    The delivery transaction creates the job. A scheduler claims it with a short
    row lock, releases the transaction before HTTP, and retries stale claims.
    The URL update is idempotent; orders and evidence are never fulfilled here.
    """

    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def enqueue(db: Session, order: Order, record: dict, actor: str) -> None:
        if not order.inflow_sales_order_id:
            return
        key = QUEUE_PREFIX + str(order.id)
        job = db.query(SystemSetting).filter(SystemSetting.key == key).first()
        if job is not None and json.loads(job.value)["record_id"] == record["id"]:
            return
        payload = {
            "order_id": str(order.id), "record_id": record["id"], "actor": actor,
            "sales_order_id": order.inflow_sales_order_id,
            "proof_url": record.get("partial_folder_url") or record["bundle_path"],
            "preserve_existing": bool(record.get("partial_folder_url")),
            "status": "pending", "attempts": 0,
            "next_attempt_at": to_utc_iso_z(_utc_now()),
        }
        if job is None:
            job = SystemSetting(key=key, description="Pending Inflow Proof of Delivery update")
            db.add(job)
        job.value = json.dumps(payload)
        job.updated_by = actor
        job.updated_at = _utc_now()

    @staticmethod
    def is_pending(db: Session, order_id: str) -> bool:
        return db.query(SystemSetting.id).filter(SystemSetting.key == QUEUE_PREFIX + str(order_id)).first() is not None

    @staticmethod
    def _current_record(order: Order | None, payload: dict) -> dict | None:
        from app.services.delivery_evidence_service import current_evidence

        if order is None or order.hidden_from_ops or order.status != OrderStatus.DELIVERED.value or (
            order.inflow_sales_order_id != payload["sales_order_id"]
        ):
            return None
        record = current_evidence(order)
        if not record or record["id"] != payload["record_id"] or not record.get("completed_at"):
            return None
        proof_url = record.get("partial_folder_url") or record["bundle_path"]
        return record if proof_url == payload["proof_url"] else None

    def process_job(self, key: str, *, now: datetime | None = None) -> bool:
        now = now or _utc_now()
        job = self.db.query(SystemSetting).filter(SystemSetting.key == key).populate_existing().first()
        if job is None:
            self.db.rollback()
            return False
        payload = json.loads(job.value)
        # Match delivery's lock order: order first, then its persisted job.
        order = self.db.query(Order).filter(Order.id == payload["order_id"]).populate_existing().with_for_update().first()
        job = self.db.query(SystemSetting).filter(SystemSetting.key == key).populate_existing().with_for_update().first()
        if job is None:
            self.db.rollback()
            return False
        payload = json.loads(job.value)
        claimed_at = _timestamp(payload.get("claimed_at"))
        due_at = _timestamp(payload.get("next_attempt_at"))
        if (payload["status"] == "running" and claimed_at and claimed_at + CLAIM_LIFETIME > now) or (
            payload["status"] == "pending" and due_at and due_at > now
        ):
            self.db.rollback()
            return False
        if self._current_record(order, payload) is None:
            self.db.delete(job)
            AuditService(self.db).log_order_action(
                payload["order_id"], "inflow_pod_cancelled", user_id=payload["actor"],
                description="Pending Inflow proof update cancelled because delivery proof changed",
                audit_metadata={"record_id": payload["record_id"]},
            )
            self.db.commit()
            return False
        token = str(uuid4())
        payload.update(status="running", claim_token=token, claimed_at=to_utc_iso_z(now))
        payload["attempts"] += 1
        job.value = json.dumps(payload)
        job.updated_at = now
        self.db.commit()

        updated = None
        error = None
        try:
            updated = InflowService().update_proof_of_delivery_url_sync(
                payload["sales_order_id"], payload["proof_url"],
                preserve_existing=payload["preserve_existing"],
            )
            custom_fields = updated.get("customFields") if isinstance(updated, dict) else None
            confirmed_url = custom_fields.get("custom5") if isinstance(custom_fields, dict) else None
            if not isinstance(confirmed_url, str) or not confirmed_url.strip() or (
                not payload["preserve_existing"] and confirmed_url.strip() != payload["proof_url"].strip()
            ):
                raise ValueError("Inflow's returned order did not confirm the Proof of Delivery link")
        except Exception as exc:
            error = exc

        order = self.db.query(Order).filter(Order.id == payload["order_id"]).populate_existing().with_for_update().first()
        job = self.db.query(SystemSetting).filter(SystemSetting.key == key).populate_existing().with_for_update().first()
        if job is None:
            self.db.rollback()
            return True
        current_job = json.loads(job.value)
        if current_job.get("claim_token") != token:
            self.db.rollback()
            return True
        if error is not None:
            message = f"{type(error).__name__}: {str(error).strip()}".strip()[:300]
            retry_seconds = min(300, 15 * 2 ** min(payload["attempts"] - 1, 5))
            payload.update(status="pending", last_error=message,
                           next_attempt_at=to_utc_iso_z(now + timedelta(seconds=retry_seconds)))
            payload.pop("claim_token", None)
            payload.pop("claimed_at", None)
            job.value = json.dumps(payload)
            job.updated_at = now
            AuditService(self.db).log_order_action(
                payload["order_id"], "inflow_pod_retry", user_id=payload["actor"],
                description="Inflow Proof of Delivery update deferred for retry",
                audit_metadata={"record_id": payload["record_id"], "attempt": payload["attempts"],
                                "error_type": type(error).__name__, "error": message},
            )
            self.db.commit()
            logger.warning("Inflow proof update pending: order_id=%s attempt=%s error=%s",
                           payload["order_id"], payload["attempts"], message)
            return True

        still_current = self._current_record(order, payload) is not None
        if still_current:
            order.inflow_data = OrderService(self.db).merge_inflow_snapshot_preserving_split(order, updated)
        self.db.delete(job)
        AuditService(self.db).log_order_action(
            payload["order_id"], "inflow_pod_updated" if still_current else "inflow_pod_superseded",
            user_id=payload["actor"],
            description="Inflow Proof of Delivery update completed" if still_current else "Delivery proof changed during Inflow update",
            audit_metadata={"record_id": payload["record_id"], "attempt": payload["attempts"]},
        )
        self.db.commit()
        return True

    def process_pending(self, limit: int = 5) -> int:
        keys = [key for (key,) in self.db.query(SystemSetting.key).filter(
            SystemSetting.key.startswith(QUEUE_PREFIX, autoescape=True),
        ).order_by(SystemSetting.updated_at).limit(100).all()]
        self.db.rollback()
        attempted = 0
        for key in keys:
            if attempted >= limit:
                break
            try:
                attempted += int(self.process_job(key))
            except Exception:
                self.db.rollback()
                logger.exception("Inflow proof retry job failed: key=%s", key)
        return attempted
