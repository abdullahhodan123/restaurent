import re
from datetime import timedelta

from django import forms
from django.core.validators import MaxLengthValidator, MinValueValidator
from django.utils import timezone

from .models import Category, Expense, MenuItem, Reservation, Table


def _bs(form):
    for field in form.fields.values():
        field.widget.attrs.setdefault("class", "form-control")
    return form


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = ["name", "name_bn", "display_order", "is_active"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        _bs(self)


class MenuItemForm(forms.ModelForm):
    class Meta:
        model = MenuItem
        fields = ["category", "name", "name_bn", "description", "price", "image",
                  "is_available", "is_veg", "prep_time_min"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        _bs(self)
        self.fields["category"].widget.attrs["class"] = "form-select"
        self.fields["is_available"].widget.attrs["class"] = "form-check-input"
        self.fields["is_veg"].widget.attrs["class"] = "form-check-input"
        # model has default=15 but no blank=True → form marks it required
        self.fields["prep_time_min"].required = False
        self.fields["prep_time_min"].widget.attrs["min"] = 1

    def clean_prep_time_min(self):
        return self.cleaned_data.get("prep_time_min") or 15


class TableForm(forms.ModelForm):
    class Meta:
        model = Table
        fields = ["number", "seats", "status"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        _bs(self)
        self.fields["status"].widget.attrs["class"] = "form-select"
        min1 = MinValueValidator(1, message="Must be at least 1.")
        self.fields["number"].validators.append(min1)
        self.fields["seats"].validators.append(min1)
        self.fields["number"].widget.attrs["min"] = 1
        self.fields["seats"].widget.attrs["min"] = 1


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        fields = ["title", "category", "amount", "date"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        _bs(self)


class ReservationForm(forms.ModelForm):
    """Create/edit a booking. Status is NOT a form field — it only changes
    through the seat/cancel/no-show actions in the view.

    Rules enforced here:
      * date in the future (new bookings only — edits may correct history)
      * guests <= table seats
      * no double-booking: another BOOKED/SEATED reservation for the same
        table within ±3 hours (a typical sitting).
    """
    SLOT = timedelta(hours=3)

    class Meta:
        model = Reservation
        fields = ["name", "phone", "table", "date_time", "guests"]
        widgets = {
            "date_time": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        _bs(self)
        self.fields["table"].widget.attrs["class"] = "form-select"
        self.fields["table"].label_from_instance = (
            lambda t: f"Table {t.number} · {t.seats} seats")
        # Let spaces/hyphens through the widget max_length; clean_phone()
        # strips them and the model validator (BD_PHONE) runs afterwards
        # on the normalized 11-digit value. The form field copies the
        # model's MaxLengthValidator(11) at build time — widen that too,
        # or "01712 345678" (12 chars) fails before clean_phone runs.
        self.fields["phone"].max_length = 16
        self.fields["phone"].widget.attrs["maxlength"] = 16
        for v in self.fields["phone"].validators:
            if isinstance(v, MaxLengthValidator):
                v.limit_value = 16
        self.fields["date_time"].input_formats = [
            "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"]
        self.fields["guests"].widget.attrs["min"] = 1
        self.fields["guests"].validators.append(
            MinValueValidator(1, message="At least 1 guest."))
        if not self.instance.pk:
            self.fields["date_time"].widget.attrs["min"] = (
                timezone.localtime().strftime("%Y-%m-%dT%H:%M"))
        elif self.instance.date_time:
            # DB value is UTC-aware; datetime-local needs local naive.
            self.initial["date_time"] = timezone.localtime(
                self.instance.date_time).strftime("%Y-%m-%dT%H:%M")

    def clean_phone(self):
        # Accept "01712 345678" / "01712-345678" — the model validator
        # (BD_PHONE) runs afterwards on the stripped value.
        phone = re.sub(r"[\s\-()]", "", self.cleaned_data["phone"])
        if len(phone) > 11:
            raise forms.ValidationError("Enter a valid 11-digit BD number.")
        return phone

    def clean_date_time(self):
        dt = self.cleaned_data["date_time"]
        if not self.instance.pk and dt < timezone.now():
            raise forms.ValidationError("Pick a future date & time.")
        return dt

    def clean(self):
        cd = super().clean()
        table, guests, dt = cd.get("table"), cd.get("guests"), cd.get("date_time")
        if table and guests and guests > table.seats:
            self.add_error(
                "guests", f"Table {table.number} seats only {table.seats}.")
        if table and dt:
            clash = Reservation.objects.filter(
                table=table, date_time__range=(dt - self.SLOT, dt + self.SLOT),
                status__in=[Reservation.Status.BOOKED, Reservation.Status.SEATED])
            if self.instance.pk:
                clash = clash.exclude(pk=self.instance.pk)
            first = clash.order_by("date_time").first()
            if first:
                self.add_error(
                    "table",
                    f"Table {table.number} already booked for "
                    f"{timezone.localtime(first.date_time):%d %b, %I:%M %p} "
                    "(±3 h window).")
        return cd
