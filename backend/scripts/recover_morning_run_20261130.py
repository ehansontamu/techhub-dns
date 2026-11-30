"""Review and, only with --apply, close the November 30 stuck van run.

Run from the production backend directory using its existing virtualenv.
Default mode reads database state only. No Inflow, notification, or print calls
are made. Apply changes only the run and appends a force_completed audit entry;
orders, evidence, and vehicle checkout records remain intact.
"""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.api.auth_middleware import get_effective_admin_email_allowlist
from app.database import SessionLocal
from app.models.audit_log import SystemAuditLog
from app.models.delivery_run import DeliveryRun, DeliveryRunStatus
from app.models.order import Order, OrderStatus
from app.models.user import User
from app.models.vehicle_checkout import VehicleCheckout
from app.services.audit_service import AuditService
from app.utils.exceptions import ConflictError, DNSApiError, NotFoundError, ValidationError
from app.utils.timezone import to_utc_iso_z

RUN_ID = "ad6472cf-5edf-441c-a4f2-9b4b3fe1e47a"
EXPECTED_ORDER_COUNT = 12


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _require_admin(db: Session, actor_email: str) -> User:
    email = actor_email.strip().lower()
    if email not in get_effective_admin_email_allowlist(db):
        raise ValidationError("Actor email must be in the application's admin allowlist")
    actor = db.query(User).filter(func.lower(User.email) == email).one_or_none()
    if actor is None:
        raise ValidationError("Actor must already have a user record from signing into the app")
    return actor


def review_run(db: Session, *, lock: bool = False) -> tuple[DeliveryRun, dict]:
    run_query = db.query(DeliveryRun).filter(DeliveryRun.id == RUN_ID).populate_existing()
    if lock:
        run_query = run_query.with_for_update()
    run = run_query.first()
    if run is None:
        raise NotFoundError("DeliveryRun", RUN_ID)
    if run.status != DeliveryRunStatus.ACTIVE.value:
        raise ValidationError(f"Run is already {run.status}; no changes made")
    if run.vehicle != "van":
        raise ValidationError("The reviewed run must still be assigned to the van")

    orders_query = db.query(Order).filter(Order.delivery_run_id == RUN_ID).order_by(Order.id)
    if lock:
        orders_query = orders_query.populate_existing().with_for_update()
    orders = orders_query.all()
    if len(orders) != EXPECTED_ORDER_COUNT:
        raise ConflictError("Run membership changed: expected exactly 12 orders")
    undelivered = [o.inflow_order_id for o in orders if o.status != OrderStatus.DELIVERED.value]
    if undelivered:
        raise ValidationError("All 12 orders must already be locally Delivered", details={"orders": undelivered})

    last_failure = db.query(SystemAuditLog).filter(
        SystemAuditLog.entity_type == "delivery_run",
        SystemAuditLog.entity_id == RUN_ID,
        SystemAuditLog.action == "completion_failed",
    ).order_by(SystemAuditLog.timestamp.desc(), SystemAuditLog.id.desc()).first()
    if last_failure is None:
        raise ValidationError("No completion_failed audit exists for this run; review the incident first")
    failed_orders = (last_failure.audit_metadata or {}).get("failed_orders", [])
    checkouts = db.query(VehicleCheckout).filter(
        VehicleCheckout.vehicle == "van", VehicleCheckout.checked_in_at.is_(None),
    ).order_by(VehicleCheckout.id).all()
    url = db.get_bind().url
    snapshot = {
        "database_backend": url.get_backend_name(),
        "database_name": url.database,
        "run_id": RUN_ID,
        "run_name": run.name,
        "runner": run.runner,
        "vehicle": run.vehicle,
        "status": run.status,
        "started_at": to_utc_iso_z(run.start_time),
        "end_time": to_utc_iso_z(run.end_time),
        "updated_at": to_utc_iso_z(run.updated_at),
        "orders": [{
            "order_id": str(o.id), "inflow_order_id": o.inflow_order_id,
            "status": o.status, "updated_at": to_utc_iso_z(o.updated_at),
            "cached_inflow_inventory_status": (o.inflow_data or {}).get("inventoryStatus"),
            "inflow_snapshot_sha256": _digest(o.inflow_data),
            "delivery_evidence_sha256": _digest(o.delivery_evidence),
        } for o in orders],
        "last_failure_audit_id": str(last_failure.id),
        "last_failure_at": to_utc_iso_z(last_failure.timestamp),
        "last_reported_inflow_failures": failed_orders,
        "active_van_checkouts": [{
            "checkout_id": str(c.id), "checked_out_by": c.checked_out_by,
            "checked_out_at": to_utc_iso_z(c.checked_out_at),
        } for c in checkouts],
        "inflow_fulfillment_will_be_bypassed": True,
    }
    return run, {**snapshot, "review_token": _digest(snapshot)}


def close_reviewed_run(db: Session, actor_email: str, reason: str, review_token: str) -> SystemAuditLog:
    """Stage the run change and audit together; the caller commits or rolls back."""
    actor = _require_admin(db, actor_email)
    reason = reason.strip()
    if len(reason) < 10:
        raise ValidationError("Supply a meaningful reason of at least 10 characters")
    run, reviewed = review_run(db, lock=True)
    if not review_token or review_token != reviewed["review_token"]:
        raise ConflictError("Run state changed or review token is invalid; run the read-only review again")

    old_value = {"status": run.status, "end_time": to_utc_iso_z(run.end_time)}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    run.status = DeliveryRunStatus.COMPLETED.value
    run.end_time = now
    run.updated_at = now
    return AuditService(db).log_delivery_run_action(
        run_id=RUN_ID, action="force_completed", user_id=str(actor.id), user_role="admin",
        description=f"One-time administrative closure after Inflow completion failures: {reason}",
        old_value=old_value,
        new_value={"status": run.status, "end_time": to_utc_iso_z(now)},
        audit_metadata={
            "reason": reason, "actor_email": actor.email,
            "inflow_fulfillment_bypassed": True,
            "reviewed_state": reviewed,
            "orders_modified": False, "vehicle_checkout_modified": False,
        },
        user_agent="recover_morning_run_20261130.py",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actor-email", required=True, help="Your own existing admin login email")
    parser.add_argument("--apply", action="store_true", help="Commit the reviewed run closure and audit")
    parser.add_argument("--review-token", default="", help="Token printed by the read-only review")
    parser.add_argument("--reason", default="", help="Reason recorded in the administrative audit")
    args = parser.parse_args()
    db = SessionLocal()
    try:
        if args.apply:
            audit = close_reviewed_run(db, args.actor_email, args.reason, args.review_token)
            db.commit()
            print(json.dumps({"run_id": RUN_ID, "status": "Completed", "audit_id": str(audit.id)}, indent=2))
            print("Refresh Delivery. Inflow fulfillment and Proof of Delivery links still need reconciliation.")
        else:
            _require_admin(db, args.actor_email)
            _run, review = review_run(db)
            print(json.dumps(review, indent=2))
            print("READ-ONLY REVIEW: no changes committed. Inflow statuses above are cached, not live confirmation.")
        return 0
    except DNSApiError as exc:
        db.rollback()
        print(f"STOP: {exc.message}", file=sys.stderr)
        if exc.details:
            print(json.dumps(exc.details, indent=2), file=sys.stderr)
        return 1
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
