from wallet.views.accounts import (
    account_transactions_view,
    create_account_view,
    dashboard_view,
    deposit_view,
)
from wallet.views.auth import login_view, logout_view, register_view
from wallet.views.contacts import contacts_view, delete_contact_view
from wallet.views.transfers import transfer_view

__all__ = [
    "account_transactions_view",
    "contacts_view",
    "create_account_view",
    "dashboard_view",
    "delete_contact_view",
    "deposit_view",
    "login_view",
    "logout_view",
    "register_view",
    "transfer_view",
]
