"""Business logic. All money maths lives here, server-side, in Decimal.

Never accept a price/total from the client: order creation re-reads
MenuItem.price from the DB, and billing re-sums OrderItem.line_total.
Rounding: ROUND_HALF_UP to 2 places, the way a cashier expects.
"""
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import (AuditLog, Bill, MenuItem, Order, OrderItem, Payment,
                     Reservation, Table, TableSession)

CENT = Decimal("0.01")


def q(amount):
    return Decimal(amount).quantize(CENT, rounding=ROUND_HALF_UP)


def vat_rate():
    return Decimal(settings.VAT_RATE)


def service_rate():
    return Decimal(settings.SERVICE_CHARGE_RATE)


def calculate_bill(session, discount=Decimal("0")):
    """Pure calculation -- unit-tested in tests.py. No DB writes."""
    discount = q(discount)
    subtotal = Decimal("0")
    for order in session.orders.exclude(status=Order.Status.CANCELLED):
        for item in order.items.all():
            subtotal += item.line_total
    subtotal = q(subtotal)
    if discount < 0 or discount > subtotal:
        raise ValueError("Discount must be between 0 and the subtotal.")
    taxable = subtotal - discount
    vat = q(taxable * vat_rate())
    service = q(taxable * service_rate())
    return {
        "subtotal": subtotal,
        "discount": discount,
        "vat": vat,
        "service_charge": service,
        "grand_total": q(taxable + vat + service),
    }


def next_number(prefix, model, field):
    """ORD-0001 / BILL-0001 style, safe enough for a single restaurant
    (SQLite serialises writes; for Postgres use a sequence instead)."""
    today = timezone.localdate().strftime("%y%m%d")
    last = model.objects.filter(**{f"{field}__startswith": f"{prefix}-{today}"}).order_by("-id").first()
    n = int(getattr(last, field).rsplit("-", 1)[-1]) + 1 if last else 1
    return f"{prefix}-{today}-{n:04d}"


@transaction.atomic
def create_order(session, items, note="", source=Order.Source.QR, created_by=None, idempotency_key=None):
    """items: [{menu_item_id, quantity, note}]. Atomic + idempotent.

    Raises ValueError on empty carts, unavailable items, bad quantities.
    The client-supplied price (if any) is ignored on purpose.
    """
    if idempotency_key:
        # Scope the key to this table session: one guest's retry key must
        # never resolve to another table's order.
        existing = Order.objects.filter(
            idempotency_key=idempotency_key, session=session).first()
        if existing:
            return existing, False
        if Order.objects.filter(idempotency_key=idempotency_key).exists():
            # Same key seen on a different session — ignore it rather than
            # collide on the unique column.
            idempotency_key = None
    if not items:
        raise ValueError("Cart is empty.")
    cleaned = []
    for raw in items:
        qty = int(raw.get("quantity", 0))
        if not 1 <= qty <= 50:
            raise ValueError("Quantity must be between 1 and 50.")
        item = MenuItem.objects.get(pk=raw["menu_item_id"], is_available=True)
        cleaned.append((item, qty, (raw.get("note") or "")[:200]))
    order = Order.objects.create(
        order_no=next_number("ORD", Order, "order_no"), session=session,
        source=source, note=note or "", created_by=created_by,
        idempotency_key=idempotency_key or None,
    )
    OrderItem.objects.bulk_create([
        OrderItem(order=order, menu_item=item, quantity=qty, unit_price=item.price, note=note)
        for item, qty, note in cleaned
    ])
    session.table.status = "OCCUPIED"
    session.table.save(update_fields=["status"])
    return order, True


