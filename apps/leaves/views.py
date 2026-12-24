import datetime

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q, Sum
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import ListView

from apps.accounts import rbac
from apps.accounts.mixins import RbacRequiredMixin
from apps.core import approvals
from apps.employees.models import Employee

from . import services
from .forms import AbsenceForm, AccrualForm, AdjustForm, HolidayForm, LeaveRequestForm, PolicyForm
from .models import Absence, Holiday, LeaveAttachment, LeavePolicy, LeaveRequest, LeaveType, RequestStatus

SCOPE = {"entity": "employee__home_entity", "department": "employee__department", "employee": "employee"}


def flash_errors(request, exc):
    for m in (exc.messages if hasattr(exc, "messages") else [str(exc)]):
        messages.error(request, m)


def form_errors(form):
    return ValidationError([e for errs in form.errors.values() for e in errs])


class LeaveRequestListView(RbacRequiredMixin, ListView):
    permission_required = "leaves.view"
    scope_lookups = SCOPE
    paginate_by = 25
    template_name = "leaves/request_list.html"

    def get_queryset(self):
        g = self.request.GET
        self.queryset = LeaveRequest.objects.select_related("employee", "leave_type")
        qs = super().get_queryset()
        if g.get("q", "").strip():
            q = g["q"].strip()
            qs = qs.filter(Q(employee__last_name__icontains=q) | Q(employee__first_names__icontains=q) | Q(employee__matricule__icontains=q))
        if g.get("status"):
            qs = qs.filter(status=g["status"])
        if g.get("type"):
            qs = qs.filter(leave_type_id=g["type"])
        if g.get("year", "").isdigit():
            qs = qs.filter(start_date__year=int(g["year"]))
        return qs

    def get_template_names(self):
        return ["leaves/_request_table.html"] if self.request.headers.get("HX-Request") else [self.template_name]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(filters=self.request.GET, statuses=RequestStatus.choices, types=LeaveType.objects.all(),
                   can_create=rbac.has_perm(self.request.user, "leaves.create"))
        return ctx


class LeaveRequestCreateView(RbacRequiredMixin, View):
    permission_required = "leaves.create"

    def get(self, request):
        return render(request, "leaves/request_form.html", {"form": LeaveRequestForm(user=request.user)})

    def post(self, request):
        form = LeaveRequestForm(request.POST, request.FILES, user=request.user)
        if form.is_valid():
            d = form.cleaned_data
            try:
                leave = services.request_leave(
                    request.user, d["employee"], d["leave_type"], d["start_date"], d["end_date"], start_half=d["start_half"],
                    end_half=d["end_half"], hours=d["hours"], settlement=d["settlement"], reason=d["reason"],
                )
                if d.get("proof"):
                    services.add_attachment(request.user, leave, d["proof"])
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Demande enregistrée et transmise pour validation.")
                return redirect("leaves:request_detail", pk=leave.pk)
        return render(request, "leaves/request_form.html", {"form": form})


class LeaveRequestDetailView(RbacRequiredMixin, View):
    permission_required = "leaves.view"

    def get(self, request, pk):
        leave = get_object_or_404(LeaveRequest.all_objects.select_related("employee", "leave_type", "approval__flow"), pk=pk)
        rbac.require(request.user, "leaves.view", leave)
        u = request.user
        own = getattr(u, "employee_id", None) == leave.employee_id
        hr = rbac.has_perm(u, "leaves.update", leave)
        approval = leave.approval
        return render(request, "leaves/request_detail.html", {
            "leave": leave, "approval": approval,
            "decisions": approval.decisions.select_related("decided_by") if approval else [],
            "current_step": approval.current_step() if approval else None,
            "can_decide": bool(approval) and approvals.can_decide(u, approval),
            "can_cancel": leave.status in (RequestStatus.SUBMITTED, RequestStatus.APPROVED) and (hr or (own and leave.start_date > timezone.localdate())),
            "can_attach": own or rbac.has_perm(u, "leaves.update", leave),
            "attachments": leave.attachments.all(),
            "balance": services.balance(leave.employee) if (own or hr) else None,
        })


