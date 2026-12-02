"""Original per-order delivery references must survive recipient/contact selection."""
from copy import deepcopy

from test_shipments import db, service, destination_orders, combined_plan
from app.models.shipping_contact import ShippingContact
from app.services.shipment_service import order_delivery_details


def test_workspace_and_queue_keep_each_original_location_separate_from_selected_contact(db):
    first, second = destination_orders(db)
    for order, location in [(first, "Dallas 3300"), (second, "Dallas 3302")]:
        order.delivery_location = location
        order.recipient_name = "Original " + location
        order.inflow_data = {**order.inflow_data, "shippingAddress": {"companyName": "Original Department", "address1": "100 Original St", "address2": location,
            "city": "Dallas", "stateProvince": "TX", "postalCode": "75001", "country": "US"}}
    contact = db.get(ShippingContact, "contact-1")
    contact.recipient = {**contact.recipient, "name": "Chosen Galveston Receiver", "city": "Galveston"}
    db.commit()
    before = [deepcopy(order.inflow_data) for order in (first, second)]
    svc = service(db)
    initial = svc.workspace("order-1", ["order-1", "order-2"], "contact-1")
    assert initial["recipient"]["city"] == "Galveston"
    refs = {order["id"]: order["delivery_details"] for order in initial["orders"]}
    assert refs["order-1"]["location"] == refs["order-1"]["address"]["address2"] == "Dallas 3300"
    assert refs["order-2"]["location"] == refs["order-2"]["address"]["address2"] == "Dallas 3302"
    assert refs["order-1"]["address"]["state"] == "TX"
    svc.save_draft("order-1", combined_plan(db), "staff")
    saved = svc.workspace("order-2")
    assert {order["id"]: order["delivery_details"] for order in saved["orders"]} == refs
    assert {order["id"]: order["delivery_details"] for order in svc.shipping_queue()["orders"]} == refs
    assert [order.inflow_data for order in (first, second)] == before


def test_missing_original_details_are_not_filled_from_the_shipping_contact(db):
    from app.models.order import Order
    order = Order(id="empty", inflow_order_id="TH-EMPTY", status="shipping", inflow_data={})
    details = order_delivery_details(order)
    assert details["location"] == details["recipient_name"] == ""
    assert not any(details["address"].values())
    order.inflow_data = {"customer": {"name": "Original Customer"}, "shippingAddress": {"state": "TX", "address2": "Suite 3302"}}
    details = order_delivery_details(order)
    assert details["recipient_name"] == "Original Customer"
    assert details["address"]["state"] == "TX" and details["address"]["address2"] == "Suite 3302"
    assert details["location"] == ""


def test_legacy_missing_address_objects_are_safe_for_the_reference_serializer():
    from app.models.order import Order
    for data in [None, {}, {"shippingAddress": None}, {"shippingAddress": "not an address", "customer": []}]:
        order = Order(id="old", inflow_order_id="TH-OLD", status="shipping", inflow_data=data)
        assert not any(order_delivery_details(order)["address"].values())
