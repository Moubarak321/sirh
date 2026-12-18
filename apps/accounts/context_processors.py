from . import rbac


def rbac_context(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"rbac_modules": set()}
    return {"rbac_modules": rbac.visible_modules(user)}
