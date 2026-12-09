from functools import wraps

from django.contrib.auth.decorators import login_required
from django.db import connection
from django.http import HttpResponseForbidden
from django.shortcuts import redirect

# Session key holding the role the user chose to log in with.
ACTIVE_ROLE_SESSION_KEY = "active_role_id"

# role_id values from the ROLES table
ADMIN, HEAD, FACULTY = 1, 2, 3

# role_id -> URL name of that role's dashboard
ROLE_DASHBOARDS = {1: "admin", 2: "head", 3: "faculty"}


def get_user_roles(user_id):
    """Return every role assigned to the user as a list of dicts
    (role_id, role_name, description), ordered by role_id.

    A role counts if it is in USER_ROLES (the account's base role) or in
    FOLDER_USER_ROLE (roles given from the "Assign Roles" page)."""
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT r.role_id, r.role_name, r.description
            FROM ROLES r
            WHERE r.role_id IN (
                SELECT role_id FROM USER_ROLES WHERE user_id = %s
                UNION
                SELECT role_id FROM FOLDER_USER_ROLE WHERE user_id = %s
            )
            ORDER BY r.role_id
        """, [user_id, user_id])
        rows = cursor.fetchall()
    return [
        {"role_id": row[0], "role_name": row[1], "description": row[2]}
        for row in rows
    ]


def get_user_role_ids(user_id):
    return [role["role_id"] for role in get_user_roles(user_id)]


def get_active_role_id(request):
    """Return the role the logged-in user is currently acting as.

    Uses the role chosen at login (stored in the session) as long as the
    user still holds it. If the user has exactly one role, that role is
    used automatically. Returns None when no role can be determined
    (no roles, or several roles and none chosen yet)."""
    if not request.user.is_authenticated:
        return None

    role_ids = get_user_role_ids(request.user.id)
    active = request.session.get(ACTIVE_ROLE_SESSION_KEY)
    if active in role_ids:
        return active
    if len(role_ids) == 1:
        request.session[ACTIVE_ROLE_SESSION_KEY] = role_ids[0]
        return role_ids[0]
    return None


def get_user_role_id(user_id):
    """Deprecated: returns only the first role. Prefer get_active_role_id(request)."""
    role_ids = get_user_role_ids(user_id)
    return role_ids[0] if role_ids else None


def role_required(*allowed_roles):
    """Allow the view only for logged-in users currently acting as one of
    `allowed_roles`. Checked on the server, so hidden links can't be bypassed
    by typing the URL or posting the form directly."""
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            role = get_active_role_id(request)
            if role is None:
                return redirect("role_redirect")
            if role not in allowed_roles:
                return HttpResponseForbidden("You do not have permission to access this page.")
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def is_admin_or_faculty(request):
    """Return True if the user is currently acting as Admin (1) or Faculty (3)."""
    return get_active_role_id(request) in (1, 3)
