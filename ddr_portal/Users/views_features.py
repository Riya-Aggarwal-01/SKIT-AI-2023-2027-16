"""
Views for: submission tracking + deadlines, manual reminder emails, version history,
folder ZIP download and portal-wide search.
"""
import csv
import datetime
import io
import re
import tempfile
import zipfile

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import office, tracking
from .models import (ActivityLog, Document, DocumentDeadline, FileVersion, Folder,
                     FolderUserRole, Upload)
from .utils import ADMIN, HEAD, get_active_role_id, role_required
from .versions import save_version
from .views import can_manage_file, collect_descendant_folder_ids


def _base_url(request):
    return f"{request.scheme}://{request.get_host()}"


def _name(user):
    return user.get_full_name() or user.username


# ---------------------------------------------------------------------------
# 6. Submission tracking
# ---------------------------------------------------------------------------

def _trackable_documents(request):
    docs = (Document.objects.filter(is_deleted=False, folder__is_active=True)
            .select_related("folder").defer("dynamic_data"))
    if get_active_role_id(request) == HEAD:
        docs = docs.filter(folder_id__in=tracking.head_folder_ids(request.user))
    return docs


@role_required(ADMIN, HEAD)
def submission_tracker(request):
    docs = list(_trackable_documents(request).order_by("title"))
    rows = tracking.tracker_rows(docs)
    status = request.GET.get("status", "all")
    summary = {
        "documents": len(rows),
        "overdue": sum(1 for r in rows if r["status"] == "overdue"),
        "due_soon": sum(1 for r in rows if r["status"] in ("today", "upcoming")),
        "completed": sum(1 for r in rows if r["status"] == "done"),
        "pending_submissions": sum(r["pending"] for r in rows),
    }
    if status == "overdue":
        rows = [r for r in rows if r["status"] == "overdue"]
    elif status == "pending":
        rows = [r for r in rows if r["status"] != "done"]
    elif status == "completed":
        rows = [r for r in rows if r["status"] == "done"]
    return render(request, "submission_tracker.html", {
        "rows": rows, "summary": summary, "status": status, "all_documents": docs,
    })


@role_required(ADMIN, HEAD)
def submission_detail(request, document_id):
    document = get_object_or_404(Document.objects.select_related("folder"), id=document_id, is_deleted=False)
    if not tracking.can_track_document(get_active_role_id(request), request.user, document):
        return HttpResponseForbidden("You can only track documents in folders you head.")
    deadline = DocumentDeadline.objects.filter(document_id=document.id).first()

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "save_deadline":
            try:
                due = datetime.date.fromisoformat(request.POST.get("due_date", ""))
            except ValueError:
                messages.error(request, "Please choose a valid due date.")
                return redirect("submission_detail", document_id=document.id)
            instructions = request.POST.get("instructions", "").strip()
            if deadline:
                deadline.due_date = due
                deadline.instructions, deadline.updated_at = instructions, timezone.now()
                deadline.save()
            else:
                deadline = DocumentDeadline.objects.create(
                    document_id=document.id, due_date=due,
                    instructions=instructions, created_by=request.user)
            messages.success(request, f"Deadline set to {due:%d %b %Y}.")

        elif action == "remove_deadline" and deadline:
            deadline.delete()
            messages.success(request, "Deadline removed.")

        elif action in ("remind_all", "remind_one"):
            if not deadline:
                messages.error(request, "Set a deadline before sending reminders.")
            else:
                pending = tracking.pending_users(deadline)
                if action == "remind_one":
                    uid = request.POST.get("user_id")
                    pending = [u for u in pending if str(u.id) == uid]
                if not pending:
                    messages.info(request, "Nobody is pending, so no reminder was sent.")
                ok_count, errors = 0, []
                for u in pending:
                    ok, err = tracking.send_reminder(deadline, u, "MANUAL", base_url=_base_url(request),
                                                     sent_by=request.user)
                    if ok:
                        ok_count += 1
                    else:
                        errors.append(err)
                if ok_count:
                    messages.success(request, f"Reminder emailed to {ok_count} teacher{'s' if ok_count != 1 else ''}.")
                for err in errors:
                    messages.error(request, err)
        return redirect("submission_detail", document_id=document.id)

    rows = tracking.document_teacher_rows(document, deadline)
    summary = {
        "expected": len(rows),
        "submitted": sum(1 for r in rows if r["status"] in ("done", "late")),
        "late": sum(1 for r in rows if r["status"] == "late"),
        "pending": sum(1 for r in rows if r["status"] in ("pending", "overdue")),
    }
    summary["percent"] = int(round(100 * summary["submitted"] / summary["expected"])) if summary["expected"] else 0
    status = tracking.deadline_status(deadline.due_date if deadline else None,
                                      summary["submitted"], summary["expected"])
    return render(request, "submission_detail.html", {
        "document": document, "deadline": deadline, "rows": rows, "summary": summary,
        "status": status[0], "status_label": status[1],
        "today": tracking.today(),
    })


