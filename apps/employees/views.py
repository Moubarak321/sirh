import csv

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from apps.accounts import rbac
from apps.accounts.mixins import RbacRequiredMixin
from apps.core.models import Department, Entity

from . import imports, services
from .forms import (
    BankAccountForm, DocumentUploadForm, EmergencyContactForm, EmployeeForm, ExitForm, ImportUploadForm, LinkEmployeeForm,
)
from .models import (
    EmergencyContact, Employee, EmployeeDocument, EmployeeStatus, ImportBatch, ImportRow, WorkerType,
)

SCOPE = {"entity": "home_entity", "department": "department", "employee": "pk"}


def flash_errors(request, exc):
    for m in (exc.messages if hasattr(exc, "messages") else [str(exc)]):
        messages.error(request, m)


def flash_form_errors(request, form):
    for errs in form.errors.values():
        for e in errs:
            messages.error(request, e)


class EmployeeListView(RbacRequiredMixin, ListView):
    permission_required = "employees.view"
    scope_lookups = SCOPE
    paginate_by = 25
    template_name = "employees/employee_list.html"

    def get_queryset(self):
        g = self.request.GET
        base = Employee.all_objects.archived() if g.get("archived") == "1" else Employee.objects.all()
        self.queryset = base.select_related("home_entity", "department", "manager")
        qs = super().get_queryset()
        if g.get("q", "").strip():
            q = g["q"].strip()
            qs = qs.filter(Q(last_name__icontains=q) | Q(first_names__icontains=q) | Q(matricule__icontains=q) | Q(email__icontains=q))
        if g.get("entity"):
            qs = qs.filter(home_entity_id=g["entity"])
        if g.get("department"):
            qs = qs.filter(department_id=g["department"])
        if g.get("status"):
            qs = qs.filter(status=g["status"])
        if g.get("worker_type"):
            qs = qs.filter(worker_type=g["worker_type"])
        if g.get("contract_type") or g.get("in_mission") == "1":
            qs = self._filter_by_contracts(qs, g)
        return qs

    @staticmethod
    def _filter_by_contracts(qs, g):
        """Filtres issus du module contrats (import tardif : ``contracts`` dépend de ``employees``, pas l'inverse)."""
        import datetime  # noqa: F401

        from django.db.models import Exists, OuterRef, Q
        from django.utils import timezone

        from apps.contracts.models import Assignment, AssignmentNature, Contract, ContractStatus

        today = timezone.localdate()
        if g.get("contract_type"):
            qs = qs.filter(Exists(Contract.objects.filter(
                employee=OuterRef("pk"), contract_type=g["contract_type"],
                status__in=[ContractStatus.ACTIVE, ContractStatus.SUSPENDED],
            )))
        if g.get("in_mission") == "1":
            qs = qs.filter(Exists(Assignment.objects.filter(
                Q(end_date__isnull=True) | Q(end_date__gte=today), employee=OuterRef("pk"),
                nature=AssignmentNature.CLIENT, start_date__lte=today,
            )))
        return qs

    def get_template_names(self):
        return ["employees/_employee_table.html"] if self.request.headers.get("HX-Request") else [self.template_name]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        u = self.request.user
        ctx.update(
            filters=self.request.GET,
            entities=rbac.scope_queryset(u, "employees.view", Entity.objects.all(), entity="pk"),
            statuses=EmployeeStatus.choices,
            worker_types=WorkerType.choices,
            contract_types=self._contract_types(),
            show_archived=self.request.GET.get("archived") == "1",
            can_create=rbac.has_perm(u, "employees.create"),
            can_export=rbac.has_perm(u, "employees.export"),
        )
        return ctx


    @staticmethod
    def _contract_types():
        from apps.contracts.models import ContractType

        return ContractType.choices


