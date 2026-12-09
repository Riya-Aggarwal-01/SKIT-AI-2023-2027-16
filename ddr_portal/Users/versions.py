"""Version history for uploaded files.

Only the most recent previous version of each file is kept (KEEP_VERSIONS = 1),
so storage never grows more than one extra copy per file. Restoring it swaps it
with the current content, which works like undo / redo.
"""
import hashlib

from django.db.models import Count, Max

from .models import FileVersion

KEEP_VERSIONS = 1


def save_version(upload, user, note=""):
    """Store the file's current content as a new version, delete older ones, and return it."""
    last = FileVersion.objects.filter(upload_id=upload.id).aggregate(m=Max("version_number"))["m"] or 0
    blob = bytes(upload.file_blob or b"")
    version = FileVersion.objects.create(
        upload_id=upload.id,
        version_number=last + 1,
        file_name=upload.file_name,
        file_blob=blob,
        file_size=len(blob),
        sha256_hash=upload.sha256_hash or hashlib.sha256(blob).hexdigest(),
        note=note[:255],
        created_by=user,
    )
    prune_versions(upload.id)
    return version


def prune_versions(upload_id, keep=KEEP_VERSIONS):
    """Delete all but the newest `keep` versions of a file."""
    keep_ids = list(FileVersion.objects.filter(upload_id=upload_id)
                    .order_by("-version_number").values_list("id", flat=True)[:keep])
    FileVersion.objects.filter(upload_id=upload_id).exclude(id__in=keep_ids).delete()


def version_counts(upload_ids):
    """{upload_id: number of saved versions}"""
    rows = (FileVersion.objects.filter(upload_id__in=list(upload_ids))
            .order_by().values("upload_id").annotate(n=Count("id")))
    return {r["upload_id"]: r["n"] for r in rows}