@login_required
def my_submissions(request):
    exp = tracking.expected_map(user=request.user)
    docs = list(Document.objects.filter(id__in=exp.keys(), is_deleted=False, folder__is_active=True)
                .select_related("folder").defer("dynamic_data"))
    subs = tracking.submission_map([d.id for d in docs])
    deadlines = {d.document_id: d for d in DocumentDeadline.objects.filter(document_id__in=[d.id for d in docs])}
    rows = []
    for doc in docs:
        dl = deadlines.get(doc.id)
        sub = subs.get((doc.id, request.user.id))
        code, label = tracking.teacher_status(dl.due_date if dl else None, sub)
        days_left = (dl.due_date - tracking.today()).days if dl else None
        rows.append({"document": doc, "deadline": dl, "submission": sub, "status": code,
                     "status_label": label, "days_left": days_left})
    order = {"overdue": 0, "pending": 1, "late": 2, "done": 3}
    rows.sort(key=lambda r: (order[r["status"]],
                             r["deadline"].due_date if r["deadline"] else datetime.date.max))
    summary = {
        "total": len(rows),
        "pending": sum(1 for r in rows if r["status"] in ("pending", "overdue")),
        "overdue": sum(1 for r in rows if r["status"] == "overdue"),
        "done": sum(1 for r in rows if r["status"] in ("done", "late")),
    }
    return render(request, "my_submissions.html", {"rows": rows, "summary": summary})


# ---------------------------------------------------------------------------
# 8. Version history
# ---------------------------------------------------------------------------

@login_required
def file_versions(request, file_id):
    file = get_object_or_404(Upload.objects.defer("file_blob").select_related("uploaded_by", "document", "folder"),
                             id=file_id)
    versions = (FileVersion.objects.filter(upload_id=file.id).defer("file_blob")
                .select_related("created_by"))
    return render(request, "file_versions.html", {
        "file": file, "versions": versions, "can_manage": can_manage_file(request, file),
    })


def _version_filename(version):
    name = version.file_name or "file"
    stem, dot, ext = name.rpartition(".")
    return f"{stem} (version {version.version_number}).{ext}" if dot else f"{name} (version {version.version_number})"


@login_required
def version_download(request, version_id):
    version = get_object_or_404(FileVersion, id=version_id)
    ext = office.file_ext(version.file_name)
    response = HttpResponse(bytes(version.file_blob or b""),
                            content_type=office.CONTENT_TYPES.get(ext, "application/octet-stream"))
    response["Content-Disposition"] = f'attachment; filename="{_version_filename(version).replace(chr(34), "")}"'
    return response


@require_POST
@login_required
def version_restore(request, version_id):
    version = get_object_or_404(FileVersion, id=version_id)
    file = get_object_or_404(Upload, id=version.upload_id)
    if not can_manage_file(request, file):
        return HttpResponseForbidden("You do not have permission to restore this file.")
    import hashlib
    blob = bytes(version.file_blob or b"")
    with transaction.atomic():
        save_version(file, request.user, f"Before restoring version {version.version_number}")
        file.file_blob = blob
        file.file_name = version.file_name
        file.file_size = len(blob)
        file.sha256_hash = version.sha256_hash or hashlib.sha256(blob).hexdigest()
        file.save(update_fields=["file_blob", "file_name", "file_size", "sha256_hash"])
        ActivityLog.objects.create(user=request.user, upload=file, file_name=file.file_name, action="REVERT")
    messages.success(request, "Previous version restored. The content you replaced is now the previous version, so you can switch back.")
    return redirect("file_versions", file_id=file.id)


# ---------------------------------------------------------------------------
# 9. Download a folder as ZIP
# ---------------------------------------------------------------------------

_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_STORED_EXTS = {"pdf", "docx", "xlsx", "xlsm", "pptx", "zip", "jpg", "jpeg", "png", "gif", "webp", "mp4", "rar", "7z"}


def _safe(name, fallback="untitled"):
    name = _UNSAFE.sub("_", (name or "").strip()).strip(" .")
    return name[:120] or fallback


