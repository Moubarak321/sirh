from django import forms
from django.contrib.auth.forms import AuthenticationForm

from apps.core.models import Department, Entity

from .models import Role, ScopeType, User


class LoginForm(AuthenticationForm):
    username = forms.EmailField(label="Adresse email", widget=forms.EmailInput(attrs={"autofocus": True, "class": "form-control"}))
    password = forms.CharField(label="Mot de passe", widget=forms.PasswordInput(attrs={"class": "form-control"}))


class UserCreateForm(forms.Form):
    email = forms.EmailField(label="Email")
    first_name = forms.CharField(label="Prénoms", max_length=120, required=False)
    last_name = forms.CharField(label="Nom", max_length=120)


class AssignRoleForm(forms.Form):
    role = forms.ModelChoiceField(queryset=Role.objects.all(), label="Rôle")
    scope_type = forms.ChoiceField(choices=ScopeType.choices, label="Périmètre")
    entity = forms.ModelChoiceField(queryset=Entity.objects.all(), required=False, label="Entité")
    department = forms.ModelChoiceField(queryset=Department.objects.all(), required=False, label="Département")
    valid_from = forms.DateField(required=False, label="Valide à partir du", widget=forms.DateInput(attrs={"type": "date"}))
    valid_to = forms.DateField(required=False, label="Valide jusqu'au", widget=forms.DateInput(attrs={"type": "date"}))
