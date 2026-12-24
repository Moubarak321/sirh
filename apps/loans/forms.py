from django import forms

from apps.accounts import rbac
from apps.employees.models import Employee

from .models import LoanCategory, LoanPolicy


class LoanRequestForm(forms.Form):
    employee = forms.ModelChoiceField(queryset=Employee.objects.none(), label="Collaborateur")
    category = forms.ChoiceField(choices=LoanCategory.choices, label="Nature")
    amount = forms.DecimalField(label="Montant demandé (FCFA)", min_value=1, max_digits=14, decimal_places=0)
    duration_months = forms.IntegerField(label="Nombre d'échéances mensuelles (prêt)", min_value=1, max_value=60, required=False, initial=12)
    deferral_months = forms.IntegerField(label="Différé (mois, prêt)", min_value=0, max_value=24, required=False, initial=0)
    purpose = forms.CharField(label="Objet / motif", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        qs = rbac.scope_queryset(user, "loans.create", Employee.objects.filter(status="active"), entity="home_entity", department="department", employee="pk") if user else Employee.objects.none()
        self.fields["employee"].queryset = qs
        if user is not None and getattr(user, "employee_id", None):
            self.initial.setdefault("employee", user.employee_id)


class GrantForm(forms.Form):
    signed_on = forms.DateField(label="Contrat et autorisation de retenue signés le", widget=forms.DateInput(attrs={"type": "date"}))
    disbursed_on = forms.DateField(label="Fonds versés le", widget=forms.DateInput(attrs={"type": "date"}))
    disbursement_reference = forms.CharField(label="Preuve de virement (référence)", max_length=100)
    first_due_period = forms.DateField(label="Première retenue (laisser vide : automatique)", required=False, widget=forms.DateInput(attrs={"type": "date"}))


class RepaymentForm(forms.Form):
    amount = forms.DecimalField(label="Montant (FCFA)", min_value=1, max_digits=14, decimal_places=0)
    date = forms.DateField(label="Date", widget=forms.DateInput(attrs={"type": "date"}))
    mode = forms.ChoiceField(label="Mode", choices=[("direct", "Versement direct"), ("payroll", "Retenue sur salaire"), ("settlement", "Solde de tout compte")])
    note = forms.CharField(label="Référence / note", required=False, max_length=300)


class PolicyForm(forms.ModelForm):
    class Meta:
        model = LoanPolicy
        fields = [
            "min_seniority_months", "min_remaining_contract_months", "prior_loan_rule", "max_net_salary_months", "max_base_salary_pct",
            "min_days_worked_in_month", "annual_interest_pct", "setup_fee", "max_deferral_months", "max_duration_months",
            "max_installment_pct_net", "interest_method", "required_proofs", "source",
        ]
