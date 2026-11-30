from django.conf import settings


def restaurant(request):
    user = getattr(request, "user", None)
    groups = []
    if user is not None and getattr(user, "is_authenticated", False):
        groups = list(user.groups.values_list("name", flat=True))
    return {
        "RESTAURANT_NAME": settings.RESTAURANT_NAME,
        "RESTAURANT_NAME_BN": getattr(settings, "RESTAURANT_NAME_BN", "স্বাদঘর"),
        "CURRENCY": settings.CURRENCY,
        "POLL_INTERVAL_MS": settings.POLL_INTERVAL_MS,
        "USER_GROUPS": groups,
    }
