import datetime

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View
from django.views.generic import ListView

from apps.accounts import rbac
from apps.accounts.mixins import RbacRequiredMixin
from apps.core import approvals

from . import eligibility, services
from .forms import GrantForm, LoanRequestForm, PolicyForm, RepaymentForm
from .models import Loan, LoanCategory, LoanPolicy, LoanStatus

SCOPE = {"entity": "employee__home_entity", "department": "employee__department", "employee": "employee"}


def flash_errors(request, exc):
    for m in (exc.messages if hasattr(exc, "messages") else [str(exc)]):
        messages.error(request, m)


def form_errors(form):
    return ValidationError([e for errs in form.errors.values() for e in errs])


class LoanListView(RbacRequiredMixin, ListView):
    permission_required = "loans.view"
    scope_lookups = SCOPE
    paginate_by = 25
    template_name = "loans/loan_list.html"

    def get_queryset(self):
        g = self.request.GET
        self.queryset = Loan.objects.select_related("employee")
        qs = super().get_queryset()
        if g.get("q", "").strip():
            q = g["q"].strip()
            qs = qs.filter(Q(number__icontains=q) | Q(employee__last_name__icontains=q) | Q(employee__first_names__icontains=q))
        if g.get("status"):
            qs = qs.filter(status=g["status"])
        if g.get("category"):
            qs = qs.filter(category=g["category"])
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(filters=self.request.GET, statuses=LoanStatus.choices, categories=LoanCategory.choices,
                   can_create=rbac.has_perm(self.request.user, "loans.create"))
        return ctx


class LoanRequestView(RbacRequiredMixin, View):
    permission_required = "loans.create"

    def get(self, request):
        return render(request, "loans/request_form.html", {"form": LoanRequestForm(user=request.user), "policies": self._policies()})

    def post(self, request):
        form = LoanRequestForm(request.POST, user=request.user)
        if form.is_valid():
            d = form.cleaned_data
            try:
                loan = services.request_loan(
                    request.user, d["employee"], d["category"], d["amount"], duration_months=d["duration_months"] or 1,
                    deferral_months=d["deferral_months"] or 0, purpose=d["purpose"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Demande enregistrée : instruction en cours.")
                return redirect("loans:detail", pk=loan.pk)
        return render(request, "loans/request_form.html", {"form": form, "policies": self._policies()})

    @staticmethod
    def _policies():
        return [services.policy_for(c) for c in LoanCategory.values if services.policy_for(c)]


class LoanDetailView(RbacRequiredMixin, View):
    permission_required = "loans.view"

    def get(self, request, pk):
        loan = get_object_or_404(Loan.all_objects.select_related("employee", "policy", "approval__flow"), pk=pk)
        rbac.require(request.user, "loans.view", loan)
        u = request.user
        approval = loan.approval
        step = approval.current_step() if approval else None
        installments = list(loan.installments.all()) if loan.status in (LoanStatus.ACTIVE, LoanStatus.SETTLED) else None
        schedule = None
        if installments is None and loan.status in (LoanStatus.REQUESTED, LoanStatus.APPROVED):
            schedule = services.simulate(loan)
        hr = rbac.has_perm(u, "loans.validate", loan)
        own = getattr(u, "employee_id", None) == loan.employee_id
        return render(request, "loans/loan_detail.html", {
            "loan": loan, "checks": services.loan_checks(loan) if loan.status in (LoanStatus.REQUESTED, LoanStatus.APPROVED) else [],
            "approval": approval, "decisions": approval.decisions.select_related("decided_by") if approval else [],
            "current_step": step, "can_decide": bool(approval) and approvals.can_decide(u, approval),
            "first_step": bool(step and step.position == 1),
            "installments": installments, "schedule": schedule,
            "remaining_due": services.remaining_due(loan) if installments else None,
            "outstanding_principal": services.outstanding_principal(loan) if installments else None,
            "repayments": loan.repayments.all(),
            "can_grant": hr and loan.status == LoanStatus.APPROVED, "grant_form": GrantForm(),
            "can_repay": loan.status == LoanStatus.ACTIVE and (hr or rbac.has_perm(u, "loans.update", loan)),
            "repay_form": RepaymentForm(),
            "can_cancel": loan.status in (LoanStatus.REQUESTED, LoanStatus.APPROVED) and (hr or (own and loan.status == LoanStatus.REQUESTED)),
            "show_salary_refs": rbac.has_perm(u, "employees.view_salary", loan),
        })


class _LoanAction(RbacRequiredMixin, View):
    permission_required = "loans.view"
    http_method_names = ["post"]
    success = ""

    def post(self, request, pk):
        loan = get_object_or_404(Loan, pk=pk)
        try:
            self.run(request, loan)
        except ValidationError as exc:
            flash_errors(request, exc)
        else:
            messages.success(request, self.success)
        return redirect("loans:detail", pk=pk)


class LoanGrantView(_LoanAction):
    success = "Prêt décaissé : l'échéancier est en vigueur."

    def run(self, request, loan):
        form = GrantForm(request.POST)
        if not form.is_valid():
            raise form_errors(form)
        services.grant_loan(request.user, loan, **form.cleaned_data)


class RepaymentView(_LoanAction):
    success = "Remboursement enregistré."

    def run(self, request, loan):
        form = RepaymentForm(request.POST)
        if not form.is_valid():
            raise form_errors(form)
        d = form.cleaned_data
        services.record_repayment(request.user, loan, d["amount"], d["date"], mode=d["mode"], note=d["note"])


class LoanCancelView(_LoanAction):
    success = "Demande annulée."

    def run(self, request, loan):
        services.cancel_loan(request.user, loan, request.POST.get("reason", ""))


class PolicyListView(RbacRequiredMixin, View):
    permission_required = "loans.view"

    def get(self, request):
        return render(request, "loans/policies.html", {
            "policies": LoanPolicy.objects.all(), "can_edit": rbac.has_global_perm(request.user, "loans.validate"),
            "forms": {p.pk: PolicyForm(instance=p) for p in LoanPolicy.objects.all()},
        })


class PolicyUpdateView(RbacRequiredMixin, View):
    permission_required = "loans.validate"
    http_method_names = ["post"]

    def post(self, request, pk):
        policy = get_object_or_404(LoanPolicy, pk=pk)
        action = request.POST.get("action")
        try:
            if action == "validate":
                services.validate_policy(request.user, policy)
                messages.success(request, "Politique validée.")
            elif action == "new_version":
                services.new_policy_version(request.user, policy)
                messages.success(request, "Nouvelle version créée (à valider).")
            else:
                form = PolicyForm(request.POST, instance=policy)
                if not form.is_valid():
                    raise form_errors(form)
                services.update_policy(request.user, policy, **{k: v for k, v in form.cleaned_data.items()})
                messages.success(request, "Politique enregistrée.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("loans:policies")
