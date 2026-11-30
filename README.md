# Swad Ghar / স্বাদঘর — Restaurant Management System (Django + QR Ordering)

Single-restaurant system matching the Swad Ghar Figma design:
emerald/marigold theme, Bengali/English labels throughout.
Guests scan a table QR (no login), order from a mobile-first menu,
and the order appears instantly on the Kitchen display (`/kitchen/`)
and Cashier POS (`/pos/`) via AJAX polling every 4 seconds, with a
sound alert for new orders. The Manager dashboard shows today's
sales, today's orders, active tables out of 20, today's bazaar cost
and net, what's preparing now, a 7-day sales chart, the table floor
grid, and an order filter.

## Roles (4)

| Role | Login | What they do |
|---|---|---|
| Customer / কাস্টমার | **No login** — scan table QR | Menu by table, add items, confirm order, get a printable token |
| Chef / শেফ | `chef` | Kitchen board New → Preparing → Ready → Picked Up, print token |
| Cashier / ক্যাশিয়ার | `cashier` | POS billing: 5% VAT, discount, Cash / bKash / Card / Nagad, printable receipt |
| Manager / ওনার | `manager` | Full dashboard, billing, reports, menu + table management, QR sheet |

Demo passwords: **all `demo1234`** (change before any real use).
Legacy aliases from the first build still work: `kitchen` (Chef),
`waiter`, and superuser `admin` — all `demo1234`.
Login/logout is Django auth (`/login/`, POST `/logout/`); every
staff view checks login + Django Group, and returns 403 for the
wrong role. Customers never see a login screen.

## Quick start — everything inside one virtual environment

```bash
cd ~/workspace/restaurant
python3 -m venv .venv-restaurant        # or reuse the existing one at ~/workspace/.venv-restaurant
source .venv-restaurant/bin/activate     # Windows: .venv-restaurant\Scripts\activate
pip install -r requirements.txt         # pinned: Django==5.2.19, qrcode==8.2, Pillow==13.0.0, reportlab==5.1.0
python manage.py migrate                 # Django default DB: SQLite (db.sqlite3)
python manage.py seed_demo               # 20 tables, 16 dishes, demo staff (idempotent)
python manage.py runserver
```

Then open http://127.0.0.1:8000/

Nothing is installed system-wide: all dependencies live in the venv
above, pinned in `requirements.txt`, so they cannot conflict with
other projects' versions.

## End-to-end demo (2 minutes)

1. Login as manager → **Manage → Tables → Printable QR sheet**, or open a
   table directly: find its token in Manage → Tables, e.g.
   `http://127.0.0.1:8000/t/<qr_token>/`
2. That opens the menu **for that table** (the table number is shown
   on the menu, the order, the token and the kitchen ticket).
   Add items, **View Cart → Confirm** — the order carries the table
   number with it. The guest lands on `/order/<order_no>/status/`
   and can print the token at `/order/<order_no>/token/`.
3. Open `/kitchen/` in another tab (login as `chef`) and `/pos/`
   (login as `cashier`) — the order is already there.
   Chef: New → Preparing → Ready → Picked Up. A kitchen token can be
   printed from each ticket.
4. Cashier: POS → Open Bill → Create Bill (discount optional) →
   Record Payment — Cash, bKash, Card or Nagad, split payments
   allowed → when Due = 0 the session closes, the table frees up,
   and the thermal receipt opens.
5. Manager: `/dashboard/` — today's sales, orders, active tables
   (x/20), today's bazaar and net (sales − bazaar), what's preparing,
   7-day sales chart, table grid, order filter. `/reports/` — filter
   by date, daily / item / category / cashier / drawer-closing /
   profit-loss (sales − expenses), export CSV or PDF.
6. Phone test: run `python manage.py runserver 0.0.0.0:8000` and open
   the QR URL with your machine's LAN IP (e.g.
   `http://192.168.x.x:8000/t/<qr_token>/`) from the phone — a
   `127.0.0.1` address only works on the machine running the server.

