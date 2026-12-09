from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone
from django.contrib.auth.models import User

class Folder(models.Model):
    id = models.AutoField(primary_key=True)
    folder_name = models.CharField(max_length=255)
    parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True)
    category = models.CharField(max_length=100, blank=True, null=True)
    created_at = models.DateTimeField()
    updated_at = models.DateTimeField()
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = 'FOLDERS'
        managed = False

    def __str__(self):
        return self.folder_name

class Document(models.Model):
    id = models.AutoField(primary_key=True)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    folder = models.ForeignKey(Folder, on_delete=models.CASCADE)
    dynamic_data = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField()
    is_deleted = models.BooleanField(default=False)

    class Meta:
        db_table = 'DOCUMENTS'
        managed = False

    def __str__(self):
        return self.title

class Upload(models.Model):
    id = models.AutoField(primary_key=True)
    document = models.ForeignKey('Document', on_delete=models.CASCADE, db_column='document_id')
    folder = models.ForeignKey('Folder', on_delete=models.CASCADE, db_column='folder_id')
    uploaded_by = models.ForeignKey(User, on_delete=models.CASCADE, db_column='uploaded_by')
    upload_time = models.DateTimeField(auto_now_add=True)
    file_name = models.CharField(max_length=255)
    file_blob = models.BinaryField()
    file_size = models.BigIntegerField(null=True, blank=True)
    mime_type = models.CharField(max_length=255, null=True, blank=True)
    sha256_hash = models.CharField(max_length=64, null=True, blank=True)
    is_deleted = models.BooleanField(default=False)

    class Meta:
        db_table = 'UPLOADS'
        managed = False

    def __str__(self):
        return self.file_name
    def __str__(self):
        return f"{self.file_name} ({'Deleted' if self.is_deleted else 'Active'})"

class Role(models.Model):
    role_id = models.AutoField(primary_key=True)
    role_name = models.CharField(max_length=255)
    description = models.TextField()

    class Meta:
        db_table = 'ROLES'
        managed = False

    def __str__(self):
        parts = [self.user.username, self.folder.folder_name]
        if self.document:
            parts.append(self.document.title)
        parts.append(self.role.role_name)
        return " - ".join(parts)

class UserRole(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, db_column='user_id', primary_key=True)
    role = models.ForeignKey(Role, on_delete=models.CASCADE, db_column='role_id')

    class Meta:
        db_table = 'USER_ROLES'
        managed = False

class FolderUserRole(models.Model):
    id = models.AutoField(primary_key=True)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    folder = models.ForeignKey('Folder', on_delete=models.CASCADE)
    file = models.ForeignKey('Document', on_delete=models.CASCADE, null=True, blank=True)  # newly added
    role = models.ForeignKey('Role', on_delete=models.CASCADE)
    assigned_at = models.DateTimeField()

    class Meta:
        db_table = 'FOLDER_USER_ROLE'
        managed = False
        unique_together = ('user', 'folder', 'file')  # updated uniqueness constraint

    def __str__(self):
        parts = [self.user.username, self.folder.folder_name]
        if self.document:
            parts.append(self.document.title)  # assuming 'title' is the correct field
        parts.append(self.role.role_name)
        return " - ".join(parts)

class ActivityLog(models.Model):
    ACTION_CHOICES = [
        ("UPLOAD", "Uploaded"),
        ("EDIT", "Edited"),
        ("DELETE", "Deleted"),
        ("RESTORE", "Restored"),
        ("REVERT", "Restored old version"),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE)
    upload = models.ForeignKey(
        'Upload',
        on_delete=models.SET_NULL,  # don't delete log when upload is deleted
        null=True,
        blank=True
    )
    file_name = models.CharField(max_length=255, blank=True, null=True)
    action = models.CharField(max_length=20, choices=ACTION_CHOICES)
    timestamp = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "Users_activitylog"

    def __str__(self):
        file_name = self.upload.file_name if self.upload else "[Deleted File]"
        return f"{self.user.username} {self.get_action_display()} {file_name} on {self.timestamp.strftime('%Y-%m-%d %H:%M:%S')}"


# ---------------------------------------------------------------------------
# Submission tracking, reminders and version history (new, Django-managed tables)
# ---------------------------------------------------------------------------

class DocumentDeadline(models.Model):
    """Due date for a document that assigned teachers must upload."""
    document = models.OneToOneField(
        Document, on_delete=models.DO_NOTHING, db_constraint=False, related_name="deadline"
    )
    due_date = models.DateField()
    instructions = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="deadlines_created")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "Users_documentdeadline"

    def __str__(self):
        return f"{self.document_id} due {self.due_date}"


class ReminderLog(models.Model):
    """One row per reminder email sent, so the daily job never sends duplicates."""
    KIND_CHOICES = [
        ("BEFORE", "Before due date"),
        ("DUE", "On due date"),
        ("OVERDUE", "Overdue"),
        ("MANUAL", "Sent manually"),
    ]
    deadline = models.ForeignKey(DocumentDeadline, on_delete=models.CASCADE, related_name="reminders")
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="reminders_received")
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    sent_on = models.DateField()
    sent_at = models.DateTimeField(default=timezone.now)
    sent_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name="reminders_sent")

    class Meta:
        db_table = "Users_reminderlog"
        indexes = [models.Index(fields=["deadline", "user", "sent_on"])]


class FileVersion(models.Model):
    """A previous copy of an uploaded file, saved before every edit or restore."""
    upload = models.ForeignKey(
        Upload, on_delete=models.DO_NOTHING, db_constraint=False, related_name="versions"
    )
    version_number = models.PositiveIntegerField()
    file_name = models.CharField(max_length=255)
    file_blob = models.BinaryField()
    file_size = models.BigIntegerField(null=True, blank=True)
    sha256_hash = models.CharField(max_length=64, null=True, blank=True)
    note = models.CharField(max_length=255, blank=True, default="")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "Users_fileversion"
        ordering = ["-version_number"]
        unique_together = ("upload", "version_number")

    def __str__(self):
        return f"{self.file_name} v{self.version_number}"


class UserProfile(models.Model):
    """Basic details a user fills in on their profile page (photo stored in the database)."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    phone = models.CharField(max_length=20, blank=True, default="")
    employee_id = models.CharField(max_length=50, blank=True, default="")
    department = models.CharField(max_length=150, blank=True, default="")
    designation = models.CharField(max_length=150, blank=True, default="")
    qualification = models.CharField(max_length=200, blank=True, default="")
    specialization = models.CharField(max_length=200, blank=True, default="")
    date_of_joining = models.DateField(null=True, blank=True)
    office_address = models.CharField(max_length=255, blank=True, default="")
    bio = models.TextField(blank=True, default="")
    photo = models.BinaryField(null=True, blank=True)
    photo_content_type = models.CharField(max_length=50, blank=True, default="")
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "Users_userprofile"

    @property
    def has_photo(self):
        return bool(self.photo_content_type)

    def __str__(self):
        return f"Profile of {self.user.username}"

