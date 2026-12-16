from django.contrib import admin

from .models import (
    AdminCryptoWallet,
    CryptoDeposit,
    CryptoDepositRequest,
    HouseBalance,
    UserCryptoWallet,
)


@admin.register(UserCryptoWallet)
class UserCryptoWalletAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "network", "coin", "address", "usdt_balance", "bnb_balance", "created_at")
    search_fields = ("user__username", "user__email", "address")
    readonly_fields = ("address", "encrypted_private_key", "created_at", "updated_at")


@admin.register(CryptoDeposit)
class CryptoDepositAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "coin",
        "amount_token",
        "credited_amount_kes",
        "confirmations",
        "status",
        "swept_to_admin",
        "txid",
        "detected_at",
    )
    list_filter = ("status", "network", "coin", "swept_to_admin")
    search_fields = ("user__username", "txid", "to_address", "from_address")
    readonly_fields = (
        "txid",
        "transfer_index",
        "raw_payload",
        "detected_at",
        "updated_at",
        "credited_at",
        "swept_at",
        "sweep_txid",
    )


@admin.register(CryptoDepositRequest)
class CryptoDepositRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "user", "network", "coin", "status", "linked_txid", "credited_amount_kes", "created_at")
    list_filter = ("status", "network", "coin")
    search_fields = ("user__username", "linked_txid", "note")


@admin.register(AdminCryptoWallet)
class AdminCryptoWalletAdmin(admin.ModelAdmin):
    list_display = ("id", "address", "network", "coin", "usdt_balance", "bnb_balance", "created_by", "created_at")
    search_fields = ("address", "created_by__username", "created_by__email")
    readonly_fields = ("address", "encrypted_private_key", "created_at", "updated_at")


@admin.register(HouseBalance)
class HouseBalanceAdmin(admin.ModelAdmin):
    list_display = ("name", "crypto_balance", "updated_at")