## Seeded menu (16 dishes) and tables (20)

Starters: Chicken Soup ৳180, Vegetable Pakora ৳120, Thai Soup ৳220,
Chicken Wings ৳260 · Main: Chicken Biryani ৳280, Beef Bhuna ৳380,
Kacchi Biryani ৳399, Morog Polao ৳320, Beef Kala Bhuna ৳420, Mixed
Vegetable Curry ৳160, Plain Rice ৳60 · Drinks: Lassi ৳90,
Soft Drink ৳50, Borhani ৳70 · Dessert: Rasgulla ৳80, Firni ৳100.
Sales, orders and bazaar start at zero and are computed from real
orders. `seed_demo` is idempotent — re-running it never duplicates
tables, dishes or users.

## Project structure

```
config/                 project settings, root urls
rms/
  models.py             Category, MenuItem, Table, TableSession, Order,
                        OrderItem, Bill, Payment (Cash/bKash/Card/Nagad/MFS),
                        Expense (bazaar), Reservation, StaffCall, AuditLog
  services.py           THE money logic: bill maths (5% VAT, 10% service),
                        atomic order creation, split payments, session close,
                        idempotency
  views.py              guest QR + menu + token, kitchen, POS, manager
                        dashboard (sales/orders/tables/bazaar/net/7-day)
  decorators.py         @role_required(*groups) -- every staff view
  forms.py              manager CRUD forms
  templates/rms/        Swad Ghar theme (emerald/marigold, Bengali/English)
  static/rms/           swad.css + vendored Bootstrap 5.3.3 (no CDN needed)
  management/commands/seed_demo.py
  tests.py              billing, snapshot, transitions, idempotency, roles,
                        QR table flow, bKash/Nagad, dashboard figures
```

## Key design decisions (senior notes)

- **Server-side pricing only.** The browser sends item IDs + quantities.
  `services.create_order` re-reads `MenuItem.price` from the DB and stores
  it as `OrderItem.unit_price`. A later price change never rewrites history.
- **Atomic + idempotent orders.** `transaction.atomic()` for Order +
  OrderItem; the client sends a UUID `idempotency_key`, so a double-click
  or network retry returns the original order instead of duplicating it.
- **One active session per table.** A second scan reuses the open session,
  so two phones at one table share one bill (add-on orders). The table
  number travels with the session: menu → order → kitchen ticket →
  token → bill → receipt → manager dashboard.
- **Reports count only Paid bills and non-cancelled orders.**
- **Roles = Django Groups.** `seed_demo` creates Kitchen / Waiter /
  Cashier / Manager / Admin. Every staff view is `@login_required` +
  `@role_required(...)` and returns 403 for the wrong role. Superusers pass.
- **Audit log.** Cancel, status change, discount, void, payment and session
  close are written to `AuditLog` (`/manage/audit/`).
- **Rate limiting.** Guest order POSTs are capped at 10/minute per session
  (`GUEST_ORDER_RATE_LIMIT` in settings) via the cache.
- **Polling, not WebSockets, in v1.** SQLite + polling is the safe choice
  from the spec; swapping to Django Channels later only changes the two
  polling endpoints and the two templates that call them.
- **Styling is local.** Bootstrap 5.3.3 is vendored in
  `rms/static/rms/` and the Swad Ghar theme is `rms/static/rms/swad.css`,
  so pages render styled even when a CDN is unreachable.
- **SQLite caveat.** Fine for 10–20 tables. For heavier concurrent writes,
  change only `DATABASES` in settings to PostgreSQL — no model changes.

## Production checklist

- `DJANGO_DEBUG=False`, real `DJANGO_SECRET_KEY` from `.env`, HTTPS only,
  `ALLOWED_HOSTS` set, change all demo passwords, back up `db.sqlite3` daily.

## Tests

```bash
python manage.py test
```
# restaurent
