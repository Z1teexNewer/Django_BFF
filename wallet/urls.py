from django.urls import path

from wallet import views

app_name = "wallet"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("register/", views.register_view, name="register"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("accounts/create/", views.create_account_view, name="create_account"),
    path("deposits/", views.deposit_view, name="deposit"),
    path("transfer/", views.transfer_view, name="transfer"),
    path(
        "accounts/<uuid:account_id>/transactions/",
        views.account_transactions_view,
        name="account_transactions",
    ),
    path("contacts/", views.contacts_view, name="contacts"),
    path("contacts/<int:contact_id>/delete/", views.delete_contact_view, name="delete_contact"),
]
