import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from apps.accounts import rbac
from apps.accounts.mixins import RbacRequiredMixin
from apps.core.models import Client, Entity

from . import alerts, services
from .forms import (
    AmendmentForm, AssignmentForm, ContractForm, EndContractForm, EndSuspensionForm, RenewForm, SalaryForm, SuspendForm,
)
from .models import Assignment, AssignmentNature, Contract, ContractStatus, ContractSuspension, ContractType

CONTRACT_SCOPE = alerts.CONTRACT_SCOPE
ASSIGNMENT_SCOPE = alerts.ASSIGNMENT_SCOPE


def flash_errors(request, exc):
    for m in (exc.messages if hasattr(exc, "messages") else [str(exc)]):
        messages.error(request, m)


def form_errors(form):
    return ValidationError([e for errs in form.errors.values() for e in errs])


class ContractListView(RbacRequiredMixin, ListView):
    permission_required = "contracts.view"
    scope_lookups = CONTRACT_SCOPE
    paginate_by = 25
    template_name = "contracts/contract_list.html"

    def get_queryset(self):
        g = self.request.GET
        self.queryset = Contract.objects.select_related("employee", "client", "legal_employer", "managing_entity")
        qs = super().get_queryset()
        if g.get("q", "").strip():
            q = g["q"].strip()
            qs = qs.filter(Q(number__icontains=q) | Q(employee__last_name__icontains=q) | Q(employee__first_names__icontains=q)
                           | Q(employee__matricule__icontains=q))
        for param, lookup in (("status", "status"), ("type", "contract_type"), ("client", "client_id")):
            if g.get(param):
                qs = qs.filter(**{lookup: g[param]})
        if g.get("entity"):
            qs = qs.filter(Q(legal_employer_id=g["entity"]) | Q(managing_entity_id=g["entity"]))
        if g.get("ending", "").isdigit():
            limit = timezone.localdate() + datetime.timedelta(days=int(g["ending"]))
            qs = qs.filter(status__in=["active", "suspended"], end_date__isnull=False, end_date__lte=limit)
        return qs

    def get_template_names(self):
        return ["contracts/_contract_table.html"] if self.request.headers.get("HX-Request") else [self.template_name]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        u = self.request.user
        ctx.update(
            filters=self.request.GET, statuses=ContractStatus.choices, types=ContractType.choices,
            entities=Entity.objects.filter(is_active=True), clients=Client.objects.filter(is_active=True),
            can_create=rbac.has_perm(u, "contracts.create"), alert_counts=alerts.alert_counts(u),
        )
        return ctx


class ContractDetailView(RbacRequiredMixin, DetailView):
    permission_required = "contracts.view"
    queryset = Contract.all_objects.select_related("employee", "client", "legal_employer", "managing_entity", "renews", "activated_by")
    template_name = "contracts/contract_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        u, c = self.request.user, self.object
        can_salary = rbac.has_perm(u, "employees.view_salary", c)
        can_validate = rbac.has_perm(u, "contracts.validate", c)
        can_update = rbac.has_perm(u, "contracts.update", c)
        ctx.update(
            can_salary=can_salary, can_validate=can_validate, can_update=can_update,
            can_archive=can_update,
            salary_terms=services.salary_terms_for(u, c) if can_salary else [],
            amendments=c.amendments.all(), suspensions=c.suspensions.all(), assignments=c.assignments.select_related("client", "entity"),
            renewals=c.renewals.all(),
            is_draft=c.status == ContractStatus.DRAFT, is_open=c.is_open,
            salary_form=SalaryForm(), end_form=EndContractForm(), renew_form=RenewForm(), suspend_form=SuspendForm(),
            amendment_form=AmendmentForm(can_salary=can_salary), suspension_end_form=EndSuspensionForm(),
        )
        return ctx


class _ContractFormMixin:
    form_class = ContractForm
    template_name = "contracts/contract_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        try:
            self.object = self.save(dict(form.cleaned_data))
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Contrat enregistré (brouillon).")
        return redirect("contracts:detail", pk=self.object.pk)


