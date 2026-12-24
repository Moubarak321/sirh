from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import CreateView, DetailView, ListView, TemplateView, UpdateView

from apps.accounts import rbac
from apps.accounts.mixins import RbacRequiredMixin
from apps.accounts.models import User

from . import approvals, services
from .forms import DepartmentForm, EntityForm
from .models import Department, Entity


def _flash_validation_error(request, exc):
    msgs = exc.messages if hasattr(exc, "messages") else [str(exc)]
    for m in msgs:
        messages.error(request, m)


class DashboardView(LoginRequiredMixin, TemplateView):
    """Tableau de bord de départ, ouvert à tout utilisateur connecté : chiffres réels, restreints à son périmètre."""

    template_name = "core/dashboard.html"

    @staticmethod
    def _alert_counts(user):
        if not rbac.has_perm(user, "contracts.view"):
            return None
        from apps.contracts.alerts import alert_counts

        return alert_counts(user)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        u = self.request.user
        entities = rbac.scope_queryset(u, "entities.view", Entity.objects.all(), entity="pk")
        depts = rbac.scope_queryset(u, "entities.view", Department.objects.all(), entity="entity", department="pk")
        ctx.update(
            entity_count=entities.count(),
            department_count=depts.count(),
            user_count=User.objects.filter(is_active=True).count() if rbac.has_perm(u, "access.view") else None,
            entities=entities.order_by("name")[:6],
            alert_counts=self._alert_counts(u),
            pending_approvals=len(approvals.pending_for(u)),
        )
        return ctx


# --- Entités -------------------------------------------------------------------------------------------------------

class EntityListView(RbacRequiredMixin, ListView):
    permission_required = "entities.view"
    scope_lookups = {"entity": "pk"}
    paginate_by = 25
    template_name = "core/entity_list.html"

    def get_queryset(self):
        show_archived = self.request.GET.get("archived") == "1"
        self.queryset = Entity.all_objects.archived() if show_archived else Entity.objects.all()
        qs = super().get_queryset()
        q = self.request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q))
        return qs

    def get_template_names(self):
        return ["core/_entity_table.html"] if self.request.headers.get("HX-Request") else [self.template_name]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["show_archived"] = self.request.GET.get("archived") == "1"
        ctx["can_create"] = rbac.has_perm(self.request.user, "entities.create")
        return ctx


class EntityDetailView(RbacRequiredMixin, DetailView):
    permission_required = "entities.view"
    queryset = Entity.all_objects.all()
    template_name = "core/entity_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["departments"] = self.object.departments.select_related("parent")
        ctx["can_update"] = rbac.has_perm(self.request.user, "entities.update", self.object)
        ctx["can_archive"] = rbac.has_perm(self.request.user, "entities.archive", self.object)
        return ctx


class _EntityFormMixin:
    form_class = EntityForm
    template_name = "core/entity_form.html"

    def form_valid(self, form):
        fields = {k: v for k, v in form.cleaned_data.items()}
        # Un champ fichier vide ne doit pas effacer le logo existant
        if not fields.get("logo") and form.instance.pk:
            fields.pop("logo", None)
        try:
            self.object = self.save(fields)
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Entité enregistrée.")
        return redirect("core:entity_detail", pk=self.object.pk)


class EntityCreateView(_EntityFormMixin, RbacRequiredMixin, CreateView):
    permission_required = "entities.create"
    model = Entity

    def save(self, fields):
        return services.create_entity(self.request.user, **fields)


class EntityUpdateView(_EntityFormMixin, RbacRequiredMixin, UpdateView):
    permission_required = "entities.update"
    model = Entity

    def save(self, fields):
        return services.update_entity(self.request.user, self.get_object(), **fields)


class _ActionView(RbacRequiredMixin, View):
    """Action POST (archiver/restaurer) : jamais déclenchée par GET."""

    http_method_names = ["post"]
    model = None
    service = None
    success_message = ""
    redirect_name = ""

    def post(self, request, pk):
        obj = get_object_or_404(self.model.all_objects, pk=pk)
        try:
            self.service(request.user, obj)
        except PermissionDenied:
            raise
        except ValidationError as exc:
            _flash_validation_error(request, exc)
        else:
            messages.success(request, self.success_message)
        return redirect(self.get_redirect(obj))

    def get_redirect(self, obj):
        return reverse(self.redirect_name)


class EntityArchiveView(_ActionView):
    permission_required = "entities.archive"
    model = Entity
    success_message = "Entité archivée."
    redirect_name = "core:entity_list"

    def service(self, actor, obj):
        services.archive_entity(actor, obj)


