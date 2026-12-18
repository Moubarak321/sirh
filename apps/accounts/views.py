from django.contrib import messages
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse, reverse_lazy
from django.views import View
from django.views.generic import DetailView, FormView, ListView

from . import rbac, services
from .catalogue import ACTIONS, FIELD_PERMISSIONS, MODULES
from .forms import AssignRoleForm, LoginForm, UserCreateForm
from .mixins import RbacRequiredMixin
from .models import PermissionDef, Role, User, UserRole


def _flash(request, exc):
    for m in (exc.messages if hasattr(exc, "messages") else [str(exc)]):
        messages.error(request, m)


class SirhLoginView(LoginView):
    authentication_form = LoginForm
    template_name = "registration/login.html"
    redirect_authenticated_user = True


class SirhPasswordChangeView(PasswordChangeView):
    template_name = "registration/password_change.html"
    success_url = reverse_lazy("core:dashboard")

    def form_valid(self, form):
        response = super().form_valid(form)
        user = form.user
        if user.must_change_password:
            user.must_change_password = False
            user.save(update_fields=["must_change_password", "updated_at"])
        messages.success(self.request, "Mot de passe modifié.")
        return response


class UserListView(RbacRequiredMixin, ListView):
    permission_required = "access.view"
    model = User
    paginate_by = 25
    template_name = "accounts/user_list.html"

    def get_queryset(self):
        qs = User.objects.all().prefetch_related("user_roles__role")
        q = self.request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(Q(email__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
        return qs

    def get_template_names(self):
        return ["accounts/_user_table.html"] if self.request.headers.get("HX-Request") else [self.template_name]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["can_create"] = rbac.has_perm(self.request.user, "access.create")
        return ctx


class UserCreateView(RbacRequiredMixin, FormView):
    permission_required = "access.create"
    form_class = UserCreateForm
    template_name = "accounts/user_form.html"

    def form_valid(self, form):
        try:
            user, temp = services.create_user(self.request.user, **form.cleaned_data)
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        messages.warning(
            self.request,
            f"Compte créé. Mot de passe temporaire (affiché une seule fois, à transmettre de façon sécurisée) : {temp}",
        )
        return redirect("accounts:user_detail", pk=user.pk)


class UserDetailView(RbacRequiredMixin, DetailView):
    permission_required = "access.view"
    model = User
    template_name = "accounts/user_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["assignments"] = self.object.user_roles.select_related("role", "entity", "department")
        ctx["assign_form"] = AssignRoleForm()
        from apps.employees.forms import LinkEmployeeForm

        ctx["link_form"] = LinkEmployeeForm(initial={"employee": self.object.employee})
        # le dossier déjà lié doit rester sélectionnable
        qs = ctx["link_form"].fields["employee"].queryset
        if self.object.employee_id:
            from apps.employees.models import Employee

            ctx["link_form"].fields["employee"].queryset = Employee.objects.filter(pk=self.object.employee_id) | qs
        ctx["can_update"] = rbac.has_perm(self.request.user, "access.update")
        ctx["is_self"] = self.object.pk == self.request.user.pk
        return ctx


class UserAssignRoleView(RbacRequiredMixin, View):
    permission_required = "access.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        user = get_object_or_404(User, pk=pk)
        form = AssignRoleForm(request.POST)
        if form.is_valid():
            try:
                services.assign_role(request.user, user, **form.cleaned_data)
                messages.success(request, "Rôle attribué.")
            except ValidationError as exc:
                _flash(request, exc)
        else:
            for errs in form.errors.values():
                for e in errs:
                    messages.error(request, e)
        return redirect("accounts:user_detail", pk=pk)


class UserRevokeRoleView(RbacRequiredMixin, View):
    permission_required = "access.update"
    http_method_names = ["post"]

    def post(self, request, pk, ur_pk):
        ur = get_object_or_404(UserRole.objects.select_related("role", "user"), pk=ur_pk, user_id=pk)
        try:
            services.revoke_role(request.user, ur)
            messages.success(request, "Attribution retirée.")
        except ValidationError as exc:
            _flash(request, exc)
        return redirect("accounts:user_detail", pk=pk)


class UserToggleActiveView(RbacRequiredMixin, View):
    permission_required = "access.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        user = get_object_or_404(User, pk=pk)
        try:
            services.set_user_active(request.user, user, not user.is_active)
            messages.success(request, "Compte activé." if user.is_active else "Compte désactivé.")
        except ValidationError as exc:
            _flash(request, exc)
        return redirect("accounts:user_detail", pk=pk)


class RoleListView(RbacRequiredMixin, ListView):
    permission_required = "access.view"
    model = Role
    template_name = "accounts/role_list.html"


class RoleDetailView(RbacRequiredMixin, DetailView):
    """Matrice des permissions d'un rôle (modules × actions) ; modifiable avec ``access.update``."""

    permission_required = "access.view"
    model = Role
    template_name = "accounts/role_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        current = set(self.object.role_permissions.values_list("permission__code", flat=True))
        rows = []
        for module, (label, actions) in MODULES.items():
            cells = [
                (a, f"{module}.{a}" if a in actions else None, f"{module}.{a}" in current) for a in ACTIONS
            ]
            rows.append((label, cells))
        ctx["actions"] = ACTIONS
        ctx["rows"] = rows
        ctx["field_rows"] = [(code, label, code in current) for code, label in FIELD_PERMISSIONS.items()]
        ctx["sensitive"] = set(PermissionDef.objects.filter(is_sensitive=True).values_list("code", flat=True))
        ctx["can_update"] = rbac.has_perm(self.request.user, "access.update")
        return ctx


class RoleUpdatePermissionsView(RbacRequiredMixin, View):
    permission_required = "access.update"
    http_method_names = ["post"]

    def post(self, request, pk):
        role = get_object_or_404(Role, pk=pk)
        try:
            services.set_role_permissions(request.user, role, request.POST.getlist("perm"))
            rbac.clear_cache(request.user)
            messages.success(request, "Permissions du rôle enregistrées.")
        except ValidationError as exc:
            _flash(request, exc)
        return redirect("accounts:role_detail", pk=pk)
