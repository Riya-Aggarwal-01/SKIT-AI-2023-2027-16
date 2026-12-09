"""Profile page, edit profile, and profile photos (stored in the database)."""
import io

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from PIL import Image, ImageOps

from .forms import ProfileForm
from .models import UserProfile
from .utils import get_active_role_id, get_user_roles

PHOTO_SIZE = 400


def get_profile(user):
    profile, _ = UserProfile.objects.get_or_create(user=user)
    return profile


def _square_jpeg(uploaded):
    """Fix rotation, centre-crop to a square and shrink to 400x400 JPEG."""
    img = Image.open(uploaded)
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    else:
        img = img.convert("RGB")
    w, h = img.size
    side = min(w, h)
    img = img.crop(((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side))
    img = img.resize((PHOTO_SIZE, PHOTO_SIZE), Image.LANCZOS) if side > PHOTO_SIZE else img
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88, optimize=True)
    return out.getvalue()


@login_required
def profile_view(request):
    user = request.user
    profile = get_profile(user)
    roles = get_user_roles(user.id)
    active = get_active_role_id(request)
    role_name = next((r["role_name"] for r in roles if r["role_id"] == active), "Not Assigned")
    return render(request, "profile.html", {
        "profile_user": user,
        "profile": profile,
        "role": role_name,
        "all_roles": ", ".join(r["role_name"] for r in roles) or "Not Assigned",
    })


@login_required
def profile_edit(request):
    user = request.user
    profile = get_profile(user)
    if request.method == "POST":
        form = ProfileForm(request.POST, request.FILES, instance=profile)
        if form.is_valid():
            profile = form.save(commit=False)
            upload = form.cleaned_data.get("photo_upload")
            if upload:
                try:
                    profile.photo = _square_jpeg(upload)
                    profile.photo_content_type = "image/jpeg"
                except Exception:
                    form.add_error("photo_upload", "This image could not be read. Please choose a JPG or PNG photo.")
            elif form.cleaned_data.get("remove_photo"):
                profile.photo = None
                profile.photo_content_type = ""
            if not form.errors:
                profile.updated_at = timezone.now()
                profile.save()
                user.first_name = form.cleaned_data["first_name"].strip()
                user.last_name = form.cleaned_data.get("last_name", "").strip()
                user.save(update_fields=["first_name", "last_name"])
                messages.success(request, "Your profile has been updated.")
                return redirect("profile")
    else:
        form = ProfileForm(instance=profile, initial={"first_name": user.first_name, "last_name": user.last_name})
    return render(request, "profile_edit.html", {"form": form, "profile": profile})


@login_required
def profile_photo(request, user_id):
    """Serve a user's profile photo from the database."""
    profile = UserProfile.objects.filter(user_id=user_id).only("photo", "photo_content_type", "updated_at").first()
    if not profile or not profile.has_photo or not profile.photo:
        raise Http404("No photo")
    response = HttpResponse(bytes(profile.photo), content_type=profile.photo_content_type or "image/jpeg")
    response["Cache-Control"] = "private, max-age=300"
    return response
