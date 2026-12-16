from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models


class UserCryptoWallet(models.Model):
    """Custodial BSC (BEP-20) wallet for a user (address + encrypted private key)."""

    NETWORK_BSC = "BSC"
    COIN_USDT = "USDT"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="crypto_wallet",
    )
    network = models.CharField(max_length=16, default=NETWORK_BSC)
    coin = models.CharField(max_length=16, default=COIN_USDT)
    address = models.CharField(max_length=80, unique=True)
    encrypted_private_key = models.TextField()
    usdt_balance = models.DecimalField(max_digits=24, decimal_places=6, default=Decimal("0"))
    bnb_balance = models.DecimalField(max_digits=24, decimal_places=6, default=Decimal("0"))
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"UserCryptoWallet<{self.user_id}:{self.address}>"


class CryptoDeposit(models.Model):
    STATUS_PENDING = "PENDING"
    STATUS_CREDITED = "CREDITED"
    STATUS_REJECTED = "REJECTED"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending confirmations"),
        (STATUS_CREDITED, "Credited"),
        (STATUS_REJECTED, "Rejected"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="crypto_deposits",
    )
    wallet = models.ForeignKey(
        UserCryptoWallet,
        on_delete=models.CASCADE,
        related_name="deposits",
    )
    network = models.CharField(max_length=16, default=UserCryptoWallet.NETWORK_BSC)
    coin = models.CharField(max_length=16, default=UserCryptoWallet.COIN_USDT)
    contract_address = models.CharField(max_length=80, default="")
    txid = models.CharField(max_length=255, db_index=True)
    transfer_index = models.PositiveIntegerField(
        default=0,
        help_text="Disambiguates multiple BEP20 transfers in one transaction (log index).",
    )
    from_address = models.CharField(max_length=80, blank=True, default="")
    to_address = models.CharField(max_length=80, blank=True, default="")
    amount_token = models.DecimalField(max_digits=20, decimal_places=6, default=Decimal("0"))
    credited_amount_usd = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    credited_amount_kes = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    confirmations = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    raw_payload = models.JSONField(default=dict, blank=True)
    swept_to_admin = models.BooleanField(default=False, db_index=True)
    sweep_txid = models.CharField(max_length=255, blank=True, default="")
    swept_at = models.DateTimeField(null=True, blank=True)
    detected_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    credited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-detected_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["txid", "to_address", "amount_token", "transfer_index"],
                name="avi_crypto_deposit_transfer_unique",
            ),
        ]

    def __str__(self):
        return f"CryptoDeposit<{self.user_id}:{self.txid}#{self.transfer_index}:{self.status}>"

    @property
    def merchant_transaction_ref(self) -> str:
        ref = f"BSC-{self.txid[:40]}-{self.transfer_index}"
        return ref[:100]


class CryptoDepositRequest(models.Model):
    STATUS_PENDING = "PENDING"
    STATUS_CREDITED = "CREDITED"
    STATUS_CANCELLED = "CANCELLED"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_CREDITED, "Credited"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="crypto_deposit_requests",
    )
    wallet = models.ForeignKey(
        UserCryptoWallet,
        on_delete=models.CASCADE,
        related_name="deposit_requests",
    )
    network = models.CharField(max_length=16, default=UserCryptoWallet.NETWORK_BSC)
    coin = models.CharField(max_length=16, default=UserCryptoWallet.COIN_USDT)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    linked_txid = models.CharField(max_length=255, blank=True, default="")
    amount_token = models.DecimalField(max_digits=20, decimal_places=6, default=Decimal("0"))
    credited_amount_kes = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    note = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    credited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"CryptoDepositRequest<{self.user_id}:{self.status}:{self.linked_txid or '-'}>"


class AdminCryptoWallet(models.Model):
    """Single BSC treasury wallet used to collect (sweep) user deposits."""

    network = models.CharField(max_length=16, default=UserCryptoWallet.NETWORK_BSC)
    coin = models.CharField(max_length=16, default=UserCryptoWallet.COIN_USDT)
    address = models.CharField(max_length=80, unique=True)
    encrypted_private_key = models.TextField()
    usdt_balance = models.DecimalField(max_digits=24, decimal_places=6, default=Decimal("0"))
    bnb_balance = models.DecimalField(max_digits=24, decimal_places=6, default=Decimal("0"))
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="admin_crypto_wallets_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"AdminCryptoWallet<{self.address}>"


class HouseBalance(models.Model):
    """Aggregated house crypto swept balance."""

    name = models.CharField(max_length=32, unique=True, default="default")
    crypto_balance = models.DecimalField(max_digits=24, decimal_places=6, default=Decimal("0"))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"HouseBalance<{self.name}>"
