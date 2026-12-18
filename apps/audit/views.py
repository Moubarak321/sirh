from django.db.models import Q
from django.utils.dateparse import parse_date
from django.views.generic import ListView

from apps.accounts.mixins import RbacRequiredMixin

from .models import AuditLog


class AuditLogListView(RbacRequiredMixin, ListView):
    """Consultation seule du journal d'audit, avec filtres. Aucune action d'écriture n'est exposée."""

    permission_required = "audit.view"
    model = AuditLog
    paginate_by = 50
    template_name = "audit/auditlog_list.html"

    def get_queryset(self):
        qs = AuditLog.objects.all()
        g = self.request.GET
        if g.get("module"):
            qs = qs.filter(module=g["module"])
        if g.get("action"):
            qs = qs.filter(action=g["action"])
        if g.get("q"):
            qs = qs.filter(Q(user_label__icontains=g["q"]) | Q(object_repr__icontains=g["q"]))
        d1, d2 = parse_date(g.get("from", "") or ""), parse_date(g.get("to", "") or "")
        if d1:
            qs = qs.filter(at__date__gte=d1)
        if d2:
            qs = qs.filter(at__date__lte=d2)
        return qs

    def get_template_names(self):
        if self.request.headers.get("HX-Request"):
            return ["audit/_auditlog_table.html"]
        return [self.template_name]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["actions"] = AuditLog.Action.choices
        ctx["modules"] = list(AuditLog.objects.order_by().values_list("module", flat=True).distinct())
        ctx["filters"] = self.request.GET
        return ctx
