"""Seed groups, demo staff, tables and a Bengali/English menu.

Usage: python manage.py seed_demo
Demo logins (CHANGE passwords before any real use):
  manager / demo1234 (Manager), cashier / demo1234 (Cashier),
  chef / demo1234 (Kitchen), kitchen / demo1234 (Kitchen, legacy alias),
  waiter / demo1234, admin / demo1234 (superuser)
Customer needs no login -- scan a table QR code.
Idempotent: re-running it does not duplicate categories, items or tables.
"""
from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand
from django.db import transaction

from rms.models import Category, MenuItem, Table


class Command(BaseCommand):
    help = "Seed demo data"

    @transaction.atomic
    def handle(self, *args, **options):
        groups = {}
        for name in ("Kitchen", "Waiter", "Cashier", "Manager", "Admin"):
            groups[name], _ = Group.objects.get_or_create(name=name)

        users = {
            "manager": ("Manager", False), "cashier": ("Cashier", False),
            "chef": ("Kitchen", False), "kitchen": ("Kitchen", False),
            "waiter": ("Waiter", False),
            "admin": ("Admin", True),
        }
        for username, (group, is_super) in users.items():
            user, created = User.objects.get_or_create(
                username=username, defaults={"is_superuser": is_super, "is_staff": True})
            if created:
                user.set_password("demo1234")
                user.save()
            user.groups.add(groups[group])

        for n in range(1, 21):
            Table.objects.get_or_create(number=n, defaults={"seats": 4})

        # 16 dishes, matching the Swad Ghar Figma menu. Existing prices
        # are unchanged; new dishes are added idempotently by name.
        menu = {
            "Starters / স্টার্টার": [
                ("Chicken Soup", "চিকেন স্যুপ", "180.00", False),
                ("Vegetable Pakora", "সবজি পাকোড়া", "120.00", True),
                ("Thai Soup", "থাই স্যুপ", "220.00", False),
                ("Chicken Wings", "চিকেন উইংস", "260.00", False),
            ],
            "Main Course / মূল খাবার": [
                ("Chicken Biryani", "চিকেন বিরিয়ানি", "280.00", False),
                ("Beef Bhuna", "বিফ ভুনা", "380.00", False),
                ("Kacchi Biryani", "কাচ্চি বিরিয়ানি", "399.00", False),
                ("Morog Polao", "মোরগ পোলাও", "320.00", False),
                ("Beef Kala Bhuna", "বিফ কালা ভুনা", "420.00", False),
                ("Mixed Vegetable Curry", "মিক্সড সবজি", "160.00", True),
                ("Plain Rice", "সাদা ভাত", "60.00", True),
            ],
            "Drinks / পানীয়": [
                ("Lassi", "লাচ্ছি", "90.00", True),
                ("Soft Drink", "সফট ড্রিংক", "50.00", True),
                ("Borhani", "বোরহানি", "70.00", True),
            ],
            "Dessert / মিষ্টান্ন": [
                ("Rasgulla (2 pc)", "রসগোল্লা", "80.00", True),
                ("Firni", "ফিরনি", "100.00", True),
            ],
        }
        for order, (cat_name, items) in enumerate(menu.items()):
            cat, _ = Category.objects.get_or_create(name=cat_name, defaults={"display_order": order})
            for name, name_bn, price, veg in items:
                MenuItem.objects.get_or_create(
                    name=name, defaults={"category": cat, "name_bn": name_bn,
                                         "price": price, "is_veg": veg})
        self.stdout.write(self.style.SUCCESS(
            "Seeded: 20 tables, 4 categories, 16 items, demo users "
            "(manager/cashier/chef/kitchen/waiter/admin, password: demo1234). "
            "Print QR codes at /manage/tables/qr/ (login as manager)."))
