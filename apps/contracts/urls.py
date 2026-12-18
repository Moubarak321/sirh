from django.urls import path

from . import views

app_name = "contracts"
urlpatterns = [
    path("", views.ContractListView.as_view(), name="list"),
    path("nouveau/", views.ContractCreateView.as_view(), name="create"),
    path("alertes/", views.AlertsView.as_view(), name="alerts"),
    path("affectations/", views.AssignmentListView.as_view(), name="assignment_list"),
    path("affectations/nouvelle/", views.AssignmentCreateView.as_view(), name="assignment_create"),
    path("affectations/<int:pk>/cloturer/", views.AssignmentEndView.as_view(), name="assignment_end"),
    path("<int:pk>/", views.ContractDetailView.as_view(), name="detail"),
    path("<int:pk>/modifier/", views.ContractUpdateView.as_view(), name="update"),
    path("<int:pk>/valider/", views.ContractActivateView.as_view(), name="activate"),
    path("<int:pk>/archiver/", views.ContractArchiveView.as_view(), name="archive"),
    path("<int:pk>/terminer/", views.ContractEndView.as_view(), name="end"),
    path("<int:pk>/renouveler/", views.ContractRenewView.as_view(), name="renew"),
    path("<int:pk>/remuneration/", views.ContractSalaryAddView.as_view(), name="salary_add"),
    path("<int:pk>/suspendre/", views.ContractSuspendView.as_view(), name="suspend"),
    path("<int:pk>/suspensions/<int:susp_pk>/cloturer/", views.SuspensionEndView.as_view(), name="suspension_end"),
    path("<int:pk>/avenant/", views.ContractAmendView.as_view(), name="amend"),
]
