from __future__ import annotations

import hmac
import json
import logging
import os
import re
from decimal import Decimal
from typing import Any

from django.conf import settings
import requests

from .base import (
    BasePaymentProvider,
    DepositInitiateResult,
    PaymentProviderError,
    TransactionStatusResult,
    WebhookParseResult,
)

logger = logging.getLogger(__name__)


class FlutterwaveProvider(BasePaymentProvider):
    """
    Flutterwave Standard v3 Hosted Checkout adapter:
    - Create Hosted Checkout: POST /v3/payments
    - Verify Transaction:     GET  /v3/transactions/verify_by_reference?tx_ref={reference}
    Supports Tanzania (TZS) and can be extended to additional corridors via COUNTRY_CURRENCIES.
    """

    name = "flutterwave"
    COUNTRY_CURRENCIES = {
        "TZ": "TZS",
        "KE": "KES",
        "UG": "UGX",
        "RW": "RWF",
        "NG": "NGN",
        "GH": "GHS",
        "ZA": "ZAR",
        "US": "USD",
        "GB": "GBP",
    }
    COUNTRY_DIALS = {
        "TZ": "255",
        "KE": "254",
        "UG": "256",
        "RW": "250",
        "NG": "234",
        "GH": "233",
        "ZA": "27",
    }
    PAID_STATUSES = frozenset({"successful", "completed", "complete", "success", "succeeded", "paid"})
    FAILED_STATUSES = frozenset({"failed", "fail", "rejected", "cancelled", "canceled", "expired", "error"})

    def _get_credentials(self) -> dict[str, str]:
        secret_key = (
            getattr(settings, "FLUTTERWAVE_SECRET_KEY", "").strip()
            or os.getenv("FLUTTERWAVE_SECRET_KEY", "").strip()
        )
        public_key = (
            getattr(settings, "FLUTTERWAVE_PUBLIC_KEY", "").strip()
            or os.getenv("FLUTTERWAVE_PUBLIC_KEY", "").strip()
        )
        secret_hash = (
            getattr(settings, "FLUTTERWAVE_SECRET_HASH", "").strip()
            or os.getenv("FLUTTERWAVE_SECRET_HASH", "").strip()
        )
        base_url = (
            getattr(settings, "FLUTTERWAVE_BASE_URL", "https://api.flutterwave.com").strip()
            or os.getenv("FLUTTERWAVE_BASE_URL", "https://api.flutterwave.com").strip()
            or "https://api.flutterwave.com"
        ).rstrip("/")
        redirect_url = (
            getattr(settings, "FLUTTERWAVE_REDIRECT_URL", "").strip()
            or os.getenv("FLUTTERWAVE_REDIRECT_URL", "").strip()
        )
        payment_options = (
            getattr(settings, "FLUTTERWAVE_PAYMENT_OPTIONS", "").strip()
            or os.getenv("FLUTTERWAVE_PAYMENT_OPTIONS", "").strip()
        )

        if not secret_key:
            raise PaymentProviderError("FLUTTERWAVE_SECRET_KEY is missing or not configured in settings/.env")

        return {
            "secret_key": secret_key,
            "public_key": public_key,
            "secret_hash": secret_hash,
            "base_url": base_url,
            "redirect_url": redirect_url,
            "payment_options": payment_options,
        }

    @classmethod
    def normalize_phone(cls, phone: str, country: str = "TZ") -> str:
        """
        Normalize phone number to international digits-only format without '+'.
        Currently validates Tanzania (+255) by default.
        """
        iso = str(country or "TZ").strip().upper()
        dial = cls.COUNTRY_DIALS.get(iso, "255")
        digits = "".join(c for c in str(phone or "") if c.isdigit())

        if digits.startswith("0") and len(digits) >= 9:
            digits = dial + digits[1:]
        elif len(digits) == 9 and digits[0] in ("6", "7", "1"):
            digits = dial + digits

        if iso == "TZ" and not re.match(r"^255[67][0-9]{8}$", digits):
            raise PaymentProviderError(
                "Please provide a valid Tanzania phone number (e.g. 2557XXXXXXXX or 07XXXXXXXX)."
            )
        if len(digits) < 9:
            raise PaymentProviderError("Please provide a valid mobile money phone number.")
        return digits

    @classmethod
    def _map_status(cls, raw_status: str) -> str:
        normalized = str(raw_status or "").strip().lower()
        if normalized in cls.PAID_STATUSES:
            return "paid"
        if normalized in cls.FAILED_STATUSES:
            return "rejected"
        return "pending"

    def initiate_deposit(
        self,
        *,
        reference: str,
        phone: str,
        amount_kes: int,
        amount_usd: Decimal,
        callback_url: str = "",
        country: str = "TZ",
        amount_tzs: int | float | Decimal | None = None,
        description: str = "",
        return_url: str = "",
        customer_name: str = "",
        customer_email: str = "",
        **kwargs: Any,
    ) -> DepositInitiateResult:
        creds = self._get_credentials()
        iso = str(country or "TZ").strip().upper()
        currency = self.COUNTRY_CURRENCIES.get(iso, "TZS")
        clean_phone = self.normalize_phone(phone, country=iso)

        raw_amount = amount_tzs if amount_tzs is not None else amount_kes
        try:
            amount_dec = Decimal(str(raw_amount))
        except Exception as exc:
            raise PaymentProviderError("Invalid deposit amount.") from exc

        if amount_dec <= 0:
            raise PaymentProviderError("Amount must be greater than zero.")

        api_amount: int | float = int(amount_dec) if amount_dec == int(amount_dec) else float(amount_dec)
        clean_ref = str(reference or "").strip()[:100]
        clean_desc = (str(description or "").strip() or f"Deposit {clean_ref}")[:255]
        effective_redirect = (str(return_url or "").strip() or creds["redirect_url"]).strip()
        if not effective_redirect:
            raise PaymentProviderError("Flutterwave redirect_url is required for hosted checkout.")

        email_val = str(customer_email or "").strip() or f"{clean_phone}@customer.local"
        name_val = str(customer_name or "").strip() or clean_phone

        payload: dict[str, Any] = {
            "tx_ref": clean_ref,
            "amount": api_amount,
            "currency": currency,
            "redirect_url": effective_redirect,
            "customer": {
                "email": email_val,
                "phonenumber": clean_phone,
                "name": name_val,
            },
            "customizations": {
                "title": "Wallet Deposit",
                "description": clean_desc,
            },
        }
        if creds["payment_options"]:
            payload["payment_options"] = creds["payment_options"]

        headers = {
            "Authorization": f"Bearer {creds['secret_key']}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        url = f"{creds['base_url']}/v3/payments"
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=30)
        except requests.RequestException as exc:
            raise PaymentProviderError(f"Flutterwave connection error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError:
            raise PaymentProviderError(
                f"Flutterwave returned invalid response (HTTP {resp.status_code})",
                code=str(resp.status_code),
            )

        if resp.status_code >= 400 or str(data.get("status", "")).lower() != "success":
            err_msg = data.get("message") or f"Flutterwave checkout failed (HTTP {resp.status_code})"
            raise PaymentProviderError(str(err_msg), code=str(resp.status_code), payload=data)

        link = str(((data.get("data") or {}).get("link")) or "").strip()
        if not link:
            raise PaymentProviderError("Flutterwave did not return a hosted checkout link.", payload=data)

        data["redirect_url"] = link

        return DepositInitiateResult(
            success=True,
            reference=clean_ref,
            provider_reference=clean_ref,
            resource_location=clean_ref,
            message=str(data.get("message") or "Hosted checkout link created."),
            raw_response=data,
        )

    def query_deposit(
        self,
        *,
        reference: str = "",
        resource_location: str = "",
        provider_reference: str = "",
    ) -> TransactionStatusResult:
        creds = self._get_credentials()
        tx_ref = (reference or provider_reference or resource_location or "").strip()
        if not tx_ref:
            raise PaymentProviderError("Missing tx_ref to verify Flutterwave transaction.")

        headers = {
            "Authorization": f"Bearer {creds['secret_key']}",
            "Accept": "application/json",
        }
        url = f"{creds['base_url']}/v3/transactions/verify_by_reference"

        try:
            resp = requests.get(url, params={"tx_ref": tx_ref}, headers=headers, timeout=30)
        except requests.RequestException as exc:
            raise PaymentProviderError(f"Flutterwave verify connection error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError:
            data = {"raw_text": resp.text}

        if resp.status_code in (400, 404):
            msg = str(data.get("message") or "").lower()
            if "no transaction" in msg or "not found" in msg or resp.status_code == 404:
                return TransactionStatusResult(
                    status="rejected",
                    provider_reference=tx_ref,
                    reason="Payment was cancelled or not completed on Flutterwave.",
                    raw_response=data,
                )

        if resp.status_code >= 400:
            err_msg = data.get("message") or f"Flutterwave verification failed (HTTP {resp.status_code})"
            raise PaymentProviderError(str(err_msg), code=str(resp.status_code), payload=data)

        tx_data = data.get("data") if isinstance(data.get("data"), dict) else data
        raw_status = str(tx_data.get("status") or "").strip()
        mapped_status = self._map_status(raw_status)
        flw_id = str(tx_data.get("id") or tx_data.get("flw_ref") or tx_ref).strip()
        flw_ref = str(tx_data.get("flw_ref") or flw_id).strip()

        return TransactionStatusResult(
            status=mapped_status,
            provider_reference=flw_id,
            receipt_number=flw_ref if mapped_status == "paid" else "",
            reason="" if mapped_status == "paid" else str(tx_data.get("processor_response") or data.get("message") or raw_status),
            raw_response=data,
        )

    def parse_webhook(
        self,
        *,
        raw_body: bytes | str | dict,
        headers: dict | None = None,
    ) -> WebhookParseResult:
        creds = self._get_credentials()
        if creds["secret_hash"] and headers is not None:
            lower_headers = {str(k).lower(): str(v) for k, v in headers.items()}
            sig = lower_headers.get("verif-hash", "").strip()
            if not sig or not hmac.compare_digest(sig, creds["secret_hash"]):
                raise PaymentProviderError("Invalid Flutterwave webhook signature (verif-hash mismatch).")

        if isinstance(raw_body, dict):
            data = raw_body
        elif isinstance(raw_body, bytes):
            data = json.loads(raw_body.decode("utf-8"))
        else:
            data = json.loads(raw_body)

        tx_data = data.get("data") if isinstance(data.get("data"), dict) else data
        tx_ref = str(tx_data.get("tx_ref") or data.get("tx_ref") or "").strip()
        flw_id = str(tx_data.get("id") or tx_data.get("flw_ref") or tx_ref).strip()
        flw_ref = str(tx_data.get("flw_ref") or flw_id).strip()
        raw_status = str(tx_data.get("status") or data.get("status") or "").strip()
        mapped_status = self._map_status(raw_status)

        return WebhookParseResult(
            reference=tx_ref,
            status=mapped_status,
            provider_reference=flw_id,
            receipt_number=flw_ref if mapped_status == "paid" else "",
            reason="" if mapped_status == "paid" else str(tx_data.get("processor_response") or data.get("message") or raw_status),
            raw_response=data,
        )
