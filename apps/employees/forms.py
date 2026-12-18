from django import forms
from django.conf import settings

from apps.accounts import rbac
from apps.core.files import IMPORT_ALLOWED, validate_upload
from apps.core.models import Department, Entity

from .models import DocumentCategory, Employee, WorkerType

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731


class EmployeeForm(forms.ModelForm):
    class Meta:
        model = Employee
        fields = [
            "matricule", "last_name", "first_names", "birth_date", "birth_place", "sex", "nationality", "address", "phone", "email",
            "home_entity", "department", "job_function", "position", "manager", "hire_date", "worker_type",
            "professional_status", "cnss_number",
        ]
        widgets = {"birth_date": DATE(), "hire_date": DATE(), "address": forms.Textarea(attrs={"rows": 2})}
        help_texts = {"matricule": "Laissez vide pour générer automatiquement."}

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        code = "employees.update" if self.instance.pk else "employees.create"
        self.fields["home_entity"].queryset = rbac.scope_queryset(user, code, Entity.objects.all(), entity="pk") if user else Entity.objects.none()
        self.fields["department"].queryset = Department.objects.select_related("entity")
        self.fields["manager"].queryset = Employee.objects.exclude(pk=self.instance.pk).filter(status="active")
        for name in ("department", "manager", "sex"):
            self.fields[name].required = False
        self.fields["matricule"].required = False

    def clean_matricule(self):
        value = (self.cleaned_data.get("matricule") or "").strip()
        if value and Employee.all_objects.filter(matricule=value).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ce matricule existe déjà (y compris parmi les dossiers archivés).")
        return value or self.instance.matricule


class ExitForm(forms.Form):
    exit_date = forms.DateField(label="Date de sortie", widget=DATE())
    reason = forms.CharField(label="Motif", max_length=200, required=False)


class BankAccountForm(forms.Form):
    bank_name = forms.CharField(label="Banque", max_length=120)
    account_holder = forms.CharField(label="Titulaire", max_length=150, required=False)
    account_number = forms.CharField(label="RIB / IBAN", max_length=60)
    valid_from = forms.DateField(label="Valable à partir du", widget=DATE())


class EmergencyContactForm(forms.Form):
    name = forms.CharField(label="Nom", max_length=150)
    relationship = forms.CharField(label="Lien", max_length=80, required=False)
    phone = forms.CharField(label="Téléphone", max_length=40)
    email = forms.EmailField(label="Email", required=False)


class DocumentUploadForm(forms.Form):
    category = forms.ModelChoiceField(queryset=DocumentCategory.objects.all(), label="Catégorie")
    title = forms.CharField(label="Intitulé", max_length=200, required=False)
    file = forms.FileField(label="Fichier (PDF, JPG, PNG, DOCX, XLSX — 10 Mo max)")
    document_date = forms.DateField(label="Date du document", required=False, widget=DATE())
    expires_on = forms.DateField(label="Date d'expiration", required=False, widget=DATE())
    notes = forms.CharField(label="Notes", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, can_sensitive=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_sensitive:
            self.fields["category"].queryset = DocumentCategory.objects.filter(is_sensitive=False)


class ImportUploadForm(forms.Form):
    entity = forms.ModelChoiceField(queryset=Entity.objects.all(), label="Entité de rattachement des employés importés")
    default_worker_type = forms.ChoiceField(
        choices=WorkerType.choices, label="Type de collaborateur par défaut",
        help_text="Appliqué aux lignes sans valeur dans la colonne « type ».",
    )
    file = forms.FileField(label="Fichier Excel (.xlsx) ou CSV")

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["entity"].queryset = rbac.scope_queryset(user, "employees.create", Entity.objects.all(), entity="pk")

    def clean_file(self):
        f = self.cleaned_data["file"]
        validate_upload(f, max_bytes=settings.IMPORT_MAX_BYTES, allowed=IMPORT_ALLOWED)
        return f


class LinkEmployeeForm(forms.Form):
    employee = forms.ModelChoiceField(
        queryset=Employee.objects.filter(user_account__isnull=True), required=False, label="Dossier employé",
        empty_label="— aucun (retirer le lien) —",
    )