class ContractCreateView(_ContractFormMixin, RbacRequiredMixin, CreateView):
    permission_required = "contracts.create"
    model = Contract

    def get_initial(self):
        initial = super().get_initial()
        if self.request.GET.get("employee", "").isdigit():
            initial["employee"] = self.request.GET["employee"]
        return initial

    def save(self, fields):
        return services.create_contract(self.request.user, **fields)


class ContractUpdateView(_ContractFormMixin, RbacRequiredMixin, UpdateView):
    permission_required = "contracts.update"
    model = Contract

    def save(self, fields):
        fields.pop("employee", None)
        return services.update_contract(self.request.user, self.get_object(), **fields)


class _ContractAction(RbacRequiredMixin, View):
    """Action POST sur un contrat ; les droits sont contrôlés dans le service."""

    http_method_names = ["post"]
    permission_required = "contracts.view"
    success_message = ""

    def post(self, request, pk):
        contract = get_object_or_404(Contract.all_objects.select_related("employee"), pk=pk)
        try:
            result = self.run(request, contract)
        except ValidationError as exc:
            flash_errors(request, exc)
            return redirect("contracts:detail", pk=pk)
        messages.success(request, self.success_message)
        return redirect(self.redirect_to(contract, result))

    def redirect_to(self, contract, result):
        return reverse("contracts:detail", args=[contract.pk])


class ContractActivateView(_ContractAction):
    success_message = "Contrat validé : il est en cours."

    def run(self, request, contract):
        services.activate_contract(request.user, contract)


class ContractArchiveView(_ContractAction):
    success_message = "Brouillon archivé."

    def run(self, request, contract):
        services.archive_contract(request.user, contract)

    def redirect_to(self, contract, result):
        return reverse("contracts:list")


class ContractEndView(_ContractAction):
    success_message = "Contrat terminé."

    def run(self, request, contract):
        form = EndContractForm(request.POST)
        if not form.is_valid():
            raise form_errors(form)
        services.end_contract(request.user, contract, ended_on=form.cleaned_data["ended_on"], reason=form.cleaned_data["reason"])
        from apps.loans.services import outstanding_for_employee

        for loan, due in outstanding_for_employee(contract.employee):
            messages.warning(request, f"Prêt {loan.number} en cours : {due:,.0f} FCFA exigibles à la rupture du contrat (solde de tout compte).".replace(",", " "))


class ContractRenewView(_ContractAction):
    success_message = "Contrat renouvelé : le nouveau contrat est en cours."

    def run(self, request, contract):
        form = RenewForm(request.POST)
        if not form.is_valid():
            raise form_errors(form)
        d = form.cleaned_data
        salary = None
        if d["mode"]:
            salary = {"mode": d["mode"], "base_salary": d["base_salary"], "negotiated_net": d["negotiated_net"]}
        return services.renew_contract(
            request.user, contract, new_end_date=d["new_end_date"], new_start_date=d["new_start_date"],
            position=d["position"] or None, salary=salary,
        )

    def redirect_to(self, contract, result):
        return reverse("contracts:detail", args=[result.pk])


class ContractSalaryAddView(_ContractAction):
    success_message = "Rémunération enregistrée."

    def run(self, request, contract):
        form = SalaryForm(request.POST)
        if not form.is_valid():
            raise form_errors(form)
        services.add_salary_term(request.user, contract, **form.cleaned_data)


class ContractSuspendView(_ContractAction):
    success_message = "Suspension enregistrée."

    def run(self, request, contract):
        form = SuspendForm(request.POST)
        if not form.is_valid():
            raise form_errors(form)
        services.suspend_contract(request.user, contract, **form.cleaned_data)


