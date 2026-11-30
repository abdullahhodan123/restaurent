"""All models. Money is ALWAYS DecimalField -- never FloatField.

Design notes (from the spec doc):
* OrderItem.unit_price is a snapshot: later menu price changes do not
  rewrite history.
* Table.qr_token is an unguessable UUID, never the table number.
* One active TableSession per table at a time; payment closes it.
* Reports must count only Paid bills / non-cancelled orders.
"""
import uuid
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.utils import timezone

BD_PHONE = RegexValidator(
    r"^01[3-9]\d{8}$", "Enter a valid Bangladeshi mobile number, e.g. 01XXXXXXXXX.")

MONEY = dict(max_digits=12, decimal_places=2)


class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)
    name_bn = models.CharField("Name (Bengali)", max_length=100, blank=True)
    display_order = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["display_order", "name"]
        verbose_name_plural = "Categories"

    def __str__(self):
        return self.name


class MenuItem(models.Model):
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="items")
    name = models.CharField(max_length=150)
    name_bn = models.CharField("Name (Bengali)", max_length=150, blank=True)
    description = models.TextField(blank=True)
    price = models.DecimalField(**MONEY, validators=[MinValueValidator(Decimal("0.01"))])
    image = models.ImageField(upload_to="menu/", blank=True, null=True)
    is_available = models.BooleanField(default=True)
    is_veg = models.BooleanField("Vegetarian", default=False)
    prep_time_min = models.PositiveSmallIntegerField(default=15)

    class Meta:
        ordering = ["category__display_order", "name"]

    def __str__(self):
        return f"{self.name} ({self.price})"


class Table(models.Model):
    class Status(models.TextChoices):
        AVAILABLE = "AVAILABLE", "Available"
        OCCUPIED = "OCCUPIED", "Occupied"
        RESERVED = "RESERVED", "Reserved"

    number = models.PositiveSmallIntegerField(unique=True)
    seats = models.PositiveSmallIntegerField(default=4)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.AVAILABLE)
    qr_token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False, db_index=True)

    class Meta:
        ordering = ["number"]

    def __str__(self):
        return f"Table {self.number}"

    def qr_url(self, request=None):
        path = f"/t/{self.qr_token}/"
        if request is not None:
            return request.build_absolute_uri(path)
        return path

    @property
    def active_session(self):
        return self.sessions.filter(is_active=True).first()


class TableSession(models.Model):
    table = models.ForeignKey(Table, on_delete=models.PROTECT, related_name="sessions")
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(blank=True, null=True)
    is_active = models.BooleanField(default=True)
    guest_name = models.CharField(max_length=100, blank=True)
    guest_phone = models.CharField(max_length=11, blank=True, validators=[BD_PHONE])

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.table} — session #{self.pk} ({'open' if self.is_active else 'closed'})"

    def close(self):
        self.is_active = False
        self.ended_at = timezone.now()
        self.save(update_fields=["is_active", "ended_at"])
        self.table.status = Table.Status.AVAILABLE
        self.table.save(update_fields=["status"])


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        PREPARING = "PREPARING", "Preparing"
        READY = "READY", "Ready"
        SERVED = "SERVED", "Served"
        CANCELLED = "CANCELLED", "Cancelled"

    class Source(models.TextChoices):
        QR = "QR", "QR (guest)"
        POS = "POS", "POS (cashier)"

    order_no = models.CharField(max_length=20, unique=True, db_index=True)
    session = models.ForeignKey(TableSession, on_delete=models.PROTECT, related_name="orders")
    source = models.CharField(max_length=3, choices=Source.choices, default=Source.QR)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    note = models.TextField(blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="pos_orders")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    # Idempotency: one key per confirm click; a retry with the same key
    # returns the original order instead of duplicating it.
    idempotency_key = models.CharField(max_length=64, unique=True, null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.order_no} ({self.session.table})"

    @property
    def subtotal(self):
        return sum((i.line_total for i in self.items.all()), Decimal("0"))

    TRANSITIONS = {
        Status.PENDING: {Status.PREPARING, Status.CANCELLED},
        Status.PREPARING: {Status.READY, Status.CANCELLED},
        Status.READY: {Status.SERVED, Status.CANCELLED},
        Status.SERVED: set(),
        Status.CANCELLED: set(),
    }

    def can_move_to(self, new_status):
        return new_status in self.TRANSITIONS[self.status]


class OrderItem(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        RECEIVED = "RECEIVED", "Received"
        CANCELLED = "CANCELLED", "Cancelled"

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    menu_item = models.ForeignKey(MenuItem, on_delete=models.PROTECT)
    quantity = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(50)])
    unit_price = models.DecimalField(**MONEY)  # snapshot at order time
    note = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)

    class Meta:
        ordering = ["id"]

    @property
    def line_total(self):
        if self.status == self.Status.CANCELLED:
            return Decimal("0")
        return self.unit_price * self.quantity

    def __str__(self):
        return f"{self.quantity} × {self.menu_item.name}"


