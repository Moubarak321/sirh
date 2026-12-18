"""Contrats de travail et de prestation, historique salarial daté, avenants, suspensions et affectations.

Distinction fondamentale (cahier des charges §3.3) portée par le contrat :
  - ``legal_employer``   : entité qui est l'employeur juridique ;
  - ``managing_entity``  : entité qui gère le collaborateur au quotidien ;
  - ``client``           : entreprise bénéficiaire de la prestation (portage, intérim).
"""
from decimal import Decimal

from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import RangeOperators
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Func, Q, Value
from simple_history.models import HistoricalRecords

from apps.core.models import BaseModel, Sequence


class ContractType(models.TextChoices):
    CDI = "cdi", "CDI"
    CDD = "cdd", "CDD"
    INTERN = "intern", "Contrat de stage"
    SERVICE = "service", "Contrat de prestation"
    PORTAGE = "portage", "Contrat de portage"
    TEMP = "temp", "Contrat d'intérim"


# Contrats de travail ou assimilés : deux d'entre eux ne peuvent pas être en vigueur en même temps pour un employé.
EMPLOYMENT_TYPES = {ContractType.CDI, ContractType.CDD, ContractType.INTERN, ContractType.PORTAGE, ContractType.TEMP}
FIXED_TERM_TYPES = {ContractType.CDD, ContractType.INTERN, ContractType.TEMP}  # date de fin obligatoire
CLIENT_TYPES = {ContractType.PORTAGE, ContractType.TEMP}  # client bénéficiaire obligatoire
SALARIED_TYPES = EMPLOYMENT_TYPES  # une rémunération est exigée avant validation


class ContractStatus(models.TextChoices):
    DRAFT = "draft", "Brouillon"
    ACTIVE = "active", "En cours"
    SUSPENDED = "suspended", "Suspendu"
    ENDED = "ended", "Terminé"
    RENEWED = "renewed", "Renouvelé"


def next_contract_number(year):
    return f"CT-{year}-{Sequence.next(f'contract_{year}'):04d}"


def _date_range(lower, upper):
    return Func(F(lower), F(upper), Value("[]"), function="daterange")


class Contract(BaseModel):
    """Contrat. Brouillon modifiable librement ; une fois validé, toute évolution passe par un avenant."""

    number = models.CharField("numéro", max_length=30, unique=True, blank=True)
    employee = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="contracts", verbose_name="employé")
    contract_type = models.CharField("type de contrat", max_length=20, choices=ContractType.choices)
    legal_employer = models.ForeignKey("core.Entity", on_delete=models.PROTECT, related_name="+", verbose_name="employeur juridique")
    managing_entity = models.ForeignKey("core.Entity", on_delete=models.PROTECT, related_name="+", verbose_name="entité de gestion")
    client = models.ForeignKey(
        "core.Client", on_delete=models.PROTECT, null=True, blank=True, related_name="contracts", verbose_name="client bénéficiaire",
    )
    position = models.CharField("poste", max_length=150, blank=True)
    start_date = models.DateField("date de début")
    end_date = models.DateField("date de fin", null=True, blank=True)
    trial_end_date = models.DateField("fin de période d'essai", null=True, blank=True)
    status = models.CharField("statut", max_length=12, choices=ContractStatus.choices, default=ContractStatus.DRAFT)
    renews = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="renewals", verbose_name="renouvelle")
    ended_on = models.DateField("date de fin effective", null=True, blank=True)
    end_reason = models.CharField("motif de fin", max_length=200, blank=True)
    notes = models.TextField("notes", blank=True)
    activated_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, blank=True, editable=False, related_name="+")
    activated_at = models.DateTimeField(null=True, blank=True, editable=False)

    history = HistoricalRecords()

    class Meta:
        ordering = ["-start_date", "-id"]
        verbose_name = "contrat"
        indexes = [models.Index(fields=["status", "end_date"]), models.Index(fields=["employee", "status"])]
        constraints = [
            models.CheckConstraint(condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")), name="contract_end_after_start"),
            models.CheckConstraint(
                condition=Q(trial_end_date__isnull=True) | Q(trial_end_date__gte=F("start_date")), name="contract_trial_after_start",
            ),
            models.CheckConstraint(
                condition=~Q(contract_type__in=[ContractType.PORTAGE, ContractType.TEMP]) | Q(client__isnull=False),
                name="contract_client_required_for_portage_temp",
            ),
            models.CheckConstraint(
                condition=~Q(contract_type=ContractType.CDI) | Q(end_date__isnull=True), name="contract_cdi_has_no_end_date",
            ),
            models.CheckConstraint(
                condition=Q(contract_type__in=[ContractType.CDI, ContractType.SERVICE, ContractType.PORTAGE]) | Q(end_date__isnull=False),
                name="contract_fixed_term_has_end_date",
            ),
        ]

    def __str__(self):
        return f"{self.number} — {self.get_contract_type_display()}"

    def get_rbac_context(self):
        emp = self.employee
        return {
            "entity_ids": {self.managing_entity_id, self.legal_employer_id, emp.home_entity_id},
            "department_id": emp.department_id,
            "employee_id": emp.pk,
        }

    def save(self, *args, **kwargs):
        if not self.number:
            self.number = next_contract_number(self.start_date.year if self.start_date else 0)
        super().save(*args, **kwargs)

    @property
    def is_open(self):
        return self.status in (ContractStatus.ACTIVE, ContractStatus.SUSPENDED)

    def clean(self):
        super().clean()
        errors = {}
        ctype = self.contract_type
        if ctype in CLIENT_TYPES and not self.client_id:
            errors["client"] = "Le client bénéficiaire est obligatoire pour un contrat de portage ou d'intérim."
        if ctype == ContractType.CDI and self.end_date:
            errors["end_date"] = "Un CDI n'a pas de date de fin."
        if ctype in FIXED_TERM_TYPES and not self.end_date:
            errors["end_date"] = "La date de fin est obligatoire pour ce type de contrat."
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = "La date de fin ne peut pas précéder la date de début."
        if self.start_date and self.trial_end_date:
            if self.trial_end_date < self.start_date:
                errors["trial_end_date"] = "La fin de période d'essai ne peut pas précéder le début du contrat."
            elif self.end_date and self.trial_end_date > self.end_date:
                errors["trial_end_date"] = "La période d'essai ne peut pas dépasser la fin du contrat."
        if self.employee_id and self.employee.status == "exited" and not self.pk:
            errors["employee"] = "Cet employé est enregistré comme sorti."
        if errors:
            raise ValidationError(errors)


class SalaryMode(models.TextChoices):
    GROSS = "gross", "Salaire brut"
    NET = "net_negotiated", "Salaire net négocié"


MONEY = dict(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])