@role_required(ADMIN, HEAD)
def folder_zip(request, folder_id):
    root = get_object_or_404(Folder, id=folder_id, is_active=True)
    if get_active_role_id(request) == HEAD and root.id not in tracking.head_folder_ids(request.user):
        return HttpResponseForbidden("You can only download folders you head.")

    ids = [root.id] + collect_descendant_folder_ids(root.id)
    folders = {f.id: f for f in Folder.objects.filter(id__in=ids, is_active=True)}

    def folder_path(fid):
        parts = []
        while fid in folders:
            parts.append(_safe(folders[fid].folder_name))
            if fid == root.id:
                return "/".join(reversed(parts))
            fid = folders[fid].parent_id
        return None  # under an inactive folder

    uploads = list(Upload.objects.filter(folder_id__in=list(folders), is_deleted=False, document__is_deleted=False)
                   .select_related("document", "uploaded_by").defer("file_blob")
                   .order_by("folder_id", "document__title", "upload_time"))
    if not uploads:
        messages.info(request, "This folder has no uploaded files yet.")
        return redirect("folder_documents", folder_id=root.id)

    tmp = tempfile.SpooledTemporaryFile(max_size=64 * 1024 * 1024)
    index = io.StringIO()
    writer = csv.writer(index)
    writer.writerow(["Path in ZIP", "Document", "Uploaded by", "Uploaded at", "Size (bytes)", "SHA-256"])
    used = set()
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for u in uploads:
            base = folder_path(u.folder_id)
            if base is None:
                continue
            arc = f"{base}/{_safe(u.document.title)}/{_safe(_name(u.uploaded_by))} - {_safe(u.file_name, 'file')}"
            stem, dot, ext = arc.rpartition(".")
            n, candidate = 2, arc
            while candidate.lower() in used:
                candidate = f"{stem} ({n}).{ext}" if dot else f"{arc} ({n})"
                n += 1
            used.add(candidate.lower())
            # load one file at a time to keep memory use low
            blob = Upload.objects.filter(id=u.id).values_list("file_blob", flat=True).first() or b""
            compress = zipfile.ZIP_STORED if office.file_ext(u.file_name) in _STORED_EXTS else zipfile.ZIP_DEFLATED
            zf.writestr(candidate, bytes(blob), compress_type=compress)
            writer.writerow([candidate, u.document.title, _name(u.uploaded_by),
                             u.upload_time.strftime("%d-%m-%Y %H:%M") if u.upload_time else "",
                             len(blob), u.sha256_hash or ""])
        zf.writestr(f"{_safe(root.folder_name)}/index.csv", "﻿" + index.getvalue())
    tmp.seek(0)
    filename = f"{_safe(root.folder_name)}_{datetime.date.today():%Y-%m-%d}.zip"
    return FileResponse(tmp, as_attachment=True, filename=filename, content_type="application/zip")


# ---------------------------------------------------------------------------
# 11. Search
# ---------------------------------------------------------------------------

KIND_EXTS = {
    "pdf": ("pdf",),
    "word": ("doc", "docx"),
    "excel": ("xls", "xlsx", "xlsm", "csv"),
    "image": ("jpg", "jpeg", "png", "gif", "bmp", "webp"),
}


@login_required
def search(request):
    q = request.GET.get("q", "").strip()
    scope = request.GET.get("type", "all")
    kind = request.GET.get("kind", "")
    role = get_active_role_id(request)
    files = documents = folders = []
    if q:
        terms = q.split()[:8]
        allowed = None
        if role != ADMIN:
            allowed = set(FolderUserRole.objects.filter(user=request.user).values_list("folder_id", flat=True))

        if scope in ("all", "files"):
            qs = (Upload.objects.filter(is_deleted=False, folder__is_active=True, document__is_deleted=False)
                  .select_related("uploaded_by", "document", "folder").defer("file_blob", "document__dynamic_data"))
            if allowed is not None:
                qs = qs.filter(Q(folder_id__in=allowed) | Q(uploaded_by=request.user))
            for t in terms:
                qs = qs.filter(Q(file_name__icontains=t) | Q(uploaded_by__username__icontains=t) |
                               Q(uploaded_by__first_name__icontains=t) | Q(uploaded_by__last_name__icontains=t) |
                               Q(document__title__icontains=t) | Q(folder__folder_name__icontains=t))
            if kind in KIND_EXTS:
                kq = Q()
                for ext in KIND_EXTS[kind]:
                    kq |= Q(file_name__iendswith="." + ext)
                qs = qs.filter(kq)
            files = list(qs.order_by("-upload_time")[:200])
            for f in files:
                f.kind = office.file_kind(f.file_name)
                f.can_manage = can_manage_file(request, f)

        if scope in ("all", "documents") and not kind:
            qs = (Document.objects.filter(is_deleted=False, folder__is_active=True)
                  .select_related("folder").defer("dynamic_data"))
            if allowed is not None:
                qs = qs.filter(folder_id__in=allowed)
            for t in terms:
                # DOCUMENTS.description is a legacy SQL Server `text` column: UPPER() (used by
                # icontains) doesn't work on it, so use LIKE, which is case-insensitive under the DB collation.
                qs = qs.filter(Q(title__icontains=t) | Q(description__contains=t) | Q(folder__folder_name__icontains=t))
            documents = list(qs.order_by("title")[:100])

        if scope in ("all", "folders") and not kind:
            qs = Folder.objects.filter(is_active=True).select_related("parent")
            if allowed is not None:
                qs = qs.filter(id__in=allowed)
            for t in terms:
                qs = qs.filter(Q(folder_name__icontains=t) | Q(category__icontains=t))
            folders = list(qs.order_by("folder_name")[:100])

    return render(request, "search.html", {
        "q": q, "scope": scope, "kind": kind,
        "files": files, "documents": documents, "folders": folders,
        "total": len(files) + len(documents) + len(folders),
    })
