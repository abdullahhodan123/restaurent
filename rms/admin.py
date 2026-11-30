from django.contrib import admin

from .models import (AuditLog, Bill, Category, Expense, MenuItem, Order,
                     OrderItem, Payment, Reservation, StaffCall, Table, TableSession)


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0


@admin.register(Category, MenuItem, Table, TableSession, Order, Bill, Payment,
                Expense, Reservation, StaffCall, AuditLog)
class _Admin(admin.ModelAdmin):
    pass


admin.site.register(OrderItem)
