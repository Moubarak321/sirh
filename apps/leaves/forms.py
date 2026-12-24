from django import forms

from apps.accounts import rbac
from apps.core.models import Entity
from apps.employees.models import Employee

from .models import AbsenceKind, LeaveType, Settlement

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731


def employees_for(user, code):
    return rbac.scope_queryset(user, code, Employee.objects.exclude(status="exited"), entity="home_entity", department="department", employee="pk")


class LeaveRequestForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=Employee.objects.none(), label="Collaborateur")
    leave_type = forms.ModelChoiceField(queryset=LeaveType.objects.all(), label="Nature")
    start_date = forms.DateField(label="Du", widget=DATE())
    end_date = forms.DateField(label="Au (inclus)", widget=DATE())
    start_half = forms.BooleanField(label="Débute l'après-midi", required=False)
    end_half = forms.BooleanField(label="Se termine à midi", required=False)
    hours = forms.DecimalField(label="Durée (heures) — permission de courte durée", required=False, min_value=0, max_digits=4, decimal_places=1)
    settlement = forms.ChoiceField(label="Imputation (permission)", choices=[("", "—")] + list(Settlement.choices), required=False)
    reason = forms.CharField(label="Motif", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    proof = forms.FileField(label="Justificatif (PDF, JPG, PNG, DOCX, XLSX)", required=False)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = employees_for(user, "leaves.create") if user else Employee.objects.none()
        if user is not None and getattr(user, "employee_id", None) and "employee" not in self.initial:
            self.initial["employee"] = user.employee_id


class AbsenceForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=Employee.objects.none(), label="Collaborateur")
    kind = forms.ChoiceField(label="Nature", choices=AbsenceKind.choices)
    start_date = forms.DateField(label="Du", widget=DATE())
    end_date = forms.DateField(label="Au (inclus)", widget=DATE())
    pay_treatment = forms.ChoiceField(
        label="Traitement (imprévue justifiée / non justifiée)", required=False,
        choices=[("", "Selon la nature"), ("unpaid", "Non rémunérée"), ("charged_to_leave", "Imputée sur les congés (demande écrite)")],
    )
    proof_received = forms.BooleanField(label="Justificatif reçu", required=False)
    explanation_requested = forms.BooleanField(label="Demande d'explication adressée (F-RH-29)", required=False)
    reason = forms.CharField(label="Observations", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = employees_for(user, "leaves.update") if user else Employee.objects.none()


class AdjustForm(forms.Form):
    days = forms.DecimalField(label="Jours (+ ou −)", max_digits=6, decimal_places=2)
    year = forms.IntegerField(label="Année d'acquisition", required=False, min_value=2000, max_value=2100)
    reason = forms.CharField(label="Motif (obligatoire)", max_length=300)


class HolidayForm(forms.Form):
    date = forms.DateField(label="Date", widget=DATE())
    label = forms.CharField(label="Libellé", max_length=150)
    entity = forms.ModelChoiceField(queryset=Entity.objects.filter(is_active=True), required=False, label="Entité (vide = toutes)")


class PolicyForm(forms.Form):
    entity = forms.ModelChoiceField(queryset=Entity.objects.filter(is_active=True), required=False, label="Entité (vide = défaut)")
    accrual_days_per_month = forms.DecimalField(label="Jours acquis par mois", max_digits=4, decimal_places=2, min_value=0)
    valid_from = forms.DateField(label="En vigueur le", widget=DATE())
    valid_to = forms.DateField(label="Jusqu'au", required=False, widget=DATE())
    source = forms.CharField(label="Source / base légale", required=False, max_length=300)


class AccrualForm(forms.Form):
    month = forms.CharField(label="Mois (AAAA-MM)", max_length=7, widget=forms.TextInput(attrs={"type": "month"}))

    def clean_month(self):
        import datetime

        try:
            y, m = self.cleaned_data["month"].split("-")
            return datetime.date(int(y), int(m), 1)
        except ValueError:
            raise forms.ValidationError("Format attendu : AAAA-MM.")
