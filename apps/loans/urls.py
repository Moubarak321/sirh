from django.urls import path

from . import views

app_name = "loans"
urlpatterns = [
    path("", views.LoanListView.as_view(), name="list"),
    path("nouveau/", views.LoanRequestView.as_view(), name="request"),
    path("conditions/", views.PolicyListView.as_view(), name="policies"),
    path("conditions/<int:pk>/", views.PolicyUpdateView.as_view(), name="policy_update"),
    path("<int:pk>/", views.LoanDetailView.as_view(), name="detail"),
    path("<int:pk>/decaisser/", views.LoanGrantView.as_view(), name="grant"),
    path("<int:pk>/remboursement/", views.RepaymentView.as_view(), name="repay"),
    path("<int:pk>/annuler/", views.LoanCancelView.as_view(), name="cancel"),
]
