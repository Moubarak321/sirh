"""Prêts au personnel et acomptes sur salaire (manuel RH ESA-MRH-01 v10.4 §8.6 et §8.9).

Les conditions (ancienneté, plafonds, taux, frais, différé, durée, quote-part de l'échéance) sont des DONNÉES :
``LoanPolicy`` datée par catégorie, modifiable sans code. Les valeurs de départ sont celles du manuel, marquées « à valider ».
"""
from decimal import Decimal

from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import RangeOperators
from django.db import models
from django.db.models import F, Func, Q, Value
from django.urls import reverse
from simple_history.models import HistoricalRecords

from apps.core.models import BaseModel, Sequence

MONEY = dict(max_digits=14, decimal_places=2)


class LoanCategory(models.TextChoices):
    STUDENT = "student", "Prêt étudiant"
    SCHOOL = "school", "Prêt scolaire"
    OTHER = "other", "Autre prêt"
    ADVANCE = "advance", "Acompte sur salaire"


class PriorLoanRule(models.TextChoices):
    NONE = "none", "Aucune condition"
    IN_PROGRESS = "none_in_progress", "Aucun prêt en cours"
    IN_PROGRESS_OR_PREVIOUS_YEAR = "none_in_progress_or_previous_year", "Aucun prêt en cours ni l'année précédente"


class InterestMethod(models.TextChoices):
    ANNUITY = "annuity", "Mensualités constantes (intérêts sur capital restant dû)"
    SIMPLE = "simple", "Intérêts simples répartis (capital linéaire)"


def _date_range(lower, upper):
    return Func(F(lower), F(upper), Value("[]"), function="daterange")


class LoanPolicy(BaseModel):
    category = models.CharField("catégorie", max_length=10, choices=LoanCategory.choices)
    valid_from = models.DateField("en vigueur le")
    valid_to = models.DateField("jusqu'au", null=True, blank=True)
    min_seniority_months = models.PositiveSmallIntegerField("ancienneté minimale (mois)", default=0)
    min_remaining_contract_months = models.PositiveSmallIntegerField("durée restante du contrat (mois)", default=0)
    prior_loan_rule = models.CharField("antériorité", max_length=40, choices=PriorLoanRule.choices, default=PriorLoanRule.NONE)
    max_net_salary_months = models.DecimalField("plafond (mois de salaire net)", null=True, blank=True, max_digits=4, decimal_places=2)
    max_base_salary_pct = models.DecimalField("plafond (% du salaire de base)", null=True, blank=True, max_digits=5, decimal_places=2)
    min_days_worked_in_month = models.PositiveSmallIntegerField("jours de travail effectif requis dans le mois", null=True, blank=True)
    annual_interest_pct = models.DecimalField("taux d'intérêt annuel (%)", max_digits=5, decimal_places=2, default=0)
    setup_fee = models.DecimalField("frais de mise en place", default=0, **MONEY)
    max_deferral_months = models.PositiveSmallIntegerField("différé maximal (mois)", default=0)
    max_duration_months = models.PositiveSmallIntegerField("durée maximale (mois, différé inclus)", default=1)
    max_installment_pct_net = models.DecimalField("échéance maximale (% du salaire net)", null=True, blank=True, max_digits=5, decimal_places=2)
    interest_method = models.CharField("méthode d'intérêt", max_length=10, choices=InterestMethod.choices, default=InterestMethod.ANNUITY)
    required_proofs = models.CharField("justificatifs", max_length=300, blank=True)
    source = models.CharField("source", max_length=300, blank=True)
    validated_by = models.ForeignKey("accounts.User", on_delete=models.PROTECT, null=True, blank=True, editable=False, related_name="+")
    validated_at = models.DateTimeField(null=True, blank=True, editable=False)

    history = HistoricalRecords()

    class Meta:
        ordering = ["category", "-valid_from"]
        verbose_name = "politique de prêt"
        constraints = [
            models.CheckConstraint(condition=Q(valid_to__isnull=True) | Q(valid_to__gte=F("valid_from")), name="loanpolicy_valid_period"),
            ExclusionConstraint(
                name="loanpolicy_no_overlap_per_category",
                expressions=[(_date_range("valid_from", "valid_to"), RangeOperators.OVERLAPS), ("category", RangeOperators.EQUAL)],
                condition=Q(archived_at__isnull=True),
            ),
        ]

    def __str__(self):
        return f"{self.get_category_display()} dès {self.valid_from}"

    @property
    def is_validated(self):
        return self.validated_at is not None


class LoanStatus(models.TextChoices):
    REQUESTED = "requested", "En cours d'instruction"
    APPROVED = "approved", "Approuvé (à décaisser)"
    REJECTED = "rejected", "Refusé"
    ACTIVE = "active", "En remboursement"
    SETTLED = "settled", "Soldé"
    CANCELLED = "cancelled", "Annulé"


def next_loan_number(category, year):
    prefix = "AC" if category == LoanCategory.ADVANCE else "PR"
    return f"{prefix}-{year}-{Sequence.next(f'loan_{prefix}_{year}'):04d}"


