import uuid
from decimal import Decimal
from typing import Any

from django import forms
from django.conf import settings

from wallet.clients.money import decimal_to_minor, format_minor
from wallet.models import Currency

MIN_PASSWORD_BYTES = 8
MAX_PASSWORD_BYTES = 72


def _account_choices(accounts: list[dict[str, Any]]) -> list[tuple[str, str]]:
    choices: list[tuple[str, str]] = []
    for acc in accounts:
        acc_id = str(acc.get("id", ""))
        currency = str(acc.get("currency", ""))
        balance = acc.get("balance", 0)
        short_id = f"{acc_id[:8]}…{acc_id[-4:]}" if len(acc_id) > 13 else acc_id
        label = f"{currency} — {format_minor(int(balance), currency)} ({short_id})"
        choices.append((acc_id, label))
    return choices


class RegisterForm(forms.Form):
    username = forms.CharField(
        label="Имя пользователя",
        max_length=100,
        strip=True,
        widget=forms.TextInput(attrs={"autocomplete": "username", "placeholder": "ivan"}),
    )
    email = forms.EmailField(
        label="Email",
        max_length=255,
        widget=forms.EmailInput(attrs={"autocomplete": "email", "placeholder": "ivan@example.com"}),
    )
    password = forms.CharField(
        label="Пароль",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        help_text="От 8 до 72 байт в UTF-8 (для кириллицы: 1 символ = 2 байта).",
    )
    password_confirm = forms.CharField(
        label="Повторите пароль",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def clean_password(self) -> str:
        password = self.cleaned_data["password"]
        byte_len = len(password.encode("utf-8"))
        if byte_len < MIN_PASSWORD_BYTES or byte_len > MAX_PASSWORD_BYTES:
            raise forms.ValidationError(
                f"Длина пароля должна быть от {MIN_PASSWORD_BYTES} до {MAX_PASSWORD_BYTES} байт "
                f"(сейчас: {byte_len})."
            )
        return password

    def clean(self) -> dict:
        cleaned = super().clean()
        password = cleaned.get("password")
        password_confirm = cleaned.get("password_confirm")
        if password and password_confirm and password != password_confirm:
            self.add_error("password_confirm", "Пароли не совпадают.")
        return cleaned


class LoginForm(forms.Form):
    email = forms.EmailField(
        label="Email",
        max_length=255,
        widget=forms.EmailInput(attrs={"autocomplete": "email", "placeholder": "ivan@example.com"}),
    )
    password = forms.CharField(
        label="Пароль",
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )


class CreateAccountForm(forms.Form):
    currency = forms.ChoiceField(
        label="Валюта счёта",
        choices=Currency.choices,
    )


class _IdempotentMoneyForm(forms.Form):
    """Base form for idempotent money operations with minor-unit conversion and key rotation."""

    amount = forms.DecimalField(
        label="Сумма",
        min_value=Decimal("0.01"),
        max_digits=12,
        decimal_places=2,
        widget=forms.NumberInput(
            attrs={"step": "0.01", "min": "0.01", "placeholder": "15.50"}
        ),
    )
    description = forms.CharField(
        label="Комментарий",
        max_length=500,
        required=False,
        strip=True,
    )
    idempotency_key = forms.UUIDField(widget=forms.HiddenInput())

    def clean_amount(self) -> int:
        amount: Decimal = self.cleaned_data["amount"]
        try:
            return decimal_to_minor(amount)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def clean_description(self) -> str | None:
        desc = self.cleaned_data.get("description", "").strip()
        return desc or None

    def clean_idempotency_key(self) -> str:
        return str(self.cleaned_data["idempotency_key"])

    @classmethod
    def with_rotated_key(
        cls,
        post_data,
        *,
        accounts: list[dict[str, Any]],
        error_message: str,
    ):
        updated = post_data.copy()
        updated["idempotency_key"] = str(uuid.uuid4())
        form = cls(updated, accounts=accounts)
        form.is_valid()
        form.add_error(None, error_message)
        return form


class DepositForm(_IdempotentMoneyForm):
    account_id = forms.ChoiceField(label="Счёт для пополнения")

    field_order = ["account_id", "amount", "description", "idempotency_key"]

    def __init__(self, *args, accounts: list[dict[str, Any]] | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["account_id"].choices = _account_choices(accounts or [])
        max_amount = settings.DEMO_DEPOSIT_MAX_AMOUNT
        self.fields["amount"].max_value = max_amount
        self.fields["amount"].widget.attrs.update({
            "max": str(max_amount),
            "placeholder": "100.00",
        })
        self.fields["description"].widget.attrs["placeholder"] = "Демо-пополнение"

    def clean_amount(self) -> int:
        amount: Decimal = self.cleaned_data["amount"]
        max_amount: Decimal = settings.DEMO_DEPOSIT_MAX_AMOUNT
        if amount > max_amount:
            raise forms.ValidationError(
                f"Максимальная сумма одного демо-пополнения: {max_amount:.2f}."
            )
        return super().clean_amount()


class TransferForm(_IdempotentMoneyForm):
    from_account_id = forms.ChoiceField(label="Счёт списания")
    to_account_id = forms.UUIDField(
        label="UUID счёта получателя",
        widget=forms.TextInput(
            attrs={"placeholder": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"}
        ),
    )

    field_order = ["from_account_id", "to_account_id", "amount", "description", "idempotency_key"]

    def __init__(self, *args, accounts: list[dict[str, Any]] | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["from_account_id"].choices = _account_choices(accounts or [])
        self.fields["description"].widget.attrs["placeholder"] = "Назначение перевода"

    def clean_to_account_id(self) -> str:
        return str(self.cleaned_data["to_account_id"])

    def clean(self) -> dict:
        cleaned = super().clean()
        from_acc = cleaned.get("from_account_id")
        to_acc = cleaned.get("to_account_id")
        if from_acc and to_acc and str(from_acc).lower() == str(to_acc).lower():
            self.add_error(
                "to_account_id",
                "Счёт списания и счёт зачисления должны отличаться.",
            )
        return cleaned


class SavedContactForm(forms.Form):
    name = forms.CharField(
        label="Имя контакта",
        max_length=100,
        strip=True,
        widget=forms.TextInput(attrs={"placeholder": "Алиса (RUB)"}),
    )
    account_id = forms.UUIDField(
        label="UUID счёта",
        widget=forms.TextInput(
            attrs={"placeholder": "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"}
        ),
    )
    currency = forms.ChoiceField(
        label="Валюта счёта",
        choices=Currency.choices,
    )
