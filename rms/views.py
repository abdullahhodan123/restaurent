"""Views. Staff views: login + group check on every one (see decorators).
Guest views: no login, but only through an active TableSession, with
server-side price calculation and a per-session rate limit.
All POSTs are CSRF-protected by Django's middleware (templates include
{% csrf_token %}; the JSON order endpoint reads the csrftoken cookie).
"""
import csv
import io
import json
import os
import time
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Count, ProtectedError, Q, Sum
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from .decorators import role_home, role_required
from .forms import CategoryForm, ExpenseForm, MenuItemForm, ReservationForm, TableForm
from .models import (AuditLog, Bill, Category, Expense, MenuItem, Order, OrderItem,
                     Payment, Reservation, StaffCall, Table, TableSession)
from . import services

ALL_STAFF = ("Kitchen", "Waiter", "Cashier", "Manager", "Admin")


def _csv_safe(value):
    """Neutralise Excel/Sheets formula injection in CSV exports."""
    s = "" if value is None else str(value)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


# ---------------------------------------------------------------- helpers
def _guest_session(request):
    sid = request.session.get("table_session_id")
    if not sid:
        return None
    return TableSession.objects.filter(pk=sid, is_active=True).select_related("table").first()


def _order_dict(order):
    return {
        "id": order.id, "order_no": order.order_no,
        "table": order.session.table.number, "status": order.status,
        "source": order.source, "note": order.note,
        "created_at": order.created_at.isoformat(), "updated_at": order.updated_at.isoformat(),
        "subtotal": str(order.subtotal),
        "items": [{"id": i.id, "name": i.menu_item.name, "qty": i.quantity,
                   "price": str(i.unit_price), "total": str(i.line_total),
                   "note": i.note, "status": i.status}
                  for i in order.items.select_related("menu_item")],
    }


def _parse_since(request):
    raw = request.GET.get("since")
    if raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt if timezone.is_aware(dt) else timezone.make_aware(dt)
        except ValueError:
            pass
    return timezone.now() - timedelta(hours=12)


def _orders_api(request):
    """Shared polling endpoint for /kitchen/ and /pos/."""
    since = _parse_since(request)
    orders = (Order.objects.filter(updated_at__gte=since)
              .exclude(status__in=[Order.Status.SERVED, Order.Status.CANCELLED])
              .select_related("session__table").prefetch_related("items__menu_item")
              .order_by("created_at"))
    return JsonResponse({"now": timezone.now().isoformat(),
                         "orders": [_order_dict(o) for o in orders]})


