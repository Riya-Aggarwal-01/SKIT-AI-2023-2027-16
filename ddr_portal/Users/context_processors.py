from .utils import get_active_role_id, get_user_role_ids


def role_context(request):
    if not request.user.is_authenticated:
        return {"role_id": None, "has_multiple_roles": False}

    from .models import UserProfile
    user = request.user
    photo = (UserProfile.objects.filter(user=user).exclude(photo_content_type="")
             .values_list("updated_at", flat=True).first())
    return {
        "role_id": get_active_role_id(request),
        "has_multiple_roles": len(get_user_role_ids(user.id)) > 1,
        "display_name": user.get_full_name() or user.username,
        "initials": "".join(p[0] for p in (user.get_full_name() or user.username).split()[:2]).upper(),
        # timestamp makes the browser fetch the new photo right after it changes
        "my_photo_version": photo.strftime("%Y%m%d%H%M%S") if photo else "",
    }