@transaction.atomic
def get_or_create_bill(session, user, discount=Decimal("0")):
    bill = getattr(session, "bill", None)
    if bill:
        if bill.status != Bill.Status.VOID:
            return bill
        raise ValueError(
            "This table's bill was voided. Release the table; the next "
            "guests get a fresh session.")
    totals = calculate_bill(session, discount)
    bill = Bill.objects.create(
        bill_no=next_number("BILL", Bill, "bill_no"), session=session,
        created_by=user, **totals)
    if discount:
        AuditLog.objects.create(user=user, action="BILL_DISCOUNT",
                                detail=f"{bill.bill_no}: discount {discount} by {user}")
    return bill


KITCHEN_ACTIVE = (Order.Status.PENDING, Order.Status.PREPARING, Order.Status.READY)


@transaction.atomic
def void_bill(bill, user):
    """Void an unpaid bill. If the kitchen is done with the table, the
    session is released too (nothing is owed). Returns True when the
    table was released."""
    if bill.status == Bill.Status.VOID:
        raise ValueError("This bill is already voided.")
    if bill.status == Bill.Status.PAID:
        raise ValueError("This bill is already paid.")
    if bill.paid_total > 0:
        raise ValueError(
            "This bill has payments recorded — voiding would hide money "
            "received. Use the payment history instead.")
    bill.status = Bill.Status.VOID
    bill.save(update_fields=["status"])
    AuditLog.objects.create(user=user, action="BILL_VOID",
                            detail=f"{bill.bill_no} voided by {user}")
    session = bill.session
    released = False
    if session.is_active and not session.orders.filter(status__in=KITCHEN_ACTIVE).exists():
        AuditLog.objects.create(
            user=user, action="SESSION_CLOSED",
            detail=f"Table {session.table.number} released after voiding {bill.bill_no}")
        session.close()
        released = True
    return released


@transaction.atomic
def release_session(session, user):
    """Free the table: close the session once the money is settled.

    Blocks when an unpaid bill exists, when there are unbilled orders,
    or when the kitchen is still working on this table."""
    if not session.is_active:
        raise ValueError("This session is already closed.")
    bill = getattr(session, "bill", None)
    if bill and bill.status in (Bill.Status.OPEN, Bill.Status.PARTIAL) and bill.due > 0:
        raise ValueError("Record payment or void the bill before releasing the table.")
    if bill is None and session.orders.exclude(status=Order.Status.CANCELLED).exists():
        raise ValueError("Create the bill first — this table has unbilled orders.")
    active = session.orders.filter(status__in=KITCHEN_ACTIVE).count()
    if active:
        raise ValueError(
            f"Kitchen still has {active} active order(s) on this table — "
            "wait for them to finish first.")
    AuditLog.objects.create(
        user=user, action="SESSION_CLOSED",
        detail=f"Table {session.table.number} released by {user}")
    session.close()


@transaction.atomic
def record_payment(bill, method, amount, user, reference_no=""):
    """Split payments allowed. Overpayment is rejected (change is a
    separate cashier decision, not silently kept). Closing the session
    happens only when due hits zero."""
    amount = q(amount)
    if method not in Payment.Method.values:
        raise ValueError(f"Unknown payment method: {method}")
    if bill.status in (Bill.Status.PAID, Bill.Status.VOID):
        raise ValueError("This bill is already closed.")
    if amount <= 0 or amount > bill.due:
        raise ValueError(f"Payment must be between 0 and the due amount ({bill.due}).")
    paid_before = bill.paid_total  # read BEFORE creating, avoids stale related-manager cache
    payment = bill.payments.create(method=method, amount=amount, received_by=user,
                                   reference_no=reference_no)
    AuditLog.objects.create(user=user, action="PAYMENT",
                            detail=f"{bill.bill_no}: {amount} via {method} by {user}")
    due_after = bill.grand_total - (paid_before + amount)
    if due_after == 0:
        bill.status = Bill.Status.PAID
        bill.paid_at = timezone.now()
        bill.save(update_fields=["status", "paid_at"])
        AuditLog.objects.create(user=user, action="SESSION_CLOSED",
                                detail=f"{bill.bill_no}: session {bill.session_id} closed")
        bill.session.close()
    else:
        bill.status = Bill.Status.PARTIAL
        bill.save(update_fields=["status"])
    return payment


