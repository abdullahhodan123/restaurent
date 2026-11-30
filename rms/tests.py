"""Billing logic, status transitions, idempotency and role checks.

Run: python manage.py test
These are the tests a senior reviewer should run first -- they pin the
money maths, which must never depend on the browser.
"""
import json
from decimal import Decimal

from django.contrib.auth.models import Group, User
from django.test import Client, TestCase
from django.urls import reverse

from . import services
from .models import Bill, Category, MenuItem, Order, Table, TableSession


class BillingTests(TestCase):
    def setUp(self):
        cat = Category.objects.create(name="Main")
        self.item = MenuItem.objects.create(category=cat, name="Biryani", price="280.00")
        self.item2 = MenuItem.objects.create(category=cat, name="Lassi", price="90.00", is_veg=True)
        self.table = Table.objects.create(number=1)
        self.session, _ = services.start_session(self.table)
        self.cashier = User.objects.create_user("cashier", password="x")
        self.cashier.groups.add(Group.objects.create(name="Cashier"))

    def _order(self):
        order, _ = services.create_order(
            self.session, [{"menu_item_id": self.item.id, "quantity": 2},
                           {"menu_item_id": self.item2.id, "quantity": 1}])
        return order

    def test_calculate_bill_vat_service_and_discount(self):
        self._order()  # subtotal 2*280 + 90 = 650
        t = services.calculate_bill(self.session, Decimal("50"))
        self.assertEqual(t["subtotal"], Decimal("650.00"))
        self.assertEqual(t["vat"], Decimal("30.00"))        # 5% of 600
        self.assertEqual(t["service_charge"], Decimal("60.00"))  # 10% of 600
        self.assertEqual(t["grand_total"], Decimal("690.00"))

    def test_discount_cannot_exceed_subtotal(self):
        self._order()
        with self.assertRaises(ValueError):
            services.calculate_bill(self.session, Decimal("99999"))

    def test_price_snapshot_survives_menu_price_change(self):
        order = self._order()
        self.item.price = Decimal("999.00")
        self.item.save()
        self.assertEqual(order.subtotal, Decimal("650.00"))

    def test_cancelled_orders_excluded_from_bill(self):
        order = self._order()
        order.status = Order.Status.CANCELLED
        order.save()
        self.assertEqual(services.calculate_bill(self.session)["subtotal"], Decimal("0.00"))

    def test_split_payment_then_close(self):
        self._order()
        bill = services.get_or_create_bill(self.session, self.cashier)
        services.record_payment(bill, "CASH", Decimal("300.00"), self.cashier)
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.PARTIAL)
        services.record_payment(bill, "MFS", bill.due, self.cashier)
        bill.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.PAID)
        self.session.refresh_from_db()
        self.assertFalse(self.session.is_active)

    def test_overpayment_rejected(self):
        self._order()
        bill = services.get_or_create_bill(self.session, self.cashier)
        with self.assertRaises(ValueError):
            services.record_payment(bill, "CASH", bill.grand_total + Decimal("1"), self.cashier)

    def test_idempotent_order_submission(self):
        o1, created1 = services.create_order(
            self.session, [{"menu_item_id": self.item.id, "quantity": 1}],
            idempotency_key="key-123")
        o2, created2 = services.create_order(
            self.session, [{"menu_item_id": self.item.id, "quantity": 1}],
            idempotency_key="key-123")
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(o1.id, o2.id)
        self.assertEqual(Order.objects.count(), 1)

    def test_illegal_status_transition(self):
        order = self._order()
        self.assertFalse(order.can_move_to(Order.Status.SERVED))  # PENDING -> SERVED is illegal
        self.assertTrue(order.can_move_to(Order.Status.PREPARING))

    def test_kitchen_page_requires_kitchen_role(self):
        c = Client()
        c.force_login(self.cashier)
        self.assertEqual(c.get("/kitchen/").status_code, 403)
        self.assertEqual(c.get("/pos/").status_code, 200)

    def test_guest_order_requires_active_session(self):
        c = Client()
        resp = c.post("/order/confirm/", '{"items":[]}', content_type="application/json")
        self.assertEqual(resp.status_code, 400)

    # ---- void / table release --------------------------------------
    def test_void_bill_releases_table_when_kitchen_clear(self):
        order = self._order()
        order.status = Order.Status.SERVED
        order.save()
        bill = services.get_or_create_bill(self.session, self.cashier)
        released = services.void_bill(bill, self.cashier)
        bill.refresh_from_db()
        self.session.refresh_from_db()
        self.table.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.VOID)
        self.assertTrue(released)
        self.assertFalse(self.session.is_active)
        self.assertEqual(self.table.status, Table.Status.AVAILABLE)

    def test_void_blocked_after_payment(self):
        self._order()
        bill = services.get_or_create_bill(self.session, self.cashier)
        services.record_payment(bill, "CASH", Decimal("100.00"), self.cashier)
        with self.assertRaises(ValueError):
            services.void_bill(bill, self.cashier)

    def test_void_keeps_session_while_kitchen_active(self):
        self._order()  # order stays PENDING (kitchen working)
        bill = services.get_or_create_bill(self.session, self.cashier)
        released = services.void_bill(bill, self.cashier)
        bill.refresh_from_db()
        self.session.refresh_from_db()
        self.assertEqual(bill.status, Bill.Status.VOID)
        self.assertFalse(released)
        self.assertTrue(self.session.is_active)

    def test_release_blocked_with_unpaid_bill(self):
        self._order()
        services.get_or_create_bill(self.session, self.cashier)
        with self.assertRaises(ValueError):
            services.release_session(self.session, self.cashier)

    def test_release_blocked_with_unbilled_orders(self):
        self._order()  # orders exist, no bill yet
        with self.assertRaises(ValueError):
            services.release_session(self.session, self.cashier)

    def test_release_frees_empty_session(self):
        services.release_session(self.session, self.cashier)
        self.session.refresh_from_db()
        self.table.refresh_from_db()
        self.assertFalse(self.session.is_active)
        self.assertEqual(self.table.status, Table.Status.AVAILABLE)

    def test_release_endpoint_requires_post_and_role(self):
        c = Client()
        c.force_login(self.cashier)
        self.assertEqual(c.get(f"/pos/release/{self.session.id}/").status_code, 405)
        resp = c.post(f"/pos/release/{self.session.id}/")
        self.assertEqual(resp.status_code, 302)
        self.session.refresh_from_db()
        self.assertFalse(self.session.is_active)

    # ---- per-item receive / cancel (kitchen board) ------------------
    def test_item_cancel_drops_from_subtotal_and_bill(self):
        order = self._order()  # 2 biryani + 1 lassi = 650
        lassi = order.items.get(menu_item=self.item2)
        services.set_item_status(order, lassi, "cancel", self.cashier)
        lassi.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(lassi.status, "CANCELLED")
        self.assertEqual(lassi.line_total, Decimal("0"))
        self.assertEqual(order.subtotal, Decimal("560.00"))  # 2 * 280
        self.assertEqual(services.calculate_bill(self.session)["subtotal"],
                         Decimal("560.00"))
        self.assertEqual(order.status, Order.Status.PENDING)  # others remain

    def test_item_cancel_updates_open_bill_totals(self):
        order = self._order()
        bill = services.get_or_create_bill(self.session, self.cashier)
        self.assertEqual(bill.subtotal, Decimal("650.00"))
        lassi = order.items.get(menu_item=self.item2)
        services.set_item_status(order, lassi, "cancel", self.cashier)
        bill.refresh_from_db()
        self.assertEqual(bill.subtotal, Decimal("560.00"))
        self.assertEqual(bill.status, Bill.Status.OPEN)

    def test_all_items_cancelled_cancels_order(self):
        order = self._order()
        for it in order.items.all():
            services.set_item_status(order, it, "cancel", self.cashier)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)

    def test_receive_all_items_auto_serves_from_ready(self):
        order = self._order()
        order.status = Order.Status.READY
        order.save()
        for it in order.items.all():
            services.set_item_status(order, it, "receive", self.cashier)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.SERVED)
        self.assertTrue(all(i.status == "RECEIVED" for i in order.items.all()))

    def test_item_actions_blocked_after_served(self):
        order = self._order()
        order.status = Order.Status.SERVED
        order.save()
        it = order.items.first()
        with self.assertRaises(ValueError):
            services.set_item_status(order, it, "receive", self.cashier)
        with self.assertRaises(ValueError):
            services.set_item_status(order, it, "cancel", self.cashier)

    def test_item_cancel_blocked_after_payment(self):
        order = self._order()
        bill = services.get_or_create_bill(self.session, self.cashier)
        services.record_payment(bill, "CASH", Decimal("50.00"), self.cashier)
        it = order.items.first()
        with self.assertRaises(ValueError):
            services.set_item_status(order, it, "cancel", self.cashier)

    def test_kitchen_cancel_whole_order_endpoint(self):
        from django.contrib.auth.models import Group as G
        chef = User.objects.create_user("chef1", password="x")
        chef.groups.add(G.objects.create(name="Kitchen"))
        order = self._order()
        c = Client()
        c.force_login(chef)
        resp = c.post(f"/kitchen/order/{order.id}/status/", {"status": "CANCELLED"})
        self.assertEqual(resp.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)

    def test_kitchen_item_endpoint_moves_item(self):
        from django.contrib.auth.models import Group as G
        chef = User.objects.create_user("chef2", password="x")
        chef.groups.add(G.objects.create(name="Kitchen"))
        order = self._order()
        it = order.items.first()
        c = Client()
        c.force_login(chef)
        resp = c.post(f"/kitchen/order/{order.id}/item/{it.id}/",
                      {"action": "receive"})
        self.assertEqual(resp.status_code, 302)
        it.refresh_from_db()
        self.assertEqual(it.status, "RECEIVED")

    def test_kitchen_endpoints_return_json_for_ajax(self):
        from django.contrib.auth.models import Group as G
        chef = User.objects.create_user("chef3", password="x")
        chef.groups.add(G.objects.create(name="Kitchen"))
        order = self._order()
        c = Client()
        c.force_login(chef)
        hdr = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
        # illegal transition -> ok:false as JSON (no redirect, no message cookie)
        resp = c.post(f"/kitchen/order/{order.id}/status/",
                      {"status": "SERVED"}, **hdr)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.json()["ok"])
        # legal transition -> ok:true
        resp = c.post(f"/kitchen/order/{order.id}/status/",
                      {"status": "PREPARING"}, **hdr)
        self.assertEqual(resp.json()["ok"], True)
        # item action over ajax
        it = order.items.first()
        resp = c.post(f"/kitchen/order/{order.id}/item/{it.id}/",
                      {"action": "receive"}, **hdr)
        self.assertEqual(resp.json()["ok"], True)

    def test_kitchen_page_and_api_send_no_store(self):
        from django.contrib.auth.models import Group as G
        chef = User.objects.create_user("chef4", password="x")
        chef.groups.add(G.objects.create(name="Kitchen"))
        c = Client()
        c.force_login(chef)
        page = c.get("/kitchen/")
        self.assertEqual(page["Cache-Control"], "no-store")
        api = c.get("/api/kitchen/orders/")
        self.assertEqual(api["Cache-Control"], "no-store")

    def test_status_saves_bump_updated_at_for_polling_board(self):
        """save(update_fields=[...]) skips auto_now — updated_at must be
        listed explicitly or the since-based poll never sees the change."""
        from datetime import timedelta
        from django.utils import timezone
        chef = User.objects.create_user("chef5", password="x")
        chef.groups.add(Group.objects.create(name="Kitchen"))
        order = self._order()
        Order.objects.filter(pk=order.pk).update(
            updated_at=timezone.now() - timedelta(minutes=30))
        order.refresh_from_db()
        old = order.updated_at
        c = Client()
        c.force_login(chef)
        hdr = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}

        # Start: PENDING -> PREPARING must reach the board without reload
        resp = c.post(f"/kitchen/order/{order.id}/status/",
                      {"status": "PREPARING"}, **hdr)
        self.assertEqual(resp.json()["ok"], True)
        order.refresh_from_db()
        self.assertGreater(order.updated_at, old)
        got = {o["id"]: o for o in
               c.get(f"/api/kitchen/orders/?since={old.isoformat()}")
                .json()["orders"]}
        self.assertEqual(got[order.id]["status"], "PREPARING")

        # Cancel: API must send the cancelled copy so the card drops live
        resp = c.post(f"/kitchen/order/{order.id}/status/",
                      {"status": "CANCELLED"}, **hdr)
        self.assertEqual(resp.json()["ok"], True)
        order.refresh_from_db()
        self.assertGreater(order.updated_at, old)
        got = {o["id"]: o for o in
               c.get(f"/api/kitchen/orders/?since={old.isoformat()}")
                .json()["orders"]}
        self.assertEqual(got[order.id]["status"], "CANCELLED")

        # Waiter serve bumps too (POS live orders poll the same way)
        waiter = User.objects.create_user("waiter5", password="x")
        waiter.groups.add(Group.objects.create(name="Waiter"))
        order2 = self._order()
        Order.objects.filter(pk=order2.pk).update(
            status=Order.Status.READY,
            updated_at=timezone.now() - timedelta(minutes=30))
        order2.refresh_from_db()
        old2 = order2.updated_at
        c2 = Client()
        c2.force_login(waiter)
        c2.post(f"/waiter/order/{order2.id}/serve/")
        order2.refresh_from_db()
        self.assertEqual(order2.status, Order.Status.SERVED)
        self.assertGreater(order2.updated_at, old2)