class SalaryTerm(BaseModel):
    """Rémunération contractuelle datée. Les périodes d'un même contrat ne peuvent pas se chevaucher (contrainte en base).

    Donnée sensible : lecture et écriture exigent ``employees.view_salary``.
    Le net négocié est converti en brut par le moteur de paie (étape 4c), jamais ici.
    """

    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="salary_terms")
    valid_from = models.DateField("valable à partir du")
    valid_to = models.DateField("valable jusqu'au", null=True, blank=True)
    mode = models.CharField("mode", max_length=20, choices=SalaryMode.choices, default=SalaryMode.GROSS)
    base_salary = models.DecimalField("salaire de base (brut)", null=True, blank=True, **MONEY)
    negotiated_net = models.DecimalField("net négocié", null=True, blank=True, **MONEY)
    currency = models.CharField("devise", max_length=3, default="XOF")

    history = HistoricalRecords()
    sensitive_audit_fields = ("base_salary", "negotiated_net")

    class Meta:
        ordering = ["-valid_from"]
        verbose_name = "rémunération"
        constraints = [
            models.CheckConstraint(condition=Q(valid_to__isnull=True) | Q(valid_to__gte=F("valid_from")), name="salary_valid_period"),
            models.CheckConstraint(
                condition=~Q(mode=SalaryMode.GROSS) | Q(base_salary__isnull=False), name="salary_gross_needs_base",
            ),
            models.CheckConstraint(
                condition=~Q(mode=SalaryMode.NET) | Q(negotiated_net__isnull=False), name="salary_net_needs_net",
            ),
            ExclusionConstraint(
                name="salary_no_overlap_per_contract",
                expressions=[(_date_range("valid_from", "valid_to"), RangeOperators.OVERLAPS), ("contract", RangeOperators.EQUAL)],
                condition=Q(archived_at__isnull=True),
            ),
        ]

    def __str__(self):
        return f"{self.contract.number} {self.valid_from}"

    def get_rbac_context(self):
        return self.contract.get_rbac_context()

    def clean(self):
        super().clean()
        if self.mode == SalaryMode.GROSS and self.base_salary is None:
            raise ValidationError({"base_salary": "Le salaire de base est obligatoire en mode brut."})
        if self.mode == SalaryMode.NET and self.negotiated_net is None:
            raise ValidationError({"negotiated_net": "Le net négocié est obligatoire en mode net."})