class Loan(BaseModel):
    number = models.CharField("numéro", max_length=30, unique=True, blank=True)
    employee = models.ForeignKey("employees.Employee", on_delete=models.PROTECT, related_name="loans", verbose_name="employé")
    category = models.CharField("catégorie", max_length=10, choices=LoanCategory.choices)
    policy = models.ForeignKey(LoanPolicy, on_delete=models.PROTECT, related_name="loans")
    contract = models.ForeignKey("contracts.Contract", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    requested_amount = models.DecimalField("montant demandé", **MONEY)
    granted_amount = models.DecimalField("montant accordé", null=True, blank=True, **MONEY)
    duration_months = models.PositiveSmallIntegerField("nombre d'échéances")
    deferral_months = models.PositiveSmallIntegerField("différé (mois)", default=0)
    purpose = models.TextField("objet / motif", blank=True)
    # instantanés des conditions au moment de la demande
    annual_rate_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    setup_fee = models.DecimalField(default=0, **MONEY)
    interest_method = models.CharField(max_length=10, choices=InterestMethod.choices, default=InterestMethod.ANNUITY)
    # références saisies par le RRH (le net n'est connu qu'avec la paie, étape 4c)
    net_salary_reference = models.DecimalField("salaire net de référence", null=True, blank=True, **MONEY)
    base_salary_reference = models.DecimalField("salaire de base de référence", null=True, blank=True, **MONEY)
    status = models.CharField(max_length=10, choices=LoanStatus.choices, default=LoanStatus.REQUESTED, db_index=True)
    approval = models.OneToOneField("core.ApprovalRequest", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    requested_on = models.DateField()
    approved_at = models.DateTimeField(null=True, blank=True)
    signed_on = models.DateField("contrat et autorisation de retenue signés le", null=True, blank=True)
    disbursed_on = models.DateField("fonds versés le", null=True, blank=True)
    disbursement_reference = models.CharField("preuve de virement", max_length=100, blank=True)
    first_due_period = models.DateField("première retenue (mois)", null=True, blank=True)
    cancel_reason = models.CharField(max_length=300, blank=True)

    history = HistoricalRecords()

    class Meta:
        ordering = ["-requested_on", "-id"]
        verbose_name = "prêt / acompte"
        constraints = [
            models.CheckConstraint(condition=Q(requested_amount__gt=0), name="loan_positive_amount"),
            models.CheckConstraint(condition=Q(duration_months__gte=1), name="loan_at_least_one_installment"),
        ]

    def __str__(self):
        return f"{self.number} — {self.get_category_display()}"

    def get_absolute_url(self):
        return reverse("loans:detail", args=[self.pk])

    def get_rbac_context(self):
        return self.employee.get_rbac_context()

    @property
    def net_disbursed(self):
        """Montant effectivement versé : montant accordé moins les frais de mise en place (traitement à valider RH/compta)."""
        if self.granted_amount is None:
            return None
        return self.granted_amount - (self.setup_fee or Decimal("0"))

    # --- rappels du moteur d'approbation ---
    def before_decision(self, actor, request, decision, data):
        from .services import before_decision

        before_decision(self, request, decision, data)

    def approval_approved(self, actor):
        from .services import finalize_approved

        finalize_approved(self)

    def approval_refused(self, actor, comment):
        self.status = LoanStatus.REJECTED
        self.save(update_fields=["status", "updated_at"])

    def approval_cancelled(self, actor):
        self.status = LoanStatus.CANCELLED
        self.save(update_fields=["status", "updated_at"])


class InstallmentStatus(models.TextChoices):
    PLANNED = "planned", "À venir"
    PAID = "paid", "Payée"


class LoanInstallment(BaseModel):
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, related_name="installments")
    number = models.PositiveSmallIntegerField()
    due_period = models.DateField("mois de retenue")
    principal = models.DecimalField(**MONEY)
    interest = models.DecimalField(**MONEY)
    amount = models.DecimalField(**MONEY)
    paid_amount = models.DecimalField(default=0, **MONEY)
    status = models.CharField(max_length=10, choices=InstallmentStatus.choices, default=InstallmentStatus.PLANNED)

    class Meta:
        ordering = ["loan", "number"]
        verbose_name = "échéance"
        constraints = [
            models.UniqueConstraint(fields=["loan", "number"], condition=Q(archived_at__isnull=True), name="uniq_installment_number"),
        ]

    def __str__(self):
        return f"{self.loan.number} #{self.number} {self.due_period:%m/%Y}"

    @property
    def remaining(self):
        return self.amount - self.paid_amount

    def get_rbac_context(self):
        return self.loan.get_rbac_context()


class RepaymentMode(models.TextChoices):
    PAYROLL = "payroll", "Retenue sur salaire"
    DIRECT = "direct", "Versement direct"
    SETTLEMENT = "settlement", "Solde de tout compte"


class LoanRepayment(BaseModel):
    loan = models.ForeignKey(Loan, on_delete=models.PROTECT, related_name="repayments")
    date = models.DateField()
    amount = models.DecimalField(**MONEY)
    mode = models.CharField(max_length=12, choices=RepaymentMode.choices, default=RepaymentMode.DIRECT)
    period = models.DateField("mois de paie", null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["date", "id"]
        verbose_name = "remboursement"
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="repayment_positive")]

    def get_rbac_context(self):
        return self.loan.get_rbac_context()