class ContractAmendView(_ContractAction):
    success_message = "Avenant enregistré."

    def run(self, request, contract):
        can_salary = rbac.has_perm(request.user, "employees.view_salary", contract)
        form = AmendmentForm(request.POST, can_salary=can_salary)
        if not form.is_valid():
            raise form_errors(form)
        d = form.cleaned_data
        changes = {k: d.get(k) for k in services.AMENDABLE}
        salary = None
        if can_salary and d.get("mode"):
            salary = {"mode": d["mode"], "base_salary": d["base_salary"], "negotiated_net": d["negotiated_net"],
                      "valid_from": d.get("salary_valid_from")}
        services.apply_amendment(request.user, contract, effective_date=d["effective_date"], subject=d["subject"],
                                 changes=changes, salary=salary)


class SuspensionEndView(RbacRequiredMixin, View):
    permission_required = "contracts.view"
    http_method_names = ["post"]

    def post(self, request, pk, susp_pk):
        susp = get_object_or_404(ContractSuspension.objects.select_related("contract__employee"), pk=susp_pk, contract_id=pk)
        form = EndSuspensionForm(request.POST)
        try:
            if not form.is_valid():
                raise form_errors(form)
            services.end_suspension(request.user, susp, form.cleaned_data["end_date"])
            messages.success(request, "Suspension clôturée.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("contracts:detail", pk=pk)


class AlertsView(RbacRequiredMixin, View):
    permission_required = "contracts.view"

    def get(self, request):
        items = alerts.upcoming_alerts(request.user)
        level = request.GET.get("level", "")
        shown = [a for a in items if not level or a.level == level]
        from apps.core import params

        return render(request, "contracts/alerts.html", {
            "alerts": shown, "counts": alerts.alert_counts(request.user), "level": level,
            "thresholds": params.get_int_list("contracts.alert_days"),
        })


# --- Affectations ---------------------------------------------------------------------------------------------------

class AssignmentListView(RbacRequiredMixin, ListView):
    permission_required = "contracts.view"
    scope_lookups = ASSIGNMENT_SCOPE
    paginate_by = 25
    template_name = "contracts/assignment_list.html"

    def get_queryset(self):
        g = self.request.GET
        self.queryset = Assignment.objects.select_related("employee", "client", "entity", "contract")
        qs = super().get_queryset()
        if g.get("scope", "current") == "current":
            today = timezone.localdate()
            qs = qs.filter(start_date__lte=today).filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
        if g.get("nature"):
            qs = qs.filter(nature=g["nature"])
        if g.get("client"):
            qs = qs.filter(client_id=g["client"])
        if g.get("q", "").strip():
            q = g["q"].strip()
            qs = qs.filter(Q(employee__last_name__icontains=q) | Q(employee__first_names__icontains=q) | Q(title__icontains=q))
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            filters=self.request.GET, natures=AssignmentNature.choices, clients=Client.objects.filter(is_active=True),
            can_create=rbac.has_perm(self.request.user, "contracts.update"),
        )
        return ctx


class AssignmentCreateView(RbacRequiredMixin, View):
    permission_required = "contracts.update"

    def _form(self, request, data=None):
        initial = {}
        if request.GET.get("employee", "").isdigit():
            initial["employee"] = request.GET["employee"]
        return AssignmentForm(data, user=request.user, initial=initial)

    def get(self, request):
        return render(request, "contracts/assignment_form.html", {"form": self._form(request)})

    def post(self, request):
        form = self._form(request, request.POST)
        if form.is_valid():
            d = form.cleaned_data
            try:
                services.assign(request.user, d.pop("employee"), **d)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Affectation enregistrée.")
                return redirect("contracts:assignment_list")
        return render(request, "contracts/assignment_form.html", {"form": form})


class AssignmentEndView(RbacRequiredMixin, View):
    permission_required = "contracts.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        assignment = get_object_or_404(Assignment.objects.select_related("employee"), pk=pk)
        form = EndSuspensionForm(request.POST)
        try:
            if not form.is_valid():
                raise form_errors(form)
            services.end_assignment(request.user, assignment, form.cleaned_data["end_date"])
            messages.success(request, "Affectation clôturée.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("contracts:assignment_list")
