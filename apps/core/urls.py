from django.urls import path

from . import views

app_name = "core"
urlpatterns = [
    path("", views.DashboardView.as_view(), name="dashboard"),
    path("entites/", views.EntityListView.as_view(), name="entity_list"),
    path("entites/nouvelle/", views.EntityCreateView.as_view(), name="entity_create"),
    path("entites/<int:pk>/", views.EntityDetailView.as_view(), name="entity_detail"),
    path("entites/<int:pk>/modifier/", views.EntityUpdateView.as_view(), name="entity_update"),
    path("entites/<int:pk>/archiver/", views.EntityArchiveView.as_view(), name="entity_archive"),
    path("entites/<int:pk>/restaurer/", views.EntityRestoreView.as_view(), name="entity_restore"),
    path("departements/", views.DepartmentListView.as_view(), name="department_list"),
    path("departements/nouveau/", views.DepartmentCreateView.as_view(), name="department_create"),
    path("departements/<int:pk>/modifier/", views.DepartmentUpdateView.as_view(), name="department_update"),
    path("departements/<int:pk>/archiver/", views.DepartmentArchiveView.as_view(), name="department_archive"),
    path("departements/<int:pk>/restaurer/", views.DepartmentRestoreView.as_view(), name="department_restore"),
    path("clients/", views.ClientListView.as_view(), name="client_list"),
    path("clients/nouveau/", views.ClientCreateView.as_view(), name="client_create"),
    path("clients/<int:pk>/", views.ClientDetailView.as_view(), name="client_detail"),
    path("clients/<int:pk>/modifier/", views.ClientUpdateView.as_view(), name="client_update"),
    path("clients/<int:pk>/archiver/", views.ClientArchiveView.as_view(), name="client_archive"),
    path("clients/<int:pk>/restaurer/", views.ClientRestoreView.as_view(), name="client_restore"),
    path("clients/<int:pk>/contacts/", views.ClientContactAddView.as_view(), name="client_contact_add"),
    path("clients/<int:pk>/contacts/<int:contact_pk>/retirer/", views.ClientContactArchiveView.as_view(), name="client_contact_archive"),
    path("parametres/", views.ParameterListView.as_view(), name="parameters"),
    path("parametres/modifier/", views.ParameterUpdateView.as_view(), name="parameter_update"),
    path("a-valider/", views.PendingApprovalsView.as_view(), name="approvals"),
    path("a-valider/<int:pk>/decision/", views.ApprovalDecideView.as_view(), name="approval_decide"),
    path("circuits/", views.ApprovalFlowListView.as_view(), name="approval_flows"),
    path("circuits/etapes/<int:pk>/", views.ApprovalStepUpdateView.as_view(), name="approval_step_update"),
]