class EntityRestoreView(_ActionView):
    permission_required = "entities.archive"
    model = Entity
    success_message = "Entité restaurée."
    redirect_name = "core:entity_list"

    def service(self, actor, obj):
        services.restore_entity(actor, obj)


# --- Départements --------------------------------------------------------------------------------------------------

class DepartmentListView(RbacRequiredMixin, ListView):
    permission_required = "entities.view"
    scope_lookups = {"entity": "entity", "department": "pk"}
    paginate_by = 50
    template_name = "core/department_list.html"

    def get_queryset(self):
        show_archived = self.request.GET.get("archived") == "1"
        base = Department.all_objects.archived() if show_archived else Department.objects.all()
        self.queryset = base.select_related("entity", "parent")
        qs = super().get_queryset()
        if self.request.GET.get("entity"):
            qs = qs.filter(entity_id=self.request.GET["entity"])
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["show_archived"] = self.request.GET.get("archived") == "1"
        ctx["entities"] = rbac.scope_queryset(self.request.user, "entities.view", Entity.objects.all(), entity="pk")
        ctx["can_create"] = rbac.has_perm(self.request.user, "entities.create")
        return ctx


class _DepartmentFormMixin:
    form_class = DepartmentForm
    template_name = "core/department_form.html"
    success_url = reverse_lazy("core:department_list")

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["entities"] = rbac.scope_queryset(self.request.user, self.permission_required, Entity.objects.all(), entity="pk")
        return kwargs

    def form_valid(self, form):
        try:
            self.object = self.save(dict(form.cleaned_data))
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Département enregistré.")
        return redirect(self.success_url)


class DepartmentCreateView(_DepartmentFormMixin, RbacRequiredMixin, CreateView):
    permission_required = "entities.create"
    model = Department

    def save(self, fields):
        return services.create_department(self.request.user, **fields)


class DepartmentUpdateView(_DepartmentFormMixin, RbacRequiredMixin, UpdateView):
    permission_required = "entities.update"
    model = Department

    def save(self, fields):
        return services.update_department(self.request.user, self.get_object(), **fields)


class DepartmentArchiveView(_ActionView):
    permission_required = "entities.archive"
    model = Department
    success_message = "Département archivé."
    redirect_name = "core:department_list"

    def service(self, actor, obj):
        services.archive_department(actor, obj)


class DepartmentRestoreView(_ActionView):
    permission_required = "entities.archive"
    model = Department
    success_message = "Département restauré."
    redirect_name = "core:department_list"

    def service(self, actor, obj):
        services.restore_department(actor, obj)


# --- Clients --------------------------------------------------------------------------------------------------------

from django.db.models import Q  # noqa: E402

from .forms import ClientContactForm, ClientForm  # noqa: E402
from .models import Client, ClientContact  # noqa: E402


class ClientListView(RbacRequiredMixin, ListView):
    permission_required = "clients.view"
    paginate_by = 25
    template_name = "core/client_list.html"

    def get_queryset(self):
        archived = self.request.GET.get("archived") == "1"
        qs = Client.all_objects.archived() if archived else Client.objects.all()
        q = self.request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(Q(name__icontains=q) | Q(code__icontains=q) | Q(tax_id__icontains=q))
        return qs

    def get_template_names(self):
        return ["core/_client_table.html"] if self.request.headers.get("HX-Request") else [self.template_name]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["show_archived"] = self.request.GET.get("archived") == "1"
        ctx["can_create"] = rbac.has_perm(self.request.user, "clients.create")
        return ctx


class ClientDetailView(RbacRequiredMixin, DetailView):
    permission_required = "clients.view"
    queryset = Client.all_objects.all()
    template_name = "core/client_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["contacts"] = self.object.contacts.all()
        ctx["contact_form"] = ClientContactForm()
        ctx["can_update"] = rbac.has_perm(self.request.user, "clients.update", self.object)
        ctx["can_archive"] = rbac.has_perm(self.request.user, "clients.archive", self.object)
        return ctx


class _ClientFormMixin:
    form_class = ClientForm
    template_name = "core/client_form.html"

    def form_valid(self, form):
        try:
            self.object = self.save(dict(form.cleaned_data))
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.success(self.request, "Client enregistré.")
        return redirect("core:client_detail", pk=self.object.pk)


class ClientCreateView(_ClientFormMixin, RbacRequiredMixin, CreateView):
    permission_required = "clients.create"
    model = Client

    def save(self, fields):
        return services.create_client(self.request.user, **fields)


