from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path

from rms import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", views.StaffLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),

    # Guest (no login) -- QR entry
    path("t/<uuid:qr_token>/", views.table_entry, name="table_entry"),
    path("table/select/", views.select_table, name="select_table"),
    path("menu/", views.menu, name="menu"),
    path("order/confirm/", views.order_confirm, name="order_confirm"),
    path("order/<str:order_no>/status/", views.order_status_page, name="order_status"),
    path("order/<str:order_no>/token/", views.order_token, name="order_token"),
    path("api/order/<str:order_no>/", views.order_status_api, name="order_status_api"),
    path("call/", views.call_staff, name="call_staff"),

    # Staff
    path("", views.home, name="home"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("kitchen/", views.kitchen, name="kitchen"),
    path("api/kitchen/orders/", views.kitchen_api, name="kitchen_api"),
    path("kitchen/order/<int:order_id>/status/", views.kitchen_status, name="kitchen_status"),
    path("kitchen/order/<int:order_id>/item/<int:item_id>/", views.kitchen_item, name="kitchen_item"),
    path("waiter/", views.waiter, name="waiter"),
    path("waiter/order/<int:order_id>/serve/", views.waiter_serve, name="waiter_serve"),
    path("pos/", views.pos, name="pos"),
    path("api/pos/orders/", views.pos_api, name="pos_api"),
    path("pos/bill/<int:session_id>/", views.pos_bill, name="pos_bill"),
    path("pos/release/<int:session_id>/", views.pos_release, name="pos_release"),
    path("pos/bill/print/<int:bill_id>/", views.bill_print, name="bill_print"),
    path("pos/manual-order/", views.pos_manual_order, name="pos_manual_order"),

    # Manager / Admin
    path("manage/menu/", views.manage_menu, name="manage_menu"),
    path("manage/tables/", views.manage_tables, name="manage_tables"),
    path("manage/tables/qr/", views.qr_sheet, name="qr_sheet"),
    path("manage/tables/<int:table_id>/qr.png", views.qr_image, name="qr_image"),
    path("manage/staff/", views.manage_staff, name="manage_staff"),
    path("manage/expenses/", views.expenses, name="expenses"),
    path("manage/reservations/", views.reservations, name="reservations"),
    path("manage/audit/", views.audit_log, name="audit_log"),
    path("reports/", views.reports, name="reports"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