class EmployeeDetailView(RbacRequiredMixin, DetailView):
    permission_required = "employees.view"
    queryset = Employee.all_objects.select_related("home_entity", "department", "manager")
    template_name = "employees/employee_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        u, emp = self.request.user, self.object
        can_bank = services.can_view_bank(u, emp)
        tab = self.request.GET.get("tab", "identity")
        can_contracts = rbac.has_perm(u, "contracts.view", emp)
        if tab not in ("identity", "work", "bank", "emergency", "documents", "contracts") or (tab == "bank" and not can_bank) \
                or (tab == "contracts" and not can_contracts):
            tab = "identity"
        ctx.update(
            tab=tab, can_bank=can_bank, can_contracts=can_contracts,
            can_manage_contracts=rbac.has_perm(u, "contracts.create", emp),
            can_update=rbac.has_perm(u, "employees.update", emp), can_archive=rbac.has_perm(u, "employees.archive", emp),
            exit_form=ExitForm(), emergency_form=EmergencyContactForm(),
            emergency_contacts=emp.emergency_contacts.all(),
        )
        if tab == "contracts":
            from apps.contracts.models import Assignment, Contract

            ctx["contracts"] = Contract.objects.filter(employee=emp).select_related("client", "legal_employer")
            ctx["assignments"] = Assignment.objects.filter(employee=emp).select_related("client", "entity")
        if tab == "bank":
            ctx["bank_accounts"] = services.bank_accounts_for(u, emp)
            ctx["bank_form"] = BankAccountForm()
        if tab == "documents":
            ctx["documents"] = services.current_documents(emp, u)
            ctx["upload_form"] = DocumentUploadForm(can_sensitive=can_bank)
        return ctx


class _EmployeeFormMixin:
    form_class = EmployeeForm
    template_name = "employees/employee_form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        fields = {k: v for k, v in form.cleaned_data.items()}
        try:
            self.object = self.save(fields)
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Dossier enregistré.")
        return redirect("employees:detail", pk=self.object.pk)


class EmployeeCreateView(_EmployeeFormMixin, RbacRequiredMixin, CreateView):
    permission_required = "employees.create"
    model = Employee

    def save(self, fields):
        return services.create_employee(self.request.user, **fields)


class EmployeeUpdateView(_EmployeeFormMixin, RbacRequiredMixin, UpdateView):
    permission_required = "employees.update"
    model = Employee

    def save(self, fields):
        return services.update_employee(self.request.user, self.get_object(), **fields)


class _EmployeeAction(RbacRequiredMixin, View):
    """Action POST sur un dossier ; les droits sont contrôlés dans le service."""

    http_method_names = ["post"]
    permission_required = "employees.view"
    success_message = ""

    def post(self, request, pk):
        emp = get_object_or_404(Employee.all_objects, pk=pk)
        try:
            self.run(request, emp)
        except ValidationError as exc:
            flash_errors(request, exc)
        else:
            messages.success(request, self.success_message)
        return redirect(self.redirect_to(emp))

    def redirect_to(self, emp):
        return reverse("employees:detail", args=[emp.pk])


class EmployeeArchiveView(_EmployeeAction):
    success_message = "Dossier archivé."

    def run(self, request, emp):
        services.archive_employee(request.user, emp)

    def redirect_to(self, emp):
        return reverse("employees:list")


class EmployeeRestoreView(_EmployeeAction):
    success_message = "Dossier restauré."

    def run(self, request, emp):
        services.restore_employee(request.user, emp)


class EmployeeExitView(_EmployeeAction):
    success_message = "Sortie enregistrée."

    def run(self, request, emp):
        form = ExitForm(request.POST)
        if not form.is_valid():
            raise ValidationError([e for errs in form.errors.values() for e in errs])
        services.record_exit(request.user, emp, exit_date=form.cleaned_data["exit_date"], reason=form.cleaned_data["reason"])


class EmployeeReinstateView(_EmployeeAction):
    success_message = "Employé réintégré."

    def run(self, request, emp):
        services.reinstate(request.user, emp)


class BankAccountAddView(_EmployeeAction):
    success_message = "Coordonnées bancaires enregistrées."

    def run(self, request, emp):
        form = BankAccountForm(request.POST)
        if not form.is_valid():
            raise ValidationError([e for errs in form.errors.values() for e in errs])
        services.add_bank_account(request.user, emp, **form.cleaned_data)

    def redirect_to(self, emp):
        return reverse("employees:detail", args=[emp.pk]) + "?tab=bank"


class EmergencyContactAddView(_EmployeeAction):
    success_message = "Personne à contacter ajoutée."

    def run(self, request, emp):
        form = EmergencyContactForm(request.POST)
        if not form.is_valid():
            raise ValidationError([e for errs in form.errors.values() for e in errs])
        services.add_emergency_contact(request.user, emp, **form.cleaned_data)

    def redirect_to(self, emp):
        return reverse("employees:detail", args=[emp.pk]) + "?tab=emergency"


