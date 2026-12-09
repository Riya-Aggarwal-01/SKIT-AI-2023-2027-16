# your_app/forms.py
from django import forms
from django.contrib.auth.forms import UserCreationForm, AuthenticationForm
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from faculty.models import FacultyTeacher
from .models import UserProfile

class CustomUserCreationForm(UserCreationForm):
    class Meta:
        model = User
        fields = ['username', 'email', 'password1', 'password2']

    def clean_email(self):
        email = self.cleaned_data.get('email')

        if not email.endswith('@skit.ac.in'):
            raise ValidationError("Email must be a valid @skit.ac.in address.")

        if not FacultyTeacher.objects.filter(email=email).exists():
            raise ValidationError("This email is not registered as a faculty.")

        return email

class CustomLoginForm(AuthenticationForm):
    username = forms.CharField(label="Username")
    password = forms.CharField(label="Password", widget=forms.PasswordInput)


class ProfileForm(forms.ModelForm):
    """Edit-profile form: name (on the User) + profile details + photo."""
    first_name = forms.CharField(label="First name", max_length=150)
    last_name = forms.CharField(label="Last name", max_length=150, required=False)
    photo_upload = forms.ImageField(label="Profile photo", required=False)
    remove_photo = forms.BooleanField(label="Remove current photo", required=False)

    class Meta:
        model = UserProfile
        fields = ["phone", "employee_id", "department", "designation", "qualification",
                  "specialization", "date_of_joining", "office_address", "bio"]
        labels = {
            "phone": "Mobile number",
            "employee_id": "Employee ID",
            "office_address": "Office / cabin",
            "bio": "About me",
        }
        widgets = {
            "date_of_joining": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "bio": forms.Textarea(attrs={"rows": 3, "placeholder": "Subjects you teach, research interests…"}),
            "phone": forms.TextInput(attrs={"placeholder": "e.g. 98765 43210", "inputmode": "tel"}),
        }

    def clean_phone(self):
        import re
        phone = self.cleaned_data.get("phone", "").strip()
        if phone and not re.fullmatch(r"\+?[0-9][0-9 \-]{6,18}[0-9]", phone):
            raise ValidationError("Enter a valid phone number (digits, spaces, + or - only).")
        return phone