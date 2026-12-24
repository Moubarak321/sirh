from django.urls import path

from . import views

app_name = "leaves"
urlpatterns = [
    path("", views.LeaveRequestListView.as_view(), name="request_list"),
    path("nouvelle/", views.LeaveRequestCreateView.as_view(), name="request_create"),
    path("<int:pk>/", views.LeaveRequestDetailView.as_view(), name="request_detail"),
    path("<int:pk>/annuler/", views.LeaveCancelView.as_view(), name="request_cancel"),
    path("<int:pk>/justificatifs/", views.AttachmentUploadView.as_view(), name="attachment_upload"),
    path("<int:pk>/justificatifs/<int:att_pk>/", views.AttachmentDownloadView.as_view(), name="attachment_download"),
    path("soldes/", views.BalanceListView.as_view(), name="balances"),
    path("soldes/<int:pk>/", views.BalanceDetailView.as_view(), name="balance_detail"),
    path("soldes/<int:pk>/ajuster/", views.AdjustBalanceView.as_view(), name="balance_adjust"),
    path("absences/", views.AbsenceListView.as_view(), name="absence_list"),
    path("absences/nouvelle/", views.AbsenceCreateView.as_view(), name="absence_create"),
    path("jours-feries/", views.HolidayListView.as_view(), name="holidays"),
    path("jours-feries/ajouter/", views.HolidayAddView.as_view(), name="holiday_add"),
    path("jours-feries/<int:pk>/retirer/", views.HolidayRemoveView.as_view(), name="holiday_remove"),
    path("parametres/", views.LeaveConfigView.as_view(), name="config"),
    path("parametres/politique/", views.PolicySaveView.as_view(), name="policy_save"),
    path("parametres/politique/<int:pk>/valider/", views.PolicyValidateView.as_view(), name="policy_validate"),
    path("parametres/acquisition/", views.RunAccrualView.as_view(), name="run_accrual"),
]
