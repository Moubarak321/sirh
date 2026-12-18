from django.urls import path

from . import views

app_name = "employees"
urlpatterns = [
    path("", views.EmployeeListView.as_view(), name="list"),
    path("nouveau/", views.EmployeeCreateView.as_view(), name="create"),
    path("<int:pk>/", views.EmployeeDetailView.as_view(), name="detail"),
    path("<int:pk>/modifier/", views.EmployeeUpdateView.as_view(), name="update"),
    path("<int:pk>/archiver/", views.EmployeeArchiveView.as_view(), name="archive"),
    path("<int:pk>/restaurer/", views.EmployeeRestoreView.as_view(), name="restore"),
    path("<int:pk>/sortie/", views.EmployeeExitView.as_view(), name="exit"),
    path("<int:pk>/reintegrer/", views.EmployeeReinstateView.as_view(), name="reinstate"),
    path("<int:pk>/banque/", views.BankAccountAddView.as_view(), name="bank_add"),
    path("<int:pk>/urgence/", views.EmergencyContactAddView.as_view(), name="emergency_add"),
    path("<int:pk>/urgence/<int:contact_pk>/retirer/", views.EmergencyContactRemoveView.as_view(), name="emergency_remove"),
    path("<int:pk>/documents/", views.DocumentUploadView.as_view(), name="document_upload"),
    path("<int:pk>/documents/<int:doc_pk>/telecharger/", views.DocumentDownloadView.as_view(), name="document_download"),
    path("<int:pk>/documents/<int:doc_pk>/remplacer/", views.DocumentReplaceView.as_view(), name="document_replace"),
    path("<int:pk>/documents/<int:doc_pk>/archiver/", views.DocumentArchiveView.as_view(), name="document_archive"),
    path("import/", views.ImportListView.as_view(), name="import_list"),
    path("import/nouveau/", views.ImportUploadView.as_view(), name="import_upload"),
    path("import/<int:pk>/colonnes/", views.ImportMappingView.as_view(), name="import_mapping"),
    path("import/<int:pk>/previsualisation/", views.ImportPreviewView.as_view(), name="import_preview"),
    path("import/<int:pk>/rapport/", views.ImportReportView.as_view(), name="import_report"),
    path("import/<int:pk>/rapport.csv", views.ImportReportCsvView.as_view(), name="import_report_csv"),
    path("lier-compte/<int:pk>/", views.UserLinkEmployeeView.as_view(), name="link_user"),
]
