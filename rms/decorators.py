"""Role checks. Every staff view is @login_required + @role_required(...).

Groups are created by `seed_demo` (and by the admin). A superuser passes
every check; Manager is a superset of Cashier/Waiter/Kitchen for viewing
staff screens, but billing write actions still require Cashier/Manager.
"""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied


def role_required(*groups):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(request, *args, **kwargs):
            if request.user.is_superuser:
                return view(request, *args, **kwargs)
            if request.user.groups.filter(name__in=groups).exists():
                return view(request, *args, **kwargs)
            raise PermissionDenied("You do not have this role.")
        return wrapped
    return decorator


STAFF = ("Kitchen", "Waiter", "Cashier", "Manager", "Admin")

# Where each role lands after login (first matching group wins).
ROLE_HOME = {
    "Manager": "dashboard",
    "Admin": "dashboard",
    "Cashier": "pos",
    "Kitchen": "kitchen",
    "Waiter": "waiter",
}


def role_home(user):
    """URL name of the home screen for this user's role."""
    if user.is_superuser:
        return "dashboard"
    groups = set(user.groups.values_list("name", flat=True))
    # Manager/Admin first so a multi-group user still gets the dashboard.
    for name in ("Manager", "Admin", "Cashier", "Kitchen", "Waiter"):
        if name in groups:
            return ROLE_HOME[name]
    return "dashboard"