class EmergencyContactRemoveView(RbacRequiredMixin, View):
    permission_required = "employees.view"
    http_method_names = ["post"]

    def post(self, request, pk, contact_pk):
        contact = get_object_or_404(EmergencyContact.objects.select_related("employee"), pk=contact_pk, employee_id=pk)
        services.remove_emergency_contact(request.user, contact)
        messages.success(request, "Contact retiré.")
        return redirect(reverse("employees:detail", args=[pk]) + "?tab=emergency")


# --- Documents -----------------------------------------------------------------------------------------------------

class DocumentUploadView(RbacRequiredMixin, View):
    permission_required = "employees.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        emp = get_object_or_404(Employee, pk=pk)
        form = DocumentUploadForm(request.POST, request.FILES, can_sensitive=services.can_view_bank(request.user, emp))
        if form.is_valid():
            try:
                services.upload_document(request.user, emp, form.cleaned_data.pop("category"), form.cleaned_data.pop("file"), **form.cleaned_data)
                messages.success(request, "Document ajouté.")
            except ValidationError as exc:
                flash_errors(request, exc)
        else:
            flash_form_errors(request, form)
        return redirect(reverse("employees:detail", args=[pk]) + "?tab=documents")


class DocumentReplaceView(RbacRequiredMixin, View):
    permission_required = "employees.update"
    http_method_names = ["post"]

    def post(self, request, pk, doc_pk):
        doc = get_object_or_404(EmployeeDocument.objects.select_related("employee", "category"), pk=doc_pk, employee_id=pk)
        f = request.FILES.get("file")
        if not f:
            messages.error(request, "Choisissez un fichier.")
        else:
            try:
                services.upload_document(
                    request.user, doc.employee, doc.category, f, title=doc.title, document_date=None,
                    expires_on=None, notes=doc.notes, replaces=doc,
                )
                messages.success(request, "Nouvelle version enregistrée ; l'ancienne est archivée.")
            except ValidationError as exc:
                flash_errors(request, exc)
        return redirect(reverse("employees:detail", args=[pk]) + "?tab=documents")


class DocumentArchiveView(RbacRequiredMixin, View):
    permission_required = "employees.update"
    http_method_names = ["post"]

    def post(self, request, pk, doc_pk):
        doc = get_object_or_404(EmployeeDocument.objects.select_related("employee", "category"), pk=doc_pk, employee_id=pk)
        services.archive_document(request.user, doc)
        messages.success(request, "Document archivé.")
        return redirect(reverse("employees:detail", args=[pk]) + "?tab=documents")


class DocumentDownloadView(RbacRequiredMixin, View):
    """Téléchargement contrôlé : droits vérifiés, accès journalisé, jamais d'URL publique du fichier."""

    permission_required = "employees.view"
    http_method_names = ["get"]

    def get(self, request, pk, doc_pk):
        doc = get_object_or_404(EmployeeDocument.all_objects.select_related("employee", "category"), pk=doc_pk, employee_id=pk)
        handle = services.open_document(request.user, doc)
        response = FileResponse(handle, as_attachment=True, filename=doc.original_name, content_type=doc.content_type)
        response["X-Content-Type-Options"] = "nosniff"
        return response


# --- Import Excel --------------------------------------------------------------------------------------------------

class _ImportMixin(RbacRequiredMixin):
    permission_required = "employees.create"

    def get_batch(self, pk):
        # Un import contient des données personnelles : seul son auteur y accède.
        batch = get_object_or_404(ImportBatch.objects.select_related("entity"), pk=pk, created_by=self.request.user)
        rbac.require(self.request.user, "employees.create", Employee(home_entity=batch.entity))
        return batch


class ImportListView(_ImportMixin, ListView):
    template_name = "employees/import_list.html"
    paginate_by = 20

    def get_queryset(self):
        return ImportBatch.objects.filter(created_by=self.request.user).select_related("entity")


class ImportUploadView(_ImportMixin, View):
    def get(self, request):
        return render(request, "employees/import_upload.html", {"form": ImportUploadForm(user=request.user)})

    def post(self, request):
        form = ImportUploadForm(request.POST, request.FILES, user=request.user)
        if not form.is_valid():
            return render(request, "employees/import_upload.html", {"form": form})
        entity = form.cleaned_data["entity"]
        rbac.require(request.user, "employees.create", Employee(home_entity=entity))
        batch = ImportBatch(
            entity=entity, default_worker_type=form.cleaned_data["default_worker_type"],
            original_name=form.cleaned_data["file"].name[:255],
        )
        batch.file = form.cleaned_data["file"]
        batch.save()
        return redirect("employees:import_mapping", pk=batch.pk)