class LeaveCancelView(RbacRequiredMixin, View):
    permission_required = "leaves.view"
    http_method_names = ["post"]

    def post(self, request, pk):
        leave = get_object_or_404(LeaveRequest, pk=pk)
        try:
            services.cancel_leave(request.user, leave, request.POST.get("reason", ""))
            messages.success(request, "Demande annulée.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("leaves:request_detail", pk=pk)


class AttachmentUploadView(RbacRequiredMixin, View):
    permission_required = "leaves.view"
    http_method_names = ["post"]

    def post(self, request, pk):
        leave = get_object_or_404(LeaveRequest, pk=pk)
        f = request.FILES.get("file")
        try:
            if not f:
                raise ValidationError("Choisissez un fichier.")
            services.add_attachment(request.user, leave, f)
            messages.success(request, "Justificatif ajouté.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("leaves:request_detail", pk=pk)


class AttachmentDownloadView(RbacRequiredMixin, View):
    permission_required = "leaves.view"
    http_method_names = ["get"]

    def get(self, request, pk, att_pk):
        att = get_object_or_404(LeaveAttachment.objects.select_related("request__employee"), pk=att_pk, request_id=pk)
        response = FileResponse(services.open_attachment(request.user, att), as_attachment=True, filename=att.original_name)
        response["X-Content-Type-Options"] = "nosniff"
        return response


class BalanceListView(RbacRequiredMixin, View):
    permission_required = "leaves.view"

    def get(self, request):
        qs = rbac.scope_queryset(request.user, "leaves.view", Employee.objects.filter(status="active"),
                                 entity="home_entity", department="department", employee="pk")
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(Q(last_name__icontains=q) | Q(first_names__icontains=q) | Q(matricule__icontains=q))
        rows = qs.annotate(total=Sum("leave_entries__delta")).order_by("last_name", "first_names")[:300]
        return render(request, "leaves/balance_list.html", {"rows": rows, "q": q})


class BalanceDetailView(RbacRequiredMixin, View):
    permission_required = "leaves.view"

    def get(self, request, pk):
        emp = get_object_or_404(Employee, pk=pk)
        rbac.require(request.user, "leaves.view", emp)
        return render(request, "leaves/balance_detail.html", {
            "emp": emp, "by_year": services.balance_by_year(emp), "balance": services.balance(emp), "reserved": services.reserved(emp),
            "entries": emp.leave_entries.select_related("request")[:200], "adjust_form": AdjustForm(),
            "can_adjust": rbac.has_perm(request.user, "leaves.update", emp) and rbac.has_perm(request.user, "leaves.validate", emp),
        })


class AdjustBalanceView(RbacRequiredMixin, View):
    permission_required = "leaves.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        emp = get_object_or_404(Employee, pk=pk)
        form = AdjustForm(request.POST)
        try:
            if not form.is_valid():
                raise form_errors(form)
            services.adjust_balance(request.user, emp, form.cleaned_data["days"], form.cleaned_data["reason"], form.cleaned_data["year"])
            messages.success(request, "Ajustement enregistré.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("leaves:balance_detail", pk=pk)


class AbsenceListView(RbacRequiredMixin, ListView):
    permission_required = "leaves.view"
    scope_lookups = SCOPE
    paginate_by = 25
    template_name = "leaves/absence_list.html"

    def get_queryset(self):
        self.queryset = Absence.objects.select_related("employee")
        return super().get_queryset()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["can_create"] = rbac.has_perm(self.request.user, "leaves.update")
        return ctx


class AbsenceCreateView(RbacRequiredMixin, View):
    permission_required = "leaves.update"

    def get(self, request):
        return render(request, "leaves/absence_form.html", {"form": AbsenceForm(user=request.user)})

    def post(self, request):
        form = AbsenceForm(request.POST, user=request.user)
        if form.is_valid():
            d = form.cleaned_data
            try:
                services.record_absence(
                    request.user, d["employee"], d["kind"], d["start_date"], d["end_date"], pay_treatment=d["pay_treatment"] or None,
                    proof_received=d["proof_received"], reason=d["reason"], explanation_requested=d["explanation_requested"],
                )
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(request, "Absence enregistrée.")
                return redirect("leaves:absence_list")
        return render(request, "leaves/absence_form.html", {"form": form})


class HolidayListView(RbacRequiredMixin, View):
    permission_required = "leaves.view"

    def get(self, request):
        year = int(request.GET.get("year", timezone.localdate().year)) if request.GET.get("year", "2000").isdigit() else timezone.localdate().year
        return render(request, "leaves/holiday_list.html", {
            "holidays": Holiday.objects.filter(date__year=year).select_related("entity"), "year": year, "form": HolidayForm(),
            "can_edit": services.can_configure(request.user),
        })


class HolidayAddView(RbacRequiredMixin, View):
    permission_required = "leaves.update"
    http_method_names = ["post"]

    def post(self, request):
        form = HolidayForm(request.POST)
        try:
            if not form.is_valid():
                raise form_errors(form)
            services.add_holiday(request.user, **form.cleaned_data)
            messages.success(request, "Jour férié ajouté.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("leaves:holidays")


class HolidayRemoveView(RbacRequiredMixin, View):
    permission_required = "leaves.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        services.remove_holiday(request.user, get_object_or_404(Holiday, pk=pk))
        messages.success(request, "Jour férié retiré.")
        return redirect("leaves:holidays")


class LeaveConfigView(RbacRequiredMixin, View):
    permission_required = "leaves.view"

    def get(self, request):
        return render(request, "leaves/config.html", {
            "policies": LeavePolicy.objects.select_related("entity", "validated_by"), "types": LeaveType.objects.all(),
            "policy_form": PolicyForm(), "accrual_form": AccrualForm(),
            "can_edit": services.can_configure(request.user),
        })


class PolicySaveView(RbacRequiredMixin, View):
    permission_required = "leaves.update"
    http_method_names = ["post"]

    def post(self, request):
        form = PolicyForm(request.POST)
        try:
            if not form.is_valid():
                raise form_errors(form)
            services.save_policy(request.user, **form.cleaned_data)
            messages.success(request, "Politique enregistrée (à valider).")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("leaves:config")


class PolicyValidateView(RbacRequiredMixin, View):
    permission_required = "leaves.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        try:
            services.validate_policy(request.user, get_object_or_404(LeavePolicy, pk=pk))
            messages.success(request, "Politique validée.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("leaves:config")


class RunAccrualView(RbacRequiredMixin, View):
    permission_required = "leaves.update"
    http_method_names = ["post"]

    def post(self, request):
        form = AccrualForm(request.POST)
        if form.is_valid():
            n = services.run_accrual(request.user, form.cleaned_data["month"])
            messages.success(request, f"Acquisition {form.cleaned_data['month']:%m/%Y} : {n} crédit(s) créé(s).")
        else:
            flash_errors(request, form_errors(form))
        return redirect("leaves:config")