class ClientUpdateView(_ClientFormMixin, RbacRequiredMixin, UpdateView):
    permission_required = "clients.update"
    model = Client

    def save(self, fields):
        return services.update_client(self.request.user, self.get_object(), **fields)


class ClientArchiveView(_ActionView):
    permission_required = "clients.archive"
    model = Client
    success_message = "Client archivé."
    redirect_name = "core:client_list"

    def service(self, actor, obj):
        services.archive_client(actor, obj)


class ClientRestoreView(_ActionView):
    permission_required = "clients.archive"
    model = Client
    success_message = "Client restauré."
    redirect_name = "core:client_list"

    def service(self, actor, obj):
        services.restore_client(actor, obj)


class ClientContactAddView(RbacRequiredMixin, View):
    permission_required = "clients.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        client = get_object_or_404(Client, pk=pk)
        form = ClientContactForm(request.POST)
        if form.is_valid():
            try:
                services.save_contact(request.user, client, **form.cleaned_data)
                messages.success(request, "Contact ajouté.")
            except ValidationError as exc:
                _flash_validation_error(request, exc)
        else:
            for errs in form.errors.values():
                for e in errs:
                    messages.error(request, e)
        return redirect("core:client_detail", pk=pk)


class ClientContactArchiveView(RbacRequiredMixin, View):
    permission_required = "clients.update"
    http_method_names = ["post"]

    def post(self, request, pk, contact_pk):
        contact = get_object_or_404(ClientContact.objects.select_related("client"), pk=contact_pk, client_id=pk)
        services.archive_contact(request.user, contact)
        messages.success(request, "Contact retiré.")
        return redirect("core:client_detail", pk=pk)


# --- Paramètres globaux -------------------------------------------------------------------------------------------

from . import params  # noqa: E402


class ParameterListView(RbacRequiredMixin, TemplateView):
    permission_required = "access.view"
    template_name = "core/parameters.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["rows"] = [(key, desc, params.get_raw(key), default) for key, (default, desc) in params.DEFAULTS.items()]
        ctx["can_update"] = rbac.has_perm(self.request.user, "access.update")
        return ctx


class ParameterUpdateView(RbacRequiredMixin, View):
    permission_required = "access.update"
    http_method_names = ["post"]

    def post(self, request):
        key = request.POST.get("key", "")
        try:
            services.set_parameter(request.user, key, request.POST.get("value", ""))
            messages.success(request, "Paramètre enregistré.")
        except ValidationError as exc:
            _flash_validation_error(request, exc)
        return redirect("core:parameters")


# --- Validations en attente et circuits ---------------------------------------------------------------------------

from apps.accounts.models import Role  # noqa: E402

from . import approvals  # noqa: E402
from .models import ApprovalDecision, ApprovalFlow, ApprovalRequest  # noqa: E402


class PendingApprovalsView(LoginRequiredMixin, TemplateView):
    """Boîte « À valider » : demandes en attente que l'utilisateur peut décider (ouverte à tout connecté)."""

    template_name = "core/approvals_pending.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["requests"] = approvals.pending_for(self.request.user)
        return ctx


class ApprovalDecideView(LoginRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, pk):
        req = get_object_or_404(ApprovalRequest, pk=pk)
        decision = request.POST.get("decision", "")
        try:
            approvals.decide(request.user, req, decision, request.POST.get("comment", ""), data=request.POST)
        except PermissionDenied:
            raise
        except ValidationError as exc:
            _flash_validation_error(request, exc)
        else:
            messages.success(request, "Décision enregistrée.")
        next_url = request.POST.get("next", "")
        return redirect(next_url if next_url.startswith("/") and not next_url.startswith("//") else "core:approvals")


class ApprovalFlowListView(RbacRequiredMixin, TemplateView):
    permission_required = "access.view"
    template_name = "core/approval_flows.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["flows"] = ApprovalFlow.objects.prefetch_related("steps").filter(entity__isnull=True)
        ctx["roles"] = Role.objects.all()
        ctx["can_update"] = rbac.has_perm(self.request.user, "access.update")
        return ctx


class ApprovalStepUpdateView(RbacRequiredMixin, View):
    permission_required = "access.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        from .models import ApprovalStep

        step = get_object_or_404(ApprovalStep, pk=pk)
        try:
            services.update_approval_step(
                request.user, step, role_codes=request.POST.getlist("roles"),
                include_direct_manager=bool(request.POST.get("manager")), is_active=bool(request.POST.get("active")),
            )
            messages.success(request, "Étape enregistrée.")
        except ValidationError as exc:
            _flash_validation_error(request, exc)
        return redirect("core:approval_flows")