class ImportMappingView(_ImportMixin, View):
    def _context(self, batch, mapping=None):
        headers, rows = imports.read_table(batch)
        mapping = mapping if mapping is not None else (batch.mapping or imports.suggest_mapping(headers))
        return {
            "batch": batch, "fields": imports.FIELDS, "total_rows": len(rows),
            "columns": [
                {"index": i, "header": h, "sample": [r[i] if i < len(r) else "" for r in rows[:3]], "selected": mapping.get(str(i), "")}
                for i, h in enumerate(headers)
            ],
        }

    def get(self, request, pk):
        batch = self.get_batch(pk)
        if batch.status not in (ImportBatch.Status.UPLOADED, ImportBatch.Status.MAPPED, ImportBatch.Status.PREVIEWED):
            return redirect("employees:import_report", pk=pk)
        try:
            return render(request, "employees/import_mapping.html", self._context(batch))
        except ValidationError as exc:
            flash_errors(request, exc)
            return redirect("employees:import_list")

    def post(self, request, pk):
        batch = self.get_batch(pk)
        mapping = {}
        for key, value in request.POST.items():
            if key.startswith("col_") and value:
                mapping[key[4:]] = value
        try:
            imports.build_preview(batch, mapping)
        except ValidationError as exc:
            flash_errors(request, exc)
            return render(request, "employees/import_mapping.html", self._context(batch, mapping))
        return redirect("employees:import_preview", pk=pk)


class ImportPreviewView(_ImportMixin, View):
    def get(self, request, pk):
        batch = self.get_batch(pk)
        if batch.status != ImportBatch.Status.PREVIEWED:
            return redirect("employees:import_report", pk=pk)
        status = request.GET.get("status", "")
        rows = batch.rows.select_related("duplicate_of")
        if status:
            rows = rows.filter(status=status)
        return render(request, "employees/import_preview.html", {
            "batch": batch, "rows": rows[:500], "summary": batch.summary, "status_filter": status,
            "truncated": rows.count() > 500,
        })

    def post(self, request, pk):
        batch = self.get_batch(pk)
        action = request.POST.get("action")
        try:
            if action == "abandon":
                imports.reject_batch(batch)
                messages.info(request, "Import abandonné. Le fichier source a été supprimé.")
                return redirect("employees:import_list")
            decisions = {
                int(k[9:]): v for k, v in request.POST.items() if k.startswith("decision_") and k[9:].isdigit()
            }
            imports.set_decisions(batch, decisions)
            if action == "commit":
                if not request.POST.get("confirm"):
                    raise ValidationError("Cochez la case de confirmation pour lancer l'importation.")
                imports.commit_batch(request.user, batch)
                messages.success(request, "Importation terminée.")
                return redirect("employees:import_report", pk=pk)
            messages.success(request, "Décisions enregistrées.")
        except ValidationError as exc:
            flash_errors(request, exc)
        return redirect("employees:import_preview", pk=pk)


class ImportReportView(_ImportMixin, View):
    def get(self, request, pk):
        batch = self.get_batch(pk)
        return render(request, "employees/import_report.html", {
            "batch": batch, "summary": batch.summary, "rows": batch.rows.exclude(outcome="") if batch.status == "committed" else [],
        })


class ImportReportCsvView(_ImportMixin, View):
    def get(self, request, pk):
        batch = self.get_batch(pk)
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="rapport-import-{batch.pk}.csv"'
        response.write("\ufeff")
        writer = csv.writer(response, delimiter=";")
        writer.writerow(["Ligne", "Nom", "Prénoms", "Contrôle", "Décision", "Résultat", "Détail", "Remarques"])
        for row in imports.report_rows(batch):
            writer.writerow(["'" + str(c) if isinstance(c, str) and c[:1] in "=+-@" else c for c in row])  # anti injection de formule
        return response


class UserLinkEmployeeView(RbacRequiredMixin, View):
    permission_required = "access.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        from apps.accounts.models import User

        user = get_object_or_404(User, pk=pk)
        form = LinkEmployeeForm(request.POST)
        if form.is_valid():
            try:
                services.link_user(request.user, user, form.cleaned_data["employee"])
                messages.success(request, "Lien enregistré.")
            except ValidationError as exc:
                flash_errors(request, exc)
        return redirect("accounts:user_detail", pk=pk)