class ContractAmendment(BaseModel):
    """Avenant : trace d'une modification d'un contrat validé (anciennes et nouvelles valeurs)."""

    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="amendments")
    effective_date = models.DateField("date d'effet")
    subject = models.CharField("objet", max_length=200)
    changes = models.JSONField("modifications", default=dict)
    document = models.ForeignKey(
        "employees.EmployeeDocument", on_delete=models.PROTECT, null=True, blank=True, related_name="+", verbose_name="document signé",
    )

    class Meta:
        ordering = ["-effective_date", "-id"]
        verbose_name = "avenant"

    def __str__(self):
        return f"Avenant {self.contract.number} ({self.effective_date})"

    def get_rbac_context(self):
        return self.contract.get_rbac_context()


class ContractSuspension(BaseModel):
    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="suspensions")
    start_date = models.DateField("début")
    end_date = models.DateField("fin", null=True, blank=True)
    reason = models.CharField("motif", max_length=200)
    is_paid = models.BooleanField("rémunérée", default=False)

    class Meta:
        ordering = ["-start_date"]
        verbose_name = "suspension de contrat"
        constraints = [
            models.CheckConstraint(condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")), name="suspension_valid_period"),
        ]

    def __str__(self):
        return f"Suspension {self.contract.number} {self.start_date}"

    def get_rbac_context(self):
        return self.contract.get_rbac_context()


class AssignmentNature(models.TextChoices):
    INTERNAL = "internal", "Affectation interne"
    CLIENT = "client_mission", "Mission chez un client"


class Assignment(BaseModel):
    """Affectation d'un employé : à une entité interne, ou chez un client (portage, intérim).

    Un employé n'a qu'une affectation à la fois (contrainte d'exclusion en base) ; l'historique est conservé.
    """

    employee = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="assignments")
    nature = models.CharField("nature", max_length=20, choices=AssignmentNature.choices, default=AssignmentNature.INTERNAL)
    entity = models.ForeignKey("core.Entity", on_delete=models.PROTECT, null=True, blank=True, related_name="+", verbose_name="entité")
    client = models.ForeignKey("core.Client", on_delete=models.PROTECT, null=True, blank=True, related_name="assignments", verbose_name="client")
    department = models.ForeignKey("core.Department", on_delete=models.PROTECT, null=True, blank=True, related_name="+", verbose_name="département")
    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, null=True, blank=True, related_name="assignments", verbose_name="contrat")
    title = models.CharField("poste / mission", max_length=200, blank=True)
    description = models.TextField("description", blank=True)
    start_date = models.DateField("début")
    end_date = models.DateField("fin", null=True, blank=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ["-start_date", "-id"]
        verbose_name = "affectation"
        constraints = [
            models.CheckConstraint(condition=Q(end_date__isnull=True) | Q(end_date__gte=F("start_date")), name="assignment_valid_period"),
            models.CheckConstraint(
                condition=(
                    Q(nature=AssignmentNature.INTERNAL, entity__isnull=False, client__isnull=True)
                    | Q(nature=AssignmentNature.CLIENT, client__isnull=False)
                ),
                name="assignment_target_consistent",
            ),
            ExclusionConstraint(
                name="assignment_no_overlap_per_employee",
                expressions=[(_date_range("start_date", "end_date"), RangeOperators.OVERLAPS), ("employee", RangeOperators.EQUAL)],
                condition=Q(archived_at__isnull=True),
            ),
        ]

    def __str__(self):
        target = self.client.name if self.client_id else (self.entity.name if self.entity_id else "—")
        return f"{self.employee.full_name} → {target}"

    def get_rbac_context(self):
        emp = self.employee
        ids = {emp.home_entity_id}
        if self.entity_id:
            ids.add(self.entity_id)
        return {"entity_ids": ids, "department_id": emp.department_id, "employee_id": emp.pk}

    def clean(self):
        super().clean()
        errors = {}
        if self.nature == AssignmentNature.INTERNAL:
            if not self.entity_id:
                errors["entity"] = "L'entité est obligatoire pour une affectation interne."
            if self.client_id:
                errors["client"] = "Une affectation interne n'a pas de client."
        elif not self.client_id:
            errors["client"] = "Le client est obligatoire pour une mission chez un client."
        if self.department_id and self.entity_id and self.department.entity_id != self.entity_id:
            errors["department"] = "Le département doit appartenir à l'entité."
        if self.contract_id and self.contract.employee_id != self.employee_id:
            errors["contract"] = "Ce contrat n'appartient pas à cet employé."
        if errors:
            raise ValidationError(errors)
