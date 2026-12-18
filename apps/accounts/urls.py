from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views

app_name = "accounts"
urlpatterns = [
    path("connexion/", views.SirhLoginView.as_view(), name="login"),
    path("deconnexion/", LogoutView.as_view(), name="logout"),
    path("mot-de-passe/", views.SirhPasswordChangeView.as_view(), name="password_change"),
    path("utilisateurs/", views.UserListView.as_view(), name="user_list"),
    path("utilisateurs/nouveau/", views.UserCreateView.as_view(), name="user_create"),
    path("utilisateurs/<int:pk>/", views.UserDetailView.as_view(), name="user_detail"),
    path("utilisateurs/<int:pk>/roles/", views.UserAssignRoleView.as_view(), name="user_assign_role"),
    path("utilisateurs/<int:pk>/roles/<int:ur_pk>/retirer/", views.UserRevokeRoleView.as_view(), name="user_revoke_role"),
    path("utilisateurs/<int:pk>/activation/", views.UserToggleActiveView.as_view(), name="user_toggle_active"),
    path("roles/", views.RoleListView.as_view(), name="role_list"),
    path("roles/<int:pk>/", views.RoleDetailView.as_view(), name="role_detail"),
    path("roles/<int:pk>/permissions/", views.RoleUpdatePermissionsView.as_view(), name="role_update_permissions"),
]