def _rate_limited(cache_key, limit=None):
    """Fixed 60s window, time-bucketed so a polling page cannot slide it."""
    limit = limit or settings.GUEST_ORDER_RATE_LIMIT
    bucket = int(time.time() // 60)
    key = f"{cache_key}:{bucket}"
    count = cache.get(key, 0) + 1
    cache.set(key, count, 120)
    return count > limit


def _guest_rate_key(kind, session_id):
    return f"{kind}:{session_id}"


def _ip_rate_limited(request, kind, limit=60):
    """Per-IP cap on public order-status lookups (blocks order_no guessing).

    60/min ≈ 4× what a single open status page needs (poll every 4s).
    """
    ip = request.META.get("REMOTE_ADDR", "unknown")
    return _rate_limited(f"{kind}:{ip}", limit=limit)


# ---------------------------------------------------------------- guest
def table_entry(request, qr_token):
    """QR landing: validate token, start/reuse session, open the menu."""
    table = get_object_or_404(Table, qr_token=qr_token)
    session, _ = services.start_session(table)
    request.session["table_session_id"] = session.id
    request.session["table_number"] = table.number
    return redirect("menu")


@require_POST
def select_table(request):
    """Manual table pick for the cart — fallback when QR scanning fails."""
    if _ip_rate_limited(request, "table_pick", limit=15):
        return JsonResponse({"error": "Too many attempts. Try again in a minute."}, status=429)
    table = Table.objects.filter(pk=request.POST.get("table_id")).first()
    if not table:
        return JsonResponse({"error": "Pick a valid table."}, status=400)
    session, _ = services.start_session(table)
    request.session["table_session_id"] = session.id
    request.session["table_number"] = table.number
    return JsonResponse({"table": table.number})


def menu(request):
    session = _guest_session(request)
    q = (request.GET.get("q") or "").strip()
    veg = request.GET.get("veg") == "1"
    items = MenuItem.objects.filter(is_available=True).select_related("category")
    if q:
        items = items.filter(Q(name__icontains=q) | Q(name_bn__icontains=q) | Q(description__icontains=q))
    if veg:
        items = items.filter(is_veg=True)
    categories = Category.objects.filter(is_active=True).prefetch_related("items")
    tables = Table.objects.order_by("number")
    return render(request, "rms/menu.html", {
        "session": session, "categories": categories, "items": items,
        "q": q, "veg": veg, "tables": tables,
    })


@require_POST
def order_confirm(request):
    """JSON: {items:[{menu_item_id, quantity, note}], note, idempotency_key}.
    Prices are re-read from the DB in services.create_order -- the client
    cannot set them."""
    session = _guest_session(request)
    if not session:
        return JsonResponse({"error": "No active table session. Scan the table QR again."}, status=400)
    if _rate_limited(_guest_rate_key("guest_order", session.id)):
        return JsonResponse({"error": "Too many orders. Please wait a minute."}, status=429)
    try:
        data = json.loads(request.body or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON."}, status=400)
    try:
        order, created = services.create_order(
            session, data.get("items", []), note=data.get("note", ""),
            source=Order.Source.QR, idempotency_key=(data.get("idempotency_key") or "")[:64] or None)
    except (ValueError, MenuItem.DoesNotExist) as exc:
        return JsonResponse({"error": str(exc)}, status=400)
    return JsonResponse({"order_no": order.order_no, "created": created, "total": str(order.subtotal)})


def order_status_page(request, order_no):
    if _ip_rate_limited(request, "order_status"):
        return JsonResponse({"error": "Too many lookups. Try again in a minute."}, status=429)
    order = get_object_or_404(Order, order_no=order_no)
    return render(request, "rms/order_status.html", {"order": order})


def order_status_api(request, order_no):
    if _ip_rate_limited(request, "order_status"):
        return JsonResponse({"error": "Too many lookups. Try again in a minute."}, status=429)
    order = get_object_or_404(Order, order_no=order_no)
    return JsonResponse(_order_dict(order))


def order_token(request, order_no):
    """Printable kitchen token: table number, items, time, status.

    Guest-facing (no login -- the guest just placed it) and also
    linked from the kitchen board, so the token can be printed
    when the order reaches the kitchen.
    """
    if _ip_rate_limited(request, "order_status"):
        return JsonResponse({"error": "Too many lookups. Try again in a minute."}, status=429)
    order = get_object_or_404(Order, order_no=order_no)
    return render(request, "rms/token.html", {"order": order})


@require_POST
def call_staff(request):
    session = _guest_session(request)
    if not session:
        return JsonResponse({"error": "No active session."}, status=400)
    kind = request.POST.get("type")
    if kind not in StaffCall.Type.values:
        return HttpResponseBadRequest("Bad call type.")
    if _rate_limited(_guest_rate_key("staff_call", session.id), limit=5):
        return JsonResponse({"error": "Please wait a minute before calling again."}, status=429)
    StaffCall.objects.create(table=session.table, session=session, type=kind)
    messages.success(request, "Staff has been called. / কর্মীকে ডাকা হয়েছে।")
    return redirect("menu")


# ---------------------------------------------------------------- staff home
class StaffLoginView(auth_views.LoginView):
    """Login -> redirect each role to its own home screen."""

    template_name = "rms/login.html"

    def get_success_url(self):
        return reverse(role_home(self.request.user))


def landing(request):
    """Public front page: guests see hero + popular dishes; staff go home."""
    if request.user.is_authenticated:
        return redirect(role_home(request.user))
    featured = list(MenuItem.objects.filter(is_available=True)
                    .exclude(image="").order_by("?")[:10])
    return render(request, "rms/landing.html", {"items": featured})


def home(request):
    """Public root page: hero, feature cards and popular dishes from the DB.

    Popularity comes from real order lines; with no order history the
    first eight available items (category order) are used instead.
    """
    if request.user.is_authenticated:
        return redirect(role_home(request.user))
    popular = list(
        MenuItem.objects.filter(is_available=True)
        .annotate(order_count=Count(
            "orderitem",
            filter=~Q(orderitem__order__status=Order.Status.CANCELLED)))
        .select_related("category")
        .order_by("-order_count", "category__display_order", "name")[:8]
    )
    return render(request, "rms/home.html", {"popular": popular})


@login_required
def dashboard(request):
    """Manager/owner dashboard (Swad Ghar Figma frame 01).

    Today's sales/orders, active tables out of all tables, today's
    bazaar (expenses) and net (sales - bazaar), what's preparing now,
    a 7-day sales chart, the table floor grid, and today's orders
    with a status filter. All money is computed server-side from
    Paid bills / today's orders -- never from the browser.
    """
    # Non-managers (chef/waiter/cashier) land here after login or by
    # typing "/" -- send them to their own screen instead.
    if not (request.user.is_superuser
            or request.user.groups.filter(name__in=("Manager", "Admin")).exists()):
        return redirect(role_home(request.user))

    from .models import Expense, OrderItem, Reservation

    today = timezone.localdate()
    paid = Bill.objects.filter(status=Bill.Status.PAID, paid_at__date=today)
    today_sales = paid.aggregate(s=Sum("grand_total"))["s"] or Decimal("0")
    today_orders_qs = Order.objects.filter(created_at__date=today).exclude(status=Order.Status.CANCELLED)
    today_bazaar = Expense.objects.filter(date=today).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    total_tables = Table.objects.count()
    open_sessions = TableSession.objects.filter(is_active=True).count()
    open_bills = Bill.objects.filter(status__in=[Bill.Status.OPEN, Bill.Status.PARTIAL]).count()
    pending = Order.objects.filter(status=Order.Status.PENDING).count()
    reservations_today = Reservation.objects.filter(
        date_time__date=today).exclude(status=Reservation.Status.CANCELLED).count()
    avg_ticket = (today_sales / paid.count()) if paid.count() else Decimal("0")
    # Best-selling dish today (qty across non-cancelled orders).
    top_item = (OrderItem.objects.filter(order__created_at__date=today)
                .exclude(order__status=Order.Status.CANCELLED)
                .values("menu_item__name").annotate(qty=Sum("quantity"))
                .order_by("-qty").first())
    preparing = Order.objects.filter(status=Order.Status.PREPARING).select_related("session__table").prefetch_related("items__menu_item")
    # What's preparing, grouped by dish.
    preparing_items = {}
    for order in preparing:
        for item in order.items.all():
            row = preparing_items.setdefault(item.menu_item.name, {"qty": 0, "tables": set()})
            row["qty"] += item.quantity
            row["tables"].add(order.session.table.number)
    preparing_items = [
        {"name": name, "qty": row["qty"], "tables": sorted(row["tables"])}
        for name, row in sorted(preparing_items.items(), key=lambda kv: -kv[1]["qty"])
    ]
    # 7-day sales (paid bills, oldest -> today) for the chart.
    week = []
    for i in range(6, -1, -1):
        day = today - timedelta(days=i)
        total = Bill.objects.filter(status=Bill.Status.PAID, paid_at__date=day).aggregate(s=Sum("grand_total"))["s"] or Decimal("0")
        week.append({"date": day, "total": total})
    week_max = max((w["total"] for w in week), default=Decimal("0"))
    calls = StaffCall.objects.filter(is_resolved=False)
    status_filter = (request.GET.get("status") or "").strip()
    recent = Order.objects.select_related("session__table").order_by("-created_at")
    if status_filter in Order.Status.values:
        recent = recent.filter(status=status_filter)
    # Status -> badge class for the orders table.
    badge = {
        Order.Status.PENDING: "bg-secondary",
        Order.Status.PREPARING: "bg-primary",
        Order.Status.READY: "bg-info text-dark",
        Order.Status.SERVED: "bg-success",
        Order.Status.CANCELLED: "bg-danger",
    }
    return render(request, "rms/dashboard.html", {
        "today_sales": today_sales,
        "today_bills": paid.count(),
        "today_orders": today_orders_qs.count(),
        "open_sessions": open_sessions,
        "total_tables": total_tables,
        "open_bills": open_bills,
        "reservations_today": reservations_today,
        "avg_ticket": avg_ticket,
        "top_item": top_item,
        "today_bazaar": today_bazaar,
        "today_net": today_sales - today_bazaar,
        "pending_orders": pending,
        "preparing_count": preparing.count(),
        "preparing_items": preparing_items,
        "week_sales": week,
        "week_max": week_max,
        "tables": Table.objects.all(),
        "calls": calls,
        "status_filter": status_filter,
        "order_statuses": Order.Status.choices,
        "status_badges": badge,
        "recent_orders": recent[:20],
    })


# ---------------------------------------------------------------- kitchen
@role_required("Kitchen", "Manager", "Admin")
def kitchen(request):
    resp = render(request, "rms/kitchen.html")
    # A KDS must never show a stale board: the browser (or any proxy)
    # may not reuse an old copy of this page.
    resp["Cache-Control"] = "no-store"
    return resp


@role_required("Kitchen", "Manager", "Admin")
def kitchen_api(request):
    # Kitchen board needs the Picked Up (SERVED) column too, so include
    # today's served orders; _orders_api excludes them for POS.
    since = _parse_since(request)
    # Cancelled orders are included on purpose: the board merges polls into
    # a persistent list, so it needs the cancelled copy (fetched once,
    # filtered out client-side) to make the card disappear live.
    orders = (Order.objects.filter(updated_at__gte=since)
              .select_related("session__table").prefetch_related("items__menu_item")
              .order_by("created_at"))
    resp = JsonResponse({"now": timezone.now().isoformat(),
                         "orders": [_order_dict(o) for o in orders]})
    resp["Cache-Control"] = "no-store"
    return resp


def _wants_json(request):
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


@role_required("Kitchen", "Manager", "Admin")
@require_POST
def kitchen_status(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    new = request.POST.get("status")
    if new not in Order.Status.values or not order.can_move_to(new):
        ok, msg = False, f"Cannot move {order.status} → {new}."
    else:
        order.status = new
        # updated_at must be in update_fields or auto_now won't bump it,
        # and the polling board would never see this change.
        order.save(update_fields=["status", "updated_at"])
        act = ("ORDER_CANCELLED" if new == Order.Status.CANCELLED
               else "ORDER_STATUS")
        services.log(request.user, act,
                     f"{order.order_no}: {order.status} by {request.user}")
        ok, msg = True, f"{order.order_no} is now {new}."
    if _wants_json(request):
        return JsonResponse({"ok": ok, "message": msg})
    (messages.success if ok else messages.error)(request, msg)
    return redirect("kitchen")


@role_required("Kitchen", "Waiter", "Manager", "Admin")
@require_POST
def kitchen_item(request, order_id, item_id):
    """Per-item receive / cancel from the kitchen board."""
    order = get_object_or_404(Order, pk=order_id)
    item = get_object_or_404(OrderItem, pk=item_id, order=order)
    verb = "received" if request.POST.get("action") == "receive" else "cancelled"
    try:
        services.set_item_status(order, item, request.POST.get("action", ""),
                                 request.user)
        ok, msg = True, f"{order.order_no}: {item.menu_item.name} {verb}."
    except ValueError as exc:
        ok, msg = False, str(exc)
    if _wants_json(request):
        return JsonResponse({"ok": ok, "message": msg})
    (messages.success if ok else messages.error)(request, msg)
    return redirect("kitchen")


# ---------------------------------------------------------------- waiter
@role_required("Waiter", "Manager", "Admin")
def waiter(request):
    tables = list(Table.objects.prefetch_related("sessions").all())
    calls = list(StaffCall.objects.filter(is_resolved=False)
                 .select_related("table").order_by("created_at"))
    ready = list(Order.objects.filter(status=Order.Status.READY)
                 .select_related("session__table").prefetch_related("items__menu_item")
                 .order_by("created_at"))
    # Attach live session info per table for the floor grid.
    for t in tables:
        t.live = t.sessions.filter(is_active=True).first()
        t.order_count = (t.live.orders.filter(status__in=[
            Order.Status.PENDING, Order.Status.PREPARING, Order.Status.READY]).count()
            if t.live else 0)
    if request.method == "POST" and request.POST.get("resolve_call"):
        StaffCall.objects.filter(pk=request.POST["resolve_call"]).update(is_resolved=True)
        messages.success(request, "Call resolved.")
        return redirect("waiter")
    return render(request, "rms/waiter.html", {
        "tables": tables, "calls": calls, "ready": ready,
        "occupied": sum(1 for t in tables if t.status == Table.Status.OCCUPIED),
        "ready_count": len(ready), "calls_count": len(calls),
    })


@role_required("Waiter", "Manager", "Admin")
@require_POST
def waiter_serve(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if not order.can_move_to(Order.Status.SERVED):
        messages.error(request, f"Only a Ready order can be served (now {order.status}).")
    else:
        order.status = Order.Status.SERVED
        order.save(update_fields=["status", "updated_at"])
        services.log(request.user, "ORDER_STATUS", f"{order.order_no} served by {request.user}")
    return redirect("waiter")


# ---------------------------------------------------------------- POS / billing
@role_required("Cashier", "Manager", "Admin")
def pos(request):
    sessions = list(TableSession.objects.filter(is_active=True)
                    .select_related("table").prefetch_related("orders__items"))
    today = timezone.localdate()
    collected = (Payment.objects.filter(paid_at__date=today)
                 .aggregate(s=Sum("amount"))["s"] or Decimal("0"))
    open_bills = Bill.objects.filter(status__in=[Bill.Status.OPEN, Bill.Status.PARTIAL])
    pending_orders = Order.objects.filter(status=Order.Status.PENDING).count()
    # Per-session running total (server-side, from active orders).
    for s in sessions:
        s.order_count = sum(1 for o in s.orders.all() if o.status != Order.Status.CANCELLED)
        s.running_total = sum((o.subtotal for o in s.orders.all()
                               if o.status != Order.Status.CANCELLED), Decimal("0"))
        s.has_bill = Bill.objects.filter(session=s).exists()
    return render(request, "rms/pos.html", {
        "sessions": sessions,
        "collected_today": collected,
        "open_bill_count": open_bills.count(),
        "open_bill_due": open_bills.aggregate(s=Sum("grand_total"))["s"] or Decimal("0"),
        "pending_orders": pending_orders,
    })


@role_required("Cashier", "Manager", "Admin")
def pos_api(request):
    return _orders_api(request)


@role_required("Cashier", "Manager", "Admin")
def pos_bill(request, session_id):
    session = get_object_or_404(TableSession, pk=session_id)
    bill = getattr(session, "bill", None)
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "create":
                if bill is not None and bill.status == Bill.Status.VOID:
                    raise ValueError(
                        "This bill was voided — release the table first.")
                discount = Decimal(request.POST.get("discount") or "0")
                if bill is None:
                    bill = services.get_or_create_bill(session, request.user, discount)
                elif discount:
                    # Recompute on the existing bill only if still unpaid.
                    if bill.status == Bill.Status.OPEN:
                        totals = services.calculate_bill(session, discount)
                        for k, v in totals.items():
                            setattr(bill, k, v)
                        bill.save()
                        services.log(request.user, "BILL_DISCOUNT", f"{bill.bill_no}: discount {discount}")
                messages.success(request, "Bill ready.")
            elif action == "pay":
                if bill is None:
                    raise ValueError("Create the bill first.")
                amount = Decimal(request.POST.get("amount"))
                services.record_payment(bill, request.POST.get("method", "CASH"),
                                        amount, request.user, request.POST.get("reference_no", ""))
                messages.success(request, "Payment recorded.")
                if bill.status == Bill.Status.PAID:
                    return redirect("bill_print", bill_id=bill.id)
            elif action == "void":
                if bill is None:
                    raise ValueError("No bill to void.")
                released = services.void_bill(bill, request.user)
                messages.warning(
                    request,
                    "Bill voided — table released."
                    if released else
                    "Bill voided. Kitchen still has active orders — "
                    "release the table when they finish.")
        except (ValueError, InvalidOperation) as exc:
            messages.error(request, str(exc))
        return redirect("pos_bill", session_id=session.id)
    totals = services.calculate_bill(session) if bill is None else None
    return render(request, "rms/pos_bill.html", {
        "session": session, "bill": bill, "totals": totals,
        "menu_items": MenuItem.objects.filter(is_available=True).select_related("category")})


@role_required("Cashier", "Manager", "Admin")
@require_POST
def pos_release(request, session_id):
    """Free a table from POS: close the session once money is settled."""
    session = get_object_or_404(TableSession, pk=session_id, is_active=True)
    try:
        services.release_session(session, request.user)
        messages.success(
            request,
            f"Table {session.table.number} released.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("pos")


@role_required("Cashier", "Manager", "Admin")
def bill_print(request, bill_id):
    bill = get_object_or_404(Bill, pk=bill_id)
    return render(request, "rms/receipt.html", {"bill": bill})


@role_required("Cashier", "Manager", "Admin")
@require_POST
def pos_manual_order(request):
    """Cashier creates an order for a table without a guest QR scan."""
    session_id = request.POST.get("session_id")
    session = get_object_or_404(TableSession, pk=session_id, is_active=True)
    items = [{"menu_item_id": k.split("_")[1], "quantity": int(v)}
             for k, v in request.POST.items() if k.startswith("qty_") and int(v or 0) > 0]
    try:
        services.create_order(session, items, source=Order.Source.POS, created_by=request.user)
        messages.success(request, "POS order created.")
    except (ValueError, MenuItem.DoesNotExist) as exc:
        messages.error(request, str(exc))
    return redirect("pos_bill", session_id=session.id)


# ---------------------------------------------------------------- manage
@role_required("Manager", "Admin")
def manage_menu(request):
    """Add / edit / delete menu items and categories.

    POST action= add (default) | update | delete | toggle | new_category
    GET  ?edit=<id> pre-fills the item form for editing.
    """
    edit_item = None
    form = None
    cat_form = None

    if request.method == "POST":
        action = request.POST.get("action") or "add"

        if action == "delete":
            item = get_object_or_404(MenuItem, pk=request.POST.get("item_id"))
            name = item.name
            try:
                item.delete()
                services.log(request.user, "MENU_DELETE", f"“{name}” deleted")
                messages.success(request, f"“{name}” deleted.")
            except ProtectedError:
                messages.error(
                    request,
                    f"“{name}” has past orders, so it can't be deleted. "
                    "Mark it unavailable instead.")
            return redirect("manage_menu")

        if action == "toggle":
            item = get_object_or_404(MenuItem, pk=request.POST.get("item_id"))
            item.is_available = not item.is_available
            item.save(update_fields=["is_available"])
            state = "now available" if item.is_available else "hidden from menu"
            services.log(request.user, "MENU_TOGGLE", f"“{item.name}” {state}")
            messages.success(request, f"“{item.name}” {state}.")
            return redirect("manage_menu")

        if action == "update":
            edit_item = get_object_or_404(MenuItem, pk=request.POST.get("item_id"))
            old_price = edit_item.price  # capture before is_valid() mutates the instance
            form = MenuItemForm(request.POST, request.FILES, instance=edit_item)
            if form.is_valid():
                item = form.save()
                if item.price != old_price:
                    services.log(request.user, "MENU_PRICE_CHANGE",
                                 f"{item.name}: {old_price} → {item.price}")
                elif form.has_changed():
                    services.log(request.user, "MENU_UPDATE",
                                 f"“{item.name}” details edited")
                messages.success(request, f"“{item.name}” updated.")
                return redirect("manage_menu")

        elif action == "new_category":
            cat_form = CategoryForm(request.POST)
            if cat_form.is_valid():
                cat_form.save()
                messages.success(request, "Category added.")
                return redirect("manage_menu")
            form = MenuItemForm()

        else:  # add
            form = MenuItemForm(request.POST, request.FILES)
            if form.is_valid():
                item = form.save()
                services.log(request.user, "MENU_ADD",
                             f"“{item.name}” added at {item.price}")
                messages.success(request, f"“{item.name}” added to the menu.")
                return redirect("manage_menu")

    if form is None:
        if request.method == "GET" and request.GET.get("edit"):
            edit_item = get_object_or_404(MenuItem, pk=request.GET.get("edit"))
        form = MenuItemForm(instance=edit_item)
    if cat_form is None:
        cat_form = CategoryForm()

    return render(request, "rms/manage_menu.html", {
        "items": MenuItem.objects.select_related("category")
                 .order_by("category__display_order", "name"),
        "form": form, "cat_form": cat_form, "edit_item": edit_item,
    })


@role_required("Manager", "Admin")
def manage_tables(request):
    """Add / edit / delete tables, regenerate QR tokens.

    POST action= add (default) | update | delete | regenerate
    GET  ?edit=<id> pre-fills the table form.
    Status rule: an open TableSession owns the status (forced OCCUPIED);
    without a session a table can only be AVAILABLE or RESERVED.
    """
    edit_table = None
    form = None

    if request.method == "POST":
        action = request.POST.get("action") or "add"

        if action == "delete":
            table = get_object_or_404(Table, pk=request.POST.get("table_id"))
            num = table.number
            try:
                table.delete()
                services.log(request.user, "TABLE_DELETE", f"Table {num} deleted")
                messages.success(request, f"Table {num} deleted.")
            except ProtectedError:
                messages.error(
                    request,
                    f"Table {num} has guest sessions, so it can't be deleted. "
                    "Set it to Available or Reserved instead.")
            return redirect("manage_tables")

        if action == "regenerate":
            table = get_object_or_404(Table, pk=request.POST.get("table_id"))
            table.qr_token = uuid.uuid4()
            table.save(update_fields=["qr_token"])
            services.log(request.user, "TABLE_QR",
                         f"Table {table.number} QR token regenerated")
            messages.success(
                request,
                f"Table {table.number} QR regenerated — the old code is dead, "
                "reprint the QR sheet.")
            return redirect("manage_tables")

        if action == "update":
            edit_table = get_object_or_404(Table, pk=request.POST.get("table_id"))
            form = TableForm(request.POST, instance=edit_table)
            if form.is_valid():
                if edit_table.active_session:
                    form.instance.status = Table.Status.OCCUPIED  # session owns status
                elif form.cleaned_data["status"] == Table.Status.OCCUPIED:
                    form.add_error(
                        "status",
                        "No open session — a table becomes Occupied automatically "
                        "when guests scan the QR. Choose Available or Reserved.")
                if not form.errors:
                    table = form.save()
                    services.log(request.user, "TABLE_UPDATE",
                                 f"Table {table.number} updated "
                                 f"({', '.join(form.changed_data) or 'details'})")
                    messages.success(request, f"Table {table.number} updated.")
                    return redirect("manage_tables")

        else:  # add
            form = TableForm(request.POST)
            if form.is_valid():
                if form.cleaned_data["status"] == Table.Status.OCCUPIED:
                    form.add_error(
                        "status",
                        "A new table starts as Available — it becomes Occupied "
                        "when guests scan the QR.")
                else:
                    table = form.save()
                    services.log(request.user, "TABLE_ADD",
                                 f"Table {table.number} added "
                                 f"({table.seats} seats)")
                    messages.success(request, f"Table {table.number} added.")
                    return redirect("manage_tables")

    if form is None:
        if request.method == "GET" and request.GET.get("edit"):
            edit_table = get_object_or_404(Table, pk=request.GET.get("edit"))
        form = TableForm(instance=edit_table)

    if edit_table and edit_table.active_session:
        form.fields["status"].widget.attrs["disabled"] = True

    return render(request, "rms/manage_tables.html", {
        "tables": Table.objects.all(),
        "form": form, "edit_table": edit_table,
    })


@role_required("Manager", "Admin")
def qr_sheet(request):
    """Printable page: one QR card per table (browser print, A4)."""
    return render(request, "rms/qr_sheet.html", {"tables": Table.objects.all()})


@role_required("Manager", "Admin")
def qr_image(request, table_id):
    import qrcode
    table = get_object_or_404(Table, pk=table_id)
    img = qrcode.make(table.qr_url(request))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return HttpResponse(buf.getvalue(), content_type="image/png")


@role_required("Manager", "Admin")
def manage_staff(request):
    from django.contrib.auth.models import Group, User
    groups = list(Group.objects.order_by("name"))
    valid = {g.name for g in groups}

    if request.method == "POST":
        action = request.POST.get("action")
        actor = request.user
        can_admin = actor.is_superuser or actor.groups.filter(name="Admin").exists()

        if action == "add":
            username = (request.POST.get("username") or "").strip()
            first_name = (request.POST.get("first_name") or "").strip()
            password = request.POST.get("password") or ""
            group_name = request.POST.get("group") or ""
            if not username or len(password) < 8:
                messages.error(request,
                               "Username and a password of 8+ characters are required.")
            elif group_name not in valid:
                messages.error(request, "Pick a valid role.")
            elif User.objects.filter(username__iexact=username).exists():
                messages.error(request, f'Username "{username}" already exists.')
            elif group_name == "Admin" and not can_admin:
                messages.error(request, "Only an Admin can add another Admin.")
            else:
                new_user = User.objects.create_user(
                    username=username, first_name=first_name,
                    password=password)
                new_user.groups.add(Group.objects.get(name=group_name))
                services.log(actor, "STAFF_ADD",
                             f'"{username}" added as {group_name}')
                messages.success(request, f'Added "{username}" as {group_name}.')
            return redirect("manage_staff")

        target = get_object_or_404(User, pk=request.POST.get("user_id"))

        if action == "delete":
            if target == actor:
                messages.error(request, "You cannot remove your own account.")
            elif target.is_superuser and not actor.is_superuser:
                messages.error(request, "Only a superuser can remove an admin account.")
            else:
                uname = target.username
                target.delete()
                services.log(actor, "STAFF_DELETE", f'"{uname}" removed')
                messages.success(request, f'Removed "{uname}".')

        elif action == "toggle":
            blocking = target.is_active
            if target == actor:
                messages.error(request, "You cannot block your own account.")
            elif blocking and target.is_superuser and not actor.is_superuser:
                messages.error(request, "Only a superuser can block an admin account.")
            else:
                target.is_active = not blocking
                target.save(update_fields=["is_active"])
                services.log(actor, "STAFF_MODIFY",
                             f'"{target.username}" '
                             f'{"blocked" if blocking else "activated"}')
                messages.success(
                    request,
                    ("Blocked" if blocking else "Activated") +
                    f' "{target.username}".')

        elif action == "set_group":
            group_name = request.POST.get("group") or ""
            if target == actor:
                messages.error(request, "You cannot change your own role.")
            elif group_name not in valid:
                messages.error(request, "Pick a valid role.")
            elif group_name == "Admin" and not can_admin:
                messages.error(request, "Only an Admin can assign the Admin role.")
            else:
                target.groups.set(Group.objects.filter(name=group_name))
                services.log(actor, "STAFF_MODIFY",
                             f'"{target.username}" role → {group_name}')
                messages.success(request, f'"{target.username}" is now {group_name}.')

        return redirect("manage_staff")

    users = User.objects.prefetch_related("groups").order_by("username")
    for u in users:
        u.group_names = [g.name for g in u.groups.all()]
    can_admin = (request.user.is_superuser
                 or request.user.groups.filter(name="Admin").exists())
    return render(request, "rms/manage_staff.html",
                  {"users": users, "groups": groups, "can_admin": can_admin})


@role_required("Manager", "Admin")
def expenses(request):
    if request.method == "POST":
        if request.POST.get("action") == "delete":
            exp = get_object_or_404(Expense, pk=request.POST.get("expense_id"))
            title = exp.title
            exp.delete()
            services.log(request.user, "EXPENSE", f'Expense "{title}" deleted')
            messages.success(request, f'Expense "{title}" deleted.')
            return redirect("expenses")
        form = ExpenseForm(request.POST)
        if form.is_valid():
            exp = form.save(commit=False)
            exp.added_by = request.user
            exp.save()
            services.log(request.user, "EXPENSE",
                         f'Expense "{exp.title}" added ({exp.amount})')
            messages.success(request, f'Expense "{exp.title}" added.')
            return redirect("expenses")
        messages.error(request, "Could not save — check the fields below.")
    else:
        form = ExpenseForm()

    today = timezone.localdate()
    month = request.GET.get("month") or ""
    qs = Expense.objects.all()
    filtered = qs
    if month:
        try:
            year, mon = int(month[:4]), int(month[5:7])
            if not (1 <= mon <= 12 and 2000 <= year <= 2100):
                raise ValueError
            filtered = qs.filter(date__year=year, date__month=mon)
        except ValueError:
            month = ""

    def total(q):
        return q.aggregate(s=Sum("amount"))["s"] or Decimal("0")

    cats = list(filtered.values("category")
                .annotate(t=Sum("amount")).order_by("-t")[:6])
    cat_max = cats[0]["t"] if cats else Decimal("0")
    for c in cats:
        c["pct"] = (round(float(c["t"]) / float(cat_max) * 100)
                    if cat_max else 0)

    return render(request, "rms/expenses.html", {
        "form": form,
        "expenses": filtered[:100],
        "month": month,
        "this_month": today.strftime("%Y-%m"),
        "last_month": (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m"),
        "count": filtered.count(),
        "sum_today": total(qs.filter(date=today)),
        "sum_month": total(qs.filter(date__year=today.year,
                                     date__month=today.month)),
        "sum_all": total(qs),
        "sum_filtered": total(filtered),
        "by_category": cats,
        "categories": qs.values_list("category", flat=True).distinct()
                               .order_by("category"),
    })


@role_required("Manager", "Admin")
def reservations(request):
    """Bookings: add / edit / delete + seat / cancel / no-show actions.

    POST action= add (default) | update | seat | cancel | no_show | delete
    GET  ?edit=<id> pre-fills the form.
    Any change re-syncs the table's AVAILABLE/RESERVED status for today
    (services.sync_reservation_table). Seating opens a table session.
    """
    edit_res = None
    form = None

    if request.method == "POST":
        action = request.POST.get("action") or "add"

        if action in ("seat", "cancel", "no_show", "delete"):
            res = get_object_or_404(Reservation,
                                    pk=request.POST.get("reservation_id"))
            table = res.table
            who = f"{res.name} · Table {table.number}"

            if action == "delete":
                res.delete()
                services.sync_reservation_table(table)
                services.log(request.user, "RESERVATION",
                             f"Booking for {who} deleted")
                messages.success(request, f"Booking for {who} deleted.")
                return redirect("reservations")

            if res.status != Reservation.Status.BOOKED:
                messages.error(
                    request,
                    f"{who} is already {res.get_status_display().lower()} — "
                    "only a booked reservation can be changed.")
                return redirect("reservations")

            if action == "seat":
                if res.date_time.date() > timezone.localdate():
                    messages.error(
                        request,
                        f"{who} is booked for "
                        f"{timezone.localtime(res.date_time):%d %b} — "
                        "you can seat them when they arrive.")
                    return redirect("reservations")
                res.status = Reservation.Status.SEATED
                res.save(update_fields=["status"])
                services.start_session(table)  # table -> OCCUPIED, open session
                services.log(request.user, "RESERVATION",
                             f"{who} seated — session opened")
                messages.success(
                    request,
                    f"{who} seated — table session opened. Guests can scan "
                    "the QR to order.")
                return redirect("reservations")

            res.status = (Reservation.Status.CANCELLED if action == "cancel"
                          else Reservation.Status.NO_SHOW)
            res.save(update_fields=["status"])
            services.sync_reservation_table(table)
            verb = "cancelled" if action == "cancel" else "marked no-show"
            services.log(request.user, "RESERVATION", f"{who} {verb}")
            messages.success(request, f"{who} {verb}.")
            return redirect("reservations")

        if action == "update":
            edit_res = get_object_or_404(Reservation,
                                         pk=request.POST.get("reservation_id"))
            old_table = edit_res.table
            form = ReservationForm(request.POST, instance=edit_res)
            if form.is_valid():
                res = form.save()
                services.sync_reservation_table(old_table)
                if res.table_id != old_table.pk:
                    services.sync_reservation_table(res.table)
                services.log(request.user, "RESERVATION",
                             f"Booking for {res.name} updated "
                             f"({', '.join(form.changed_data) or 'details'})")
                messages.success(request, f"Booking for {res.name} updated.")
                return redirect("reservations")

        else:  # add
            form = ReservationForm(request.POST)
            if form.is_valid():
                res = form.save()
                services.sync_reservation_table(res.table)
                services.log(request.user, "RESERVATION",
                             f"Table {res.table.number} booked for {res.name} "
                             f"({timezone.localtime(res.date_time):%d %b, %I:%M %p})")
                messages.success(
                    request,
                    f"Table {res.table.number} booked for {res.name} on "
                    f"{timezone.localtime(res.date_time):%d %b, %I:%M %p}.")
                return redirect("reservations")

    if form is None:
        if request.method == "GET" and request.GET.get("edit"):
            edit_res = get_object_or_404(Reservation,
                                         pk=request.GET.get("edit"))
        form = ReservationForm(instance=edit_res)

    now = timezone.now()
    active = Reservation.objects.filter(
        status__in=[Reservation.Status.BOOKED, Reservation.Status.SEATED],
        date_time__date__gte=timezone.localdate(),
    )
    return render(request, "rms/reservations.html", {
        "form": form, "edit_res": edit_res, "now": now,
        "upcoming": active.select_related("table").order_by("date_time"),
        "history": (Reservation.objects
                    .exclude(pk__in=active.values("pk"))
                    .select_related("table").order_by("-date_time")[:50]),
    })


@role_required("Manager", "Admin")
def audit_log(request):
    """Activity log: filter by action / user / date range / text, paginated.

    GET params: action, user, q, from, to, page, export=csv
    """
    logs = AuditLog.objects.select_related("user").order_by("-created_at")

    f_action = request.GET.get("action", "")
    if f_action in dict(AuditLog.ACTION_CHOICES):
        logs = logs.filter(action=f_action)
    else:
        f_action = ""

    f_user = request.GET.get("user", "")
    if f_user.isdigit() and logs.filter(user_id=f_user).exists():
        logs = logs.filter(user_id=f_user)
    else:
        f_user = ""

    q = (request.GET.get("q") or "").strip()
    if q:
        logs = logs.filter(Q(detail__icontains=q) | Q(user__username__icontains=q))

    fmt = "%Y-%m-%d"
    f_from = request.GET.get("from", "")
    f_to = request.GET.get("to", "")
    try:
        if f_from:
            logs = logs.filter(created_at__date__gte=datetime.strptime(f_from, fmt).date())
        if f_to:
            logs = logs.filter(created_at__date__lte=datetime.strptime(f_to, fmt).date())
    except ValueError:
        f_from = f_to = ""

    if request.GET.get("export") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="activity_log.csv"'
        w = csv.writer(resp)
        w.writerow(["When", "User", "Action", "Detail"])
        for l in logs:
            w.writerow([timezone.localtime(l.created_at).strftime("%Y-%m-%d %H:%M:%S"),
                        _csv_safe(l.user.username if l.user else ""),
                        _csv_safe(l.get_action_display()),
                        _csv_safe(l.detail)])
        return resp

    paginator = Paginator(logs, 50)
    page = paginator.get_page(request.GET.get("page"))

    params = request.GET.copy()
    params.pop("page", None)
    base_qs = params.urlencode()

    users = (User.objects.filter(auditlog__isnull=False).distinct()
             .order_by("username"))
    action_counts = dict(
        AuditLog.objects.values_list("action").annotate(n=Count("id")))
    action_choices = [(val, lbl, action_counts.get(val, 0))
                      for val, lbl in AuditLog.ACTION_CHOICES]

    return render(request, "rms/audit.html", {
        "page_obj": page, "logs": page.object_list, "base_qs": base_qs,
        "f_action": f_action, "f_user": f_user, "q": q,
        "f_from": f_from, "f_to": f_to,
        "action_choices": action_choices,
        "users": users,
        "total": paginator.count,
    })


# ---------------------------------------------------------------- reports
@role_required("Manager", "Admin")
def reports(request):
    today = timezone.localdate()
    fmt = "%Y-%m-%d"
    try:
        start = datetime.strptime(request.GET.get("from", str(today)), fmt).date()
        end = datetime.strptime(request.GET.get("to", str(today)), fmt).date()
    except ValueError:
        start = end = today
    bills = Bill.objects.filter(status=Bill.Status.PAID, paid_at__date__range=(start, end))
    sales = bills.aggregate(total=Sum("grand_total"), count=Count("id"))
    # Item/category aggregates count only non-cancelled orders on paid sessions.
    # Revenue uses the stored line totals (unit_price snapshot x qty).
    paid_session_ids = bills.values_list("session_id", flat=True)
    item_rows, cat_rows = {}, {}
    for order in Order.objects.filter(session_id__in=paid_session_ids).exclude(status=Order.Status.CANCELLED).prefetch_related("items__menu_item__category"):
        for it in order.items.all():
            r = item_rows.setdefault(it.menu_item.name, {"qty": 0, "revenue": Decimal("0")})
            r["qty"] += it.quantity
            r["revenue"] += it.line_total
            c = cat_rows.setdefault(it.menu_item.category.name, {"qty": 0, "revenue": Decimal("0")})
            c["qty"] += it.quantity
            c["revenue"] += it.line_total
    cashier_rows = (Payment.objects.filter(bill__in=bills)
                    .values("received_by__username")
                    .annotate(total=Sum("amount"), count=Count("id")))
    method_rows = (Payment.objects.filter(bill__in=bills)
                   .values("method").annotate(total=Sum("amount")))
    expense_total = Expense.objects.filter(date__range=(start, end)).aggregate(s=Sum("amount"))["s"] or Decimal("0")
    sales_total = sales["total"] or Decimal("0")
    opening = Decimal(request.GET.get("opening_cash") or "0")
    cash_sales = sum((p["total"] for p in method_rows if p["method"] == "CASH"), Decimal("0"))
    ctx = {
        "start": start, "end": end, "sales_total": sales_total,
        "bill_count": sales["count"],
        "avg_bill": (sales_total / sales["count"]) if sales["count"] else Decimal("0"),
        "item_rows": sorted(item_rows.items(), key=lambda kv: -kv[1]["revenue"]),
        "cat_rows": sorted(cat_rows.items(), key=lambda kv: -kv[1]["revenue"]),
        "cashier_rows": cashier_rows, "method_rows": method_rows,
        "expense_total": expense_total, "profit": sales_total - expense_total,
        "drawer_expected": opening + cash_sales - expense_total,
        "opening": opening,
    }
    fmt_out = request.GET.get("export")
    if fmt_out == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="sales_{start}_{end}.csv"'
        w = csv.writer(resp)
        w.writerow(["Item", "Qty", "Revenue"])
        for name, r in ctx["item_rows"]:
            w.writerow([_csv_safe(name), r["qty"], r["revenue"]])
        w.writerow([])
        w.writerow(["Total sales", sales_total, "Expenses", expense_total, "Profit", ctx["profit"]])
        return resp
    if fmt_out == "pdf":
        return _sales_pdf(start, end, ctx, sales, sales_total,
                          expense_total, cash_sales)
    return render(request, "rms/reports.html", ctx)


def _sales_pdf(start, end, ctx, sales, sales_total, expense_total, cash_sales):
    """Branded A4 sales report: logo, KPIs, tables, cash drawer."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (Image as RLImage, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)

    # Font with Latin + Bengali + taka sign.
    try:
        pdfmetrics.registerFont(TTFont("Swad", r"C:\Windows\Fonts\Nirmala.ttc",
                                       subfontIndex=0))
        FONT = "Swad"
    except Exception:
        FONT = "Helvetica"

    EMERALD = colors.HexColor("#065f46")
    GOLD = colors.HexColor("#d97706")
    LIGHT = colors.HexColor("#f0fdf4")
    GREY = colors.HexColor("#6b7280")

    def money(v):
        return f"৳ {Decimal(v):,.2f}"

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm,
                            rightMargin=16 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm,
                            title=f"Sales Report {start} to {end}",
                            author=ctx.get("restaurant", "Swad Ghar"))
    styles = getSampleStyleSheet()
    st_h1 = ParagraphStyle("h1", parent=styles["Title"], fontName=FONT,
                           fontSize=17, textColor=EMERALD, spaceAfter=2,
                           alignment=TA_CENTER)
    st_sub = ParagraphStyle("sub", fontName=FONT, fontSize=9.5,
                            textColor=GREY, alignment=TA_CENTER, spaceAfter=2)
    st_h2 = ParagraphStyle("h2", fontName=FONT, fontSize=12,
                           textColor=EMERALD, spaceBefore=10, spaceAfter=5)
    st_cell = ParagraphStyle("cell", fontName=FONT, fontSize=9.5)
    st_cell_r = ParagraphStyle("cellr", fontName=FONT, fontSize=9.5,
                               alignment=TA_RIGHT)
    st_note = ParagraphStyle("note", fontName=FONT, fontSize=8.5,
                             textColor=GREY, spaceBefore=8)

    logo = os.path.join(settings.BASE_DIR, "rms", "static", "rms", "logo.png")
    story = []
    if os.path.exists(logo):
        img = RLImage(logo, width=52, height=52)
        head = Table([[img, [
            Paragraph("Swad Ghar", st_h1),
            Paragraph("Sales Report", st_sub),
            Paragraph(f"Period: {start} → {end}", st_sub),
        ]]], colWidths=[60, None])
        head.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (1, 0), (1, 0), "LEFT"),
            ("LEFTPADDING", (1, 0), (1, 0), 8),
        ]))
        story.append(head)
    else:
        story.append(Paragraph("Swad Ghar — Sales Report", st_h1))
        story.append(Paragraph(f"Period: {start} → {end}", st_sub))
    story.append(Spacer(1, 6))

    def section(title, rows, right_cols=()):
        story.append(Paragraph(title, st_h2))
        if not rows:
            story.append(Paragraph("— none in this period —", st_note))
            return
        t = Table(rows, colWidths=[doc.width * w for w in _widths(len(rows[0]))],
                  repeatRows=1)
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), EMERALD),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, -1), FONT),
            ("FONTSIZE", (0, 0), (-1, -1), 9.5),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1),
             [colors.white, LIGHT]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d1fae5")),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ] + [("ALIGN", (c, 0), (c, -1), "RIGHT") for c in right_cols]))
        story.append(t)

    def _widths(n):
        return ([0.42, 0.16, 0.20, 0.22] if n == 4 else
                [0.5, 0.25, 0.25] if n == 3 else
                [0.5, 0.5])

    # --- summary ---
    profit = ctx["profit"]
    summary = [
        ["Metric", "Value"],
        ["Total Sales", money(sales_total)],
        ["Bills paid", f"{sales['count']}  (avg {money(ctx['avg_bill'])})"],
        ["Expenses", money(expense_total)],
        ["Profit" if profit >= 0 else "Loss", money(profit)],
        ["Cash drawer expected",
         money(ctx["opening"] + cash_sales - expense_total)],
    ]
    section("Summary", summary, right_cols=(1,))

    # --- items ---
    item_rows = [["#", "Item", "Qty", "Revenue"]]
    for i, (name, r) in enumerate(ctx["item_rows"], 1):
        item_rows.append([str(i), name, str(r["qty"]), money(r["revenue"])])
    section("Item-wise", item_rows, right_cols=(2, 3))

    # --- category ---
    cat_rows = [["Category", "Qty", "Revenue"]]
    for name, r in ctx["cat_rows"]:
        cat_rows.append([name, str(r["qty"]), money(r["revenue"])])
    section("Category-wise", cat_rows, right_cols=(1, 2))

    # --- payments ---
    pay_rows = [["Method", "Total"]]
    for r in ctx["method_rows"]:
        pay_rows.append([r["method"], money(r["total"])])
    section("Payment methods", pay_rows, right_cols=(1,))

    # --- cashier ---
    cash_rows = [["Cashier", "Payments", "Total"]]
    for r in ctx["cashier_rows"]:
        cash_rows.append([str(r["received_by__username"]), str(r["count"]),
                          money(r["total"])])
    section("Cashier-wise", cash_rows, right_cols=(1, 2))

    story.append(Paragraph(
        "Reports count only Paid bills and non-cancelled orders.", st_note))
    story.append(Paragraph(
        f"Generated {timezone.localtime():%d %b %Y %H:%M} · Swad Ghar RMS",
        st_note))

    doc.build(story)
    buf.seek(0)
    resp = HttpResponse(buf.read(), content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="sales_{start}_{end}.pdf"'
    return resp