def log(user, action, detail):
    AuditLog.objects.create(user=user, action=action, detail=detail)


def _recalc_open_bill(bill, user=None):
    """Re-derive totals of an unpaid OPEN bill after items changed.
    Discount is clamped so it can never exceed the new subtotal."""
    base = calculate_bill(bill.session, Decimal("0"))
    discount = min(bill.discount, base["subtotal"])
    if discount != bill.discount:
        log(user, "BILL_DISCOUNT",
            f"{bill.bill_no}: discount {bill.discount} → {discount} "
            "after item change")
    totals = calculate_bill(bill.session, discount)
    for k, v in totals.items():
        setattr(bill, k, v)
    bill.save()


@transaction.atomic
def set_item_status(order, item, action, user):
    """Kitchen/waiter per-item action: 'receive' (handed to guest) or
    'cancel' (not available / taken off the bill).

    Guards: no changes after the order is served/cancelled, and no item
    cancellations once money has been received on the bill.
    """
    if order.status in (Order.Status.SERVED, Order.Status.CANCELLED):
        raise ValueError(
            f"{order.order_no} is already {order.status} — items cannot change.")
    if item.status != OrderItem.Status.ACTIVE:
        raise ValueError(f"This item is already {item.get_status_display()}.")

    if action == "receive":
        item.status = OrderItem.Status.RECEIVED
        item.save(update_fields=["status"])
        log(user, "ORDER_STATUS",
            f"{order.order_no}: “{item.menu_item.name}” received by {user}")
        if (not order.items.filter(status=OrderItem.Status.ACTIVE).exists()
                and order.status == Order.Status.READY):
            order.status = Order.Status.SERVED
            order.save(update_fields=["status", "updated_at"])
            log(user, "ORDER_STATUS",
                f"{order.order_no}: auto-served — all items received")
        else:
            order.save(update_fields=["updated_at"])  # bump so the board polls it

    elif action == "cancel":
        bill = Bill.objects.filter(session=order.session).first()
        if bill and bill.paid_total > 0:
            raise ValueError(
                "Payments are already recorded on this bill — "
                "items cannot be cancelled now.")
        item.status = OrderItem.Status.CANCELLED
        item.save(update_fields=["status"])
        log(user, "ORDER_CANCELLED",
            f"{order.order_no}: “{item.menu_item.name}” cancelled by {user}")
        if not order.items.exclude(status=OrderItem.Status.CANCELLED).exists():
            order.status = Order.Status.CANCELLED
            order.save(update_fields=["status", "updated_at"])
            log(user, "ORDER_CANCELLED",
                f"{order.order_no}: every item cancelled — order closed")
        else:
            order.save(update_fields=["updated_at"])
        if bill and bill.status == Bill.Status.OPEN:
            _recalc_open_bill(bill, user)

    else:
        raise ValueError("Unknown item action.")


def sync_reservation_table(table):
    """Keep a free table's status aligned with today's bookings.

    OCCUPIED belongs to the open session (start_session/close own it), so
    this only flips AVAILABLE <-> RESERVED. Call after any booking change.
    """
    if table.active_session:
        return
    if table.status not in (Table.Status.AVAILABLE, Table.Status.RESERVED):
        return
    has_booking = table.reservations.filter(
        date_time__date=timezone.localdate(),
        status__in=[Reservation.Status.BOOKED, Reservation.Status.SEATED],
    ).exists()
    want = Table.Status.RESERVED if has_booking else Table.Status.AVAILABLE
    if table.status != want:
        table.status = want
        table.save(update_fields=["status"])


def start_session(table):
    """Reuse the open session if one exists, else start a new one."""
    session = table.active_session
    if session:
        return session, False
    session = TableSession.objects.create(table=table)
    table.status = "OCCUPIED"
    table.save(update_fields=["status"])
    return session, True
