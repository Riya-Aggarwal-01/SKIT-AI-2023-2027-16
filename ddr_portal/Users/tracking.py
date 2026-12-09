"""
Submission tracking and manual reminder emails.

A teacher is *expected* to submit a document when the Assign Roles page has
given them the Faculty role on that document (a FOLDER_USER_ROLE row with the
document as `file`). A document counts as *submitted* by that teacher once
they have at least one non-deleted upload for it.
"""
import datetime

from django.conf import settings
from django.contrib.auth.models import User
from django.core.mail import send_mail
from django.db.models import Count, Max, Min
from django.urls import reverse

from .models import Document, DocumentDeadline, FolderUserRole, ReminderLog, Upload


def today():
    return datetime.date.today()


# ---------------------------------------------------------------------------
# Who must submit, who has submitted
# ---------------------------------------------------------------------------

def expected_map(document_ids=None, user=None):
    """{document_id: set(user_id)} of teachers expected to submit each document."""
    qs = FolderUserRole.objects.filter(file__isnull=False, role__role_name__iexact="faculty")
    if document_ids is not None:
        qs = qs.filter(file_id__in=list(document_ids))
    if user is not None:
        qs = qs.filter(user=user)
    result = {}
    for doc_id, user_id in qs.values_list("file_id", "user_id"):
        result.setdefault(doc_id, set()).add(user_id)
    return result


def submission_map(document_ids):
    """{(document_id, user_id): {"first": datetime, "last": datetime, "count": n}}"""
    rows = (Upload.objects.filter(document_id__in=list(document_ids), is_deleted=False)
            .values("document_id", "uploaded_by_id")
            .annotate(first=Min("upload_time"), last=Max("upload_time"), count=Count("id")))
    return {(r["document_id"], r["uploaded_by_id"]): r for r in rows}


def head_folder_ids(user):
    return set(FolderUserRole.objects.filter(user=user, role__role_name__iexact="head")
               .values_list("folder_id", flat=True))


def can_track_document(request_role, user, document):
    """Admin can track every document; a Head only documents in folders they head."""
    from .utils import ADMIN, HEAD
    if request_role == ADMIN:
        return True
    if request_role == HEAD:
        return document.folder_id in head_folder_ids(user)
    return False


def deadline_status(due_date, submitted, expected):
    """Return (code, label) for a document row."""
    if expected and submitted >= expected:
        return "done", "Completed"
    if due_date is None:
        return "none", "No deadline"
    days = (due_date - today()).days
    if days < 0:
        return "overdue", f"Overdue by {-days} day{'s' if days != -1 else ''}"
    if days == 0:
        return "today", "Due today"
    return "upcoming", f"Due in {days} day{'s' if days != 1 else ''}"


def teacher_status(due_date, sub):
    """Status of one teacher for one document."""
    if sub:
        if due_date and sub["first"].date() > due_date:
            return "late", "Submitted late"
        return "done", "Submitted"
    if due_date and due_date < today():
        return "overdue", "Not submitted (overdue)"
    return "pending", "Pending"


def tracker_rows(documents):
    """Rows for the tracker list: one per document that has assigned teachers or a deadline."""
    documents = list(documents)
    ids = [d.id for d in documents]
    expected = expected_map(ids)
    subs = submission_map(ids)
    deadlines = {d.document_id: d for d in DocumentDeadline.objects.filter(document_id__in=ids)}
    rows = []
    for doc in documents:
        exp = expected.get(doc.id, set())
        dl = deadlines.get(doc.id)
        if not exp and not dl:
            continue
        submitted = sum(1 for uid in exp if (doc.id, uid) in subs)
        code, label = deadline_status(dl.due_date if dl else None, submitted, len(exp))
        rows.append({
            "document": doc,
            "deadline": dl,
            "expected": len(exp),
            "submitted": submitted,
            "pending": len(exp) - submitted,
            "percent": int(round(100 * submitted / len(exp))) if exp else 0,
            "status": code,
            "status_label": label,
        })
    order = {"overdue": 0, "today": 1, "upcoming": 2, "none": 3, "done": 4}
    rows.sort(key=lambda r: (order[r["status"]],
                             r["deadline"].due_date if r["deadline"] else datetime.date.max,
                             r["document"].title.lower()))
    return rows


def document_teacher_rows(document, deadline):
    exp = expected_map([document.id]).get(document.id, set())
    subs = submission_map([document.id])
    users = User.objects.filter(id__in=exp).order_by("first_name", "username")
    last_reminder = {}
    if deadline:
        for r in (ReminderLog.objects.filter(deadline=deadline, user_id__in=exp)
                  .values("user_id").annotate(last=Max("sent_at"))):
            last_reminder[r["user_id"]] = r["last"]
    rows = []
    for u in users:
        sub = subs.get((document.id, u.id))
        code, label = teacher_status(deadline.due_date if deadline else None, sub)
        rows.append({"user": u, "submission": sub, "status": code, "status_label": label,
                     "last_reminder": last_reminder.get(u.id)})
    order = {"overdue": 0, "pending": 1, "late": 2, "done": 3}
    rows.sort(key=lambda r: (order[r["status"]], (r["user"].get_full_name() or r["user"].username).lower()))
    return rows


# ---------------------------------------------------------------------------
# Reminder emails
# ---------------------------------------------------------------------------

def _display_name(user):
    return user.get_full_name() or user.username


def _upload_link(base_url, document):
    path = reverse("upload_document_list", args=[document.folder_id])
    return (base_url.rstrip("/") + path) if base_url else path


def send_reminder(deadline, user, kind, base_url="", sent_by=None):
    """Email one teacher about one deadline. Returns (ok, error_message)."""
    if not user.email:
        return False, f"{_display_name(user)} has no email address"
    doc = deadline.document
    due = deadline.due_date
    days = (due - today()).days
    if days > 1:
        when = f"is due in {days} days, on {due:%d %B %Y}"
    elif days == 1:
        when = f"is due tomorrow, {due:%d %B %Y}"
    elif days == 0:
        when = f"is due today, {due:%d %B %Y}"
    else:
        when = f"was due on {due:%d %B %Y} ({-days} day{'s' if days != -1 else ''} ago)"

    subject = f"Reminder: '{doc.title}' {'is overdue' if days < 0 else 'is due ' + due.strftime('%d %b %Y')}"
    lines = [
        f"Dear {_display_name(user)},",
        "",
        f"This is a reminder that the document '{doc.title}' (folder: {doc.folder.folder_name}) {when}.",
        "Our records show that you have not uploaded it yet.",
    ]
    if deadline.instructions:
        lines += ["", "Instructions:", deadline.instructions]
    lines += [
        "",
        f"Upload it here: {_upload_link(base_url, doc)}",
        "",
        "If you have already submitted it, please ignore this message.",
        "",
        "SKIT DDR Portal",
    ]
    try:
        send_mail(subject, "\n".join(lines), getattr(settings, "DEFAULT_FROM_EMAIL", None) or settings.EMAIL_HOST_USER,
                  [user.email], fail_silently=False)
    except Exception as e:
        return False, f"Could not email {user.email}: {e}"
    ReminderLog.objects.create(deadline=deadline, user=user, kind=kind, sent_on=today(), sent_by=sent_by)
    return True, ""


def pending_users(deadline):
    doc_id = deadline.document_id
    exp = expected_map([doc_id]).get(doc_id, set())
    subs = submission_map([doc_id])
    return list(User.objects.filter(id__in=[u for u in exp if (doc_id, u) not in subs]))
