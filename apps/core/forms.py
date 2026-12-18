from django import forms

from .models import Department, Entity


class EntityForm(forms.ModelForm):
    class Meta:
        model = Entity
        fields = ["code", "name", "legal_name", "logo", "address", "phone", "email", "tax_id",
                  "trade_register", "cnss_employer_number", "is_active"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def clean_code(self):
        code = self.cleaned_data["code"].lower()
        clash = Entity.all_objects.filter(code=code).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("Ce code est déjà utilisé (y compris par une entité archivée).")
        return code


class DepartmentForm(forms.ModelForm):
    class Meta:
        model = Department
        fields = ["entity", "parent", "name", "kind"]

    def __init__(self, *args, entities=None, **kwargs):
        super().__init__(*args, **kwargs)
        if entities is not None:
            self.fields["entity"].queryset = entities
        self.fields["parent"].queryset = Department.objects.select_related("entity")
        self.fields["parent"].required = False


from .models import Client, ClientContact  # noqa: E402


class ClientForm(forms.ModelForm):
    class Meta:
        model = Client
        fields = ["code", "name", "tax_id", "trade_register", "address", "phone", "email",
                  "payment_terms_days", "vat_applicable", "is_active", "notes"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2}), "notes": forms.Textarea(attrs={"rows": 3})}

    def clean_code(self):
        code = self.cleaned_data["code"].lower()
        if Client.all_objects.filter(code=code).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ce code est déjà utilisé (y compris par un client archivé).")
        return code


class ClientContactForm(forms.ModelForm):
    class Meta:
        model = ClientContact
        fields = ["name", "role", "email", "phone", "is_primary"]