class Bill(models.Model):
    class Status(models.TextChoices):
        OPEN = "OPEN", "Open"
        PAID = "PAID", "Paid"
        PARTIAL = "PARTIAL", "Partially Paid"
        VOID = "VOID", "Void"

    bill_no = models.CharField(max_length=20, unique=True)
    session = models.OneToOneField(TableSession, on_delete=models.PROTECT, related_name="bill")
    subtotal = models.DecimalField(**MONEY, default=Decimal("0"))
    discount = models.DecimalField(**MONEY, default=Decimal("0"))
    vat = models.DecimalField(**MONEY, default=Decimal("0"))
    service_charge = models.DecimalField(**MONEY, default=Decimal("0"))
    grand_total = models.DecimalField(**MONEY, default=Decimal("0"))
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="bills")
    created_at = models.DateTimeField(auto_now_add=True)
    paid_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.bill_no} — {self.grand_total}"

    @property
    def paid_total(self):
        return sum((p.amount for p in self.payments.all()), Decimal("0"))

    @property
    def due(self):
        return max(self.grand_total - self.paid_total, Decimal("0"))


class Payment(models.Model):
    class Method(models.TextChoices):
        CASH = "CASH", "Cash"
        CARD = "CARD", "Card"
        BKASH = "BKASH", "bKash"
        NAGAD = "NAGAD", "Nagad"
        # Legacy combined mobile-banking value (kept for old bills).
        MFS = "MFS", "Mobile Banking (bKash/Nagad)"

    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name="payments")
    method = models.CharField(max_length=5, choices=Method.choices)
    amount = models.DecimalField(**MONEY, validators=[MinValueValidator(Decimal("0.01"))])
    reference_no = models.CharField(max_length=100, blank=True, help_text="Card auth / bKash TrxID")
    received_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="payments_received")
    paid_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-paid_at"]


class Expense(models.Model):
    title = models.CharField(max_length=200)
    category = models.CharField(max_length=100, default="General")
    amount = models.DecimalField(**MONEY, validators=[MinValueValidator(Decimal("0.01"))])
    date = models.DateField(default=timezone.localdate)
    added_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="expenses")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-created_at"]


class Reservation(models.Model):
    class Status(models.TextChoices):
        BOOKED = "BOOKED", "Booked"
        SEATED = "SEATED", "Seated"
        CANCELLED = "CANCELLED", "Cancelled"
        NO_SHOW = "NO_SHOW", "No Show"

    name = models.CharField(max_length=100)
    phone = models.CharField(max_length=11, validators=[BD_PHONE])
    table = models.ForeignKey(Table, on_delete=models.PROTECT, related_name="reservations")
    date_time = models.DateTimeField()
    guests = models.PositiveSmallIntegerField(default=2)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.BOOKED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date_time"]


class StaffCall(models.Model):
    class Type(models.TextChoices):
        WAITER = "WAITER", "Call Waiter"
        BILL = "BILL", "Request Bill"

    table = models.ForeignKey(Table, on_delete=models.CASCADE, related_name="calls")
    session = models.ForeignKey(TableSession, on_delete=models.SET_NULL, null=True, blank=True)
    type = models.CharField(max_length=6, choices=Type.choices)
    is_resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class AuditLog(models.Model):
    """Who did what, when -- for cancel / discount / void / status changes."""
    ACTION_CHOICES = [
        ("ORDER_CANCELLED", "Order cancelled"),
        ("ORDER_STATUS", "Order status changed"),
        ("BILL_DISCOUNT", "Bill discount applied"),
        ("BILL_VOID", "Bill voided"),
        ("PAYMENT", "Payment received"),
        ("SESSION_CLOSED", "Session closed"),
        ("MENU_PRICE_CHANGE", "Menu price changed"),
        ("MENU_ADD", "Menu item added"),
        ("MENU_UPDATE", "Menu item updated"),
        ("MENU_DELETE", "Menu item deleted"),
        ("MENU_TOGGLE", "Menu availability changed"),
        ("TABLE_ADD", "Table added"),
        ("TABLE_UPDATE", "Table updated"),
        ("TABLE_DELETE", "Table deleted"),
        ("TABLE_QR", "QR code regenerated"),
        ("STAFF_ADD", "Staff added"),
        ("STAFF_DELETE", "Staff removed"),
        ("STAFF_MODIFY", "Staff modified"),
        ("RESERVATION", "Reservation change"),
        ("EXPENSE", "Expense change"),
    ]
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=30, choices=ACTION_CHOICES)
    detail = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action} — {self.detail}"
