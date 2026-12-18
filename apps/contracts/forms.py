from django import forms

from apps.accounts import rbac
from apps.core.models import Client, Department, Entity
from apps.employees.models import Employee

from .models import Assignment, AssignmentNature, Contract, SalaryMode

DATE = lambda: forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")  # noqa: E731
MODE_CHOICES = [("", "— inchangé —")] + list(SalaryMode.choices)


def _employees_for(user, code):
    qs = Employee.objects.exclude(status="exited")
    return rbac.scope_queryset(user, code, qs, entity="home_entity", department="department", employee="pk")


class ContractForm(forms.ModelForm):
    class Meta:
        model = Contract
        fields = ["employee", "contract_type", "legal_employer", "managing_entity", "client", "position",
                  "start_date", "end_date", "trial_end_date", "notes"]
        widgets = {
            "start_date": DATE(), "end_date": DATE(), "trial_end_date": DATE(), "notes": forms.Textarea(attrs={"rows": 2}),
        }
        help_texts = {
            "legal_employer": "Entité qui emploie juridiquement le collaborateur.",
            "managing_entity": "Entité qui le gère au quotidien (peut différer de l'employeur juridique).",
            "client": "Obligatoire pour le portage et l'intérim.",
            "trial_end_date": "Saisie par contrat : aucune durée n'est imposée par le système.",
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        code = "contracts.update" if self.instance.pk else "contracts.create"
        self.fields["employee"].queryset = _employees_for(user, code) if user else Employee.objects.none()
        if self.instance.pk:
            self.fields["employee"].disabled = True
            self.fields["employee"].queryset = Employee.all_objects.filter(pk=self.instance.employee_id)
        entities = Entity.objects.filter(is_active=True)
        self.fields["legal_employer"].queryset = entities
        self.fields["managing_entity"].queryset = entities
        self.fields["client"].queryset = Client.objects.filter(is_active=True)
        self.fields["client"].required = False


class SalaryForm(forms.Form):
    valid_from = forms.DateField(label="Valable à partir du", widget=DATE())
    mode = forms.ChoiceField(label="Mode", choices=SalaryMode.choices)
    base_salary = forms.DecimalField(label="Salaire de base (brut)", required=False, min_value=0, decimal_places=2, max_digits=14)
    negotiated_net = forms.DecimalField(label="Net négocié", required=False, min_value=0, decimal_places=2, max_digits=14)


class EndContractForm(forms.Form):
    ended_on = forms.DateField(label="Date de fin effective", widget=DATE())
    reason = forms.CharField(label="Motif", max_length=200, required=False)


class RenewForm(forms.Form):
    new_end_date = forms.DateField(label="Nouvelle date de fin", widget=DATE())
    new_start_date = forms.DateField(label="Début (défaut : lendemain de la fin)", required=False, widget=DATE())
    position = forms.CharField(label="Poste (défaut : inchangé)", max_length=150, required=False)
    mode = forms.ChoiceField(label="Nouvelle rémunération", choices=[("", "— reconduire la dernière —")] + list(SalaryMode.choices), required=False)
    base_salary = forms.DecimalField(label="Salaire de base", required=False, min_value=0, decimal_places=2, max_digits=14)
    negotiated_net = forms.DecimalField(label="Net négocié", required=False, min_value=0, decimal_places=2, max_digits=14)

    def clean(self):
        data = super().clean()
        mode = data.get("mode")
        if mode == SalaryMode.GROSS and data.get("base_salary") is None:
            self.add_error("base_salary", "Obligatoire en mode brut.")
        if mode == SalaryMode.NET and data.get("negotiated_net") is None:
            self.add_error("negotiated_net", "Obligatoire en mode net.")
        return data


class SuspendForm(forms.Form):
    start_date = forms.DateField(label="Début", widget=DATE())
    end_date = forms.DateField(label="Fin (si connue)", required=False, widget=DATE())
    reason = forms.CharField(label="Motif", max_length=200)
    is_paid = forms.BooleanField(label="Rémunérée", required=False)


class EndSuspensionForm(forms.Form):
    end_date = forms.DateField(label="Fin de la suspension", widget=DATE())


class AmendmentForm(forms.Form):
    effective_date = forms.DateField(label="Date d'effet", widget=DATE())
    subject = forms.CharField(label="Objet de l'avenant", max_length=200)
    end_date = forms.DateField(label="Nouvelle date de fin", required=False, widget=DATE())
    trial_end_date = forms.DateField(label="Nouvelle fin de période d'essai", required=False, widget=DATE())
    position = forms.CharField(label="Nouveau poste", max_length=150, required=False)
    managing_entity = forms.ModelChoiceField(label="Nouvelle entité de gestion", queryset=Entity.objects.filter(is_active=True), required=False)
    client = forms.ModelChoiceField(label="Nouveau client", queryset=Client.objects.filter(is_active=True), required=False)
    mode = forms.ChoiceField(label="Rémunération", choices=MODE_CHOICES, required=False)
    base_salary = forms.DecimalField(label="Salaire de base", required=False, min_value=0, decimal_places=2, max_digits=14)
    negotiated_net = forms.DecimalField(label="Net négocié", required=False, min_value=0, decimal_places=2, max_digits=14)
    salary_valid_from = forms.DateField(label="Rémunération valable dès (défaut : date d'effet)", required=False, widget=DATE())

    def __init__(self, *args, can_salary=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_salary:
            for name in ("mode", "base_salary", "negotiated_net", "salary_valid_from"):
                del self.fields[name]

    def clean(self):
        data = super().clean()
        mode = data.get("mode")
        if mode == SalaryMode.GROSS and data.get("base_salary") is None:
            self.add_error("base_salary", "Obligatoire en mode brut.")
        if mode == SalaryMode.NET and data.get("negotiated_net") is None:
            self.add_error("negotiated_net", "Obligatoire en mode net.")
        return data


class AssignmentForm(forms.ModelForm):
    class Meta:
        model = Assignment
        fields = ["employee", "nature", "entity", "client", "department", "contract", "title", "description", "start_date", "end_date"]
        widgets = {"start_date": DATE(), "end_date": DATE(), "description": forms.Textarea(attrs={"rows": 2})}
        help_texts = {"end_date": "Laissez vide si la fin n'est pas connue."}

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = _employees_for(user, "contracts.update") if user else Employee.objects.none()
        self.fields["entity"].queryset = Entity.objects.filter(is_active=True)
        self.fields["client"].queryset = Client.objects.filter(is_active=True)
        self.fields["department"].queryset = Department.objects.select_related("entity")
        self.fields["contract"].queryset = Contract.objects.filter(status__in=["active", "suspended"]).select_related("employee")
        for name in ("entity", "client", "department", "contract", "end_date"):
            self.fields[name].required = False

    def _get_validation_exclusions(self):
        # La contrainte d'exclusion (pas de chevauchement) a une condition sur ``archived_at``, champ non éditable :
        # Django l'exclurait de la validation du formulaire et la contrainte lèverait une FieldError.
        exclude = super()._get_validation_exclusions()
        exclude.discard("archived_at")
        return exclude
