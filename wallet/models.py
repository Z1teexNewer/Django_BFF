from django.db import models


class Currency(models.TextChoices):
    RUB = "RUB", "RUB"
    USD = "USD", "USD"
    EUR = "EUR", "EUR"


class SavedContact(models.Model):
    owner_user_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=100)
    account_id = models.UUIDField()
    currency = models.CharField(max_length=3, choices=Currency.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["owner_user_id", "account_id"],
                name="uq_saved_contact_owner_account",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.currency})"