class SwadGharRolesTests(TestCase):
    """Chef / Manager / Cashier login-logout, QR guest flow with the
    table number carried through, bKash/Nagad payments, and the
    Manager dashboard figures (sales, orders, active tables, bazaar, net)."""

    def setUp(self):
        cat = Category.objects.create(name="Main")
        self.item = MenuItem.objects.create(category=cat, name="Chicken Biryani", price="280.00")
        self.item2 = MenuItem.objects.create(category=cat, name="Lassi", price="90.00", is_veg=True)
        self.table = Table.objects.create(number=1)
        self.table2 = Table.objects.create(number=2)
        self.manager = User.objects.create_user("manager", password="demo1234")
        self.manager.groups.add(Group.objects.create(name="Manager"))
        self.chef = User.objects.create_user("chef", password="demo1234")
        self.chef.groups.add(Group.objects.create(name="Kitchen"))
        self.cashier = User.objects.create_user("cashier", password="demo1234")
        self.cashier.groups.add(Group.objects.create(name="Cashier"))

    def test_login_logout_each_staff_role(self):
        for username, home in [("manager", "/dashboard/"), ("chef", "/kitchen/"), ("cashier", "/pos/")]:
            c = Client()
            self.assertTrue(c.login(username=username, password="demo1234"))
            self.assertEqual(c.get(home).status_code, 200)
            c.post("/logout/")
            # Logged out: staff home redirects to login.
            self.assertEqual(c.get(home).status_code, 302)
            self.assertIn("/login/", c.get(home)["Location"])

    def test_role_boundaries(self):
        c = Client(); c.force_login(self.chef)
        self.assertEqual(c.get("/pos/").status_code, 403)
        # Non-managers are bounced from the dashboard to their own home.
        self.assertEqual(c.get("/dashboard/").status_code, 302)
        self.assertEqual(c.get("/dashboard/")["Location"], "/kitchen/")
        c2 = Client(); c2.force_login(self.cashier)
        self.assertEqual(c2.get("/kitchen/").status_code, 403)
        self.assertEqual(c2.get("/dashboard/")["Location"], "/pos/")

    def test_qr_scan_opens_menu_and_order_carries_table_number(self):
        c = Client()
        resp = c.get(f"/t/{self.table.qr_token}/")
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], "/menu/")
        resp = c.get("/menu/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Table 1")
        session = TableSession.objects.get(table=self.table, is_active=True)
        resp = c.post("/order/confirm/", json.dumps({
            "items": [{"menu_item_id": self.item.id, "quantity": 2},
                      {"menu_item_id": self.item2.id, "quantity": 1}],
            "idempotency_key": "swad-test-1"}), content_type="application/json")
        self.assertEqual(resp.status_code, 200)
        order = Order.objects.get(order_no=resp.json()["order_no"])
        self.assertEqual(order.session.table.number, 1)
        self.assertEqual(order.session, session)
        # Order is visible to the chef (kitchen API) with its table number.
        ck = Client(); ck.force_login(self.chef)
        api = ck.get("/api/kitchen/orders/")
        self.assertEqual(api.status_code, 200)
        self.assertEqual(api.json()["orders"][0]["table"], 1)
        # And the printable token shows the table number.
        self.assertContains(c.get(f"/order/{order.order_no}/token/"), "Table 1")

    def test_bkash_and_nagad_payments_close_bill(self):
        session, _ = services.start_session(self.table)
        order, _ = services.create_order(session, [
            {"menu_item_id": self.item.id, "quantity": 2},
            {"menu_item_id": self.item2.id, "quantity": 1}])
        bill = services.get_or_create_bill(session, self.cashier)  # 650 + 32.50 VAT + 65 service = 747.50
        self.assertEqual(bill.grand_total, Decimal("747.50"))
        services.record_payment(bill, "BKASH", Decimal("300.00"), self.cashier)
        bill.refresh_from_db(); self.assertEqual(bill.status, Bill.Status.PARTIAL)
        services.record_payment(bill, "NAGAD", bill.due, self.cashier)
        bill.refresh_from_db(); self.assertEqual(bill.status, Bill.Status.PAID)

    def test_manager_dashboard_figures(self):
        from .models import Expense
        session, _ = services.start_session(self.table)
        services.create_order(session, [{"menu_item_id": self.item.id, "quantity": 2}])
        bill = services.get_or_create_bill(session, self.cashier)
        services.record_payment(bill, "CASH", bill.grand_total, self.cashier)
        Expense.objects.create(title="Bazaar / বাজার", amount="500.00")
        c = Client(); c.force_login(self.manager)
        resp = c.get("/dashboard/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["today_sales"], bill.grand_total)
        self.assertEqual(resp.context["today_orders"], 1)
        self.assertEqual(resp.context["open_sessions"], 0)  # paid -> table freed
        self.assertEqual(resp.context["total_tables"], 2)
        self.assertEqual(resp.context["today_bazaar"], Decimal("500.00"))
        self.assertEqual(resp.context["today_net"], bill.grand_total - Decimal("500.00"))
        self.assertEqual(len(resp.context["week_sales"]), 7)
        self.assertContains(resp, "Table 1")
        self.assertContains(resp, "Table 2")


class StaffManageTests(TestCase):
    """Manager adds / blocks / re-roles / removes staff from /manage/staff/."""

    def setUp(self):
        for name in ("Manager", "Kitchen", "Waiter", "Cashier", "Admin"):
            Group.objects.create(name=name)
        self.manager = User.objects.create_user("manager", password="demo1234")
        self.manager.groups.add(Group.objects.get(name="Manager"))
        self.chef = User.objects.create_user("chef", password="demo1234")
        self.chef.groups.add(Group.objects.get(name="Kitchen"))
        self.boss = User.objects.create_superuser("boss", password="bosssecret")

    def _post(self, user, payload):
        c = Client()
        c.force_login(user)
        return c.post("/manage/staff/", payload)

    def test_staff_page_requires_manager(self):
        c = Client()
        c.force_login(self.chef)
        self.assertEqual(c.get("/manage/staff/").status_code, 403)

    def test_manager_sees_team_and_add_form(self):
        c = Client()
        c.force_login(self.manager)
        resp = c.get("/manage/staff/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Add staff")
        self.assertContains(resp, "chef")

    def test_add_staff_with_role_and_password(self):
        self._post(self.manager, {"action": "add", "username": "rahim",
                                  "first_name": "Rahim", "password": "secret123",
                                  "group": "Waiter"})
        u = User.objects.get(username="rahim")
        self.assertTrue(u.check_password("secret123"))
        self.assertEqual(list(u.groups.values_list("name", flat=True)), ["Waiter"])

    def test_add_rejects_duplicate_and_short_password(self):
        self._post(self.manager, {"action": "add", "username": "chef",
                                  "password": "longenough", "group": "Kitchen"})
        self.assertEqual(User.objects.filter(username="chef").count(), 1)
        self._post(self.manager, {"action": "add", "username": "newbie",
                                  "password": "short", "group": "Kitchen"})
        self.assertFalse(User.objects.filter(username="newbie").exists())

    def test_manager_removes_staff_but_not_self(self):
        self._post(self.manager, {"action": "delete", "user_id": self.chef.pk})
        self.assertFalse(User.objects.filter(username="chef").exists())
        self._post(self.manager, {"action": "delete", "user_id": self.manager.pk})
        self.assertTrue(User.objects.filter(username="manager").exists())

    def test_only_superuser_removes_superuser(self):
        self._post(self.manager, {"action": "delete", "user_id": self.boss.pk})
        self.assertTrue(User.objects.filter(username="boss").exists())
        self._post(self.boss, {"action": "delete", "user_id": self.chef.pk})
        self.assertFalse(User.objects.filter(username="chef").exists())

    def test_block_unblock_and_role_change(self):
        self._post(self.manager, {"action": "toggle", "user_id": self.chef.pk})
        self.chef.refresh_from_db()
        self.assertFalse(self.chef.is_active)
        self.assertFalse(Client().login(username="chef", password="demo1234"))
        self._post(self.manager, {"action": "toggle", "user_id": self.chef.pk})
        self.chef.refresh_from_db()
        self.assertTrue(self.chef.is_active)
        self._post(self.manager, {"action": "set_group", "user_id": self.chef.pk,
                                  "group": "Cashier"})
        self.assertEqual(list(self.chef.groups.values_list("name", flat=True)),
                         ["Cashier"])

    def test_manager_cannot_grant_admin_role(self):
        self._post(self.manager, {"action": "add", "username": "sneak",
                                  "password": "secret123", "group": "Admin"})
        self.assertFalse(User.objects.filter(username="sneak").exists())
        self._post(self.manager, {"action": "set_group", "user_id": self.chef.pk,
                                  "group": "Admin"})
        self.assertEqual(list(self.chef.groups.values_list("name", flat=True)),
                         ["Kitchen"])
