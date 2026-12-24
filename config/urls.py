from django.conf import settings
from django.conf.urls.static import static
from django.urls import include, path

urlpatterns = [
    path("comptes/", include("apps.accounts.urls")),
    path("audit/", include("apps.audit.urls")),
    path("employes/", include("apps.employees.urls")),
    path("contrats/", include("apps.contracts.urls")),
    path("conges/", include("apps.leaves.urls")),
    path("prets/", include("apps.loans.urls")),
    path("", include("apps.core.urls")),
]
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
