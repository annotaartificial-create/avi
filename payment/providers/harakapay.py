from __future__ import annotations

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


class HarakaPayProvider(BasePaymentProvider):
    """
    HarakaPay Tanzania USSD Push API adapter:
    - Collect: POST /api/v1/collect
    - Status:  GET  /api/v1/status/{order_id}
    - Auth:    X-API-Key header
    """

    name = "harakapay"
    PAID_STATUSES = frozenset({"completed", "complete", "success", "successful", "paid"})
    FAILED_STATUSES = frozenset({"failed", "fail", "rejected", "cancelled", "canceled", "expired", "error"})

    def _get_credentials(self) -> dict[str, str]:
        api_key = (
            getattr(settings, "HARAKAPAY_API_KEY", "").strip()
            or os.getenv("HARAKAPAY_API_KEY", "").strip()
        )
        base_url = (
            getattr(settings, "HARAKAPAY_BASE_URL", "https://harakapay.net").strip()
            or os.getenv("HARAKAPAY_BASE_URL", "https://harakapay.net").strip()
            or "https://harakapay.net"
        ).rstrip("/")
        callback_url = (
            getattr(settings, "HARAKAPAY_CALLBACK_URL", "").strip()
            or os.getenv("HARAKAPAY_CALLBACK_URL", "").strip()
        )

        if not api_key:
            raise PaymentProviderError("HARAKAPAY_API_KEY is missing or not configured in settings/.env")

        return {
            "api_key": api_key,
            "base_url": base_url,
            "callback_url": callback_url,
        }

    @classmethod
    def normalize_phone(cls, phone: str, country: str = "TZ") -> str:
        """
        Normalize Tanzania phone number to local 10-digit format (e.g. 0712345678)
        expected by HarakaPay.
        """
        iso = str(country or "TZ").strip().upper()
        if iso != "TZ":
            raise PaymentProviderError("HarakaPay only supports Tanzania (TZ) mobile money.")

        digits = "".join(c for c in str(phone or "") if c.isdigit())
        if digits.startswith("255") and len(digits) == 12:
            digits = "0" + digits[3:]
        elif len(digits) == 9 and digits[0] in ("6", "7"):
            digits = "0" + digits

        if not re.match(r"^0[67][0-9]{8}$", digits):
            raise PaymentProviderError(
                "Please provide a valid Tanzania phone number (e.g. 0712345678 or 255712345678)."
            )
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
        **kwargs: Any,
    ) -> DepositInitiateResult:
        creds = self._get_credentials()
        country = str(kwargs.get("country") or "TZ").strip().upper()
        clean_phone = self.normalize_phone(phone, country=country)

        raw_tzs = kwargs.get("amount_tzs")
        if raw_tzs is None:
            rate = Decimal(str(getattr(settings, "TZ_TZS_PER_KES", Decimal("20"))))
            if rate <= 0:
                rate = Decimal("20")
            raw_tzs = Decimal(str(amount_kes)) * rate
        amount_int = int(round(float(raw_tzs)))
        if amount_int < 100:
            raise PaymentProviderError("Minimum HarakaPay deposit is 100 TZS.")

        description = str(kwargs.get("description") or f"Deposit {reference}")[:255]
        webhook_url = (callback_url or creds["callback_url"] or "").strip()

        payload: dict[str, Any] = {
            "phone": clean_phone,
            "amount": amount_int,
            "description": description,
        }
        if webhook_url:
            payload["webhook_url"] = webhook_url

        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-API-Key": creds["api_key"],
        }

        url = f"{creds['base_url']}/api/v1/collect"
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=30)
        except requests.RequestException as exc:
            raise PaymentProviderError(f"HarakaPay connection error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError:
            data = {"raw_text": resp.text}

        if not resp.ok or not data.get("success"):
            err_msg = (
                data.get("error")
                or data.get("message")
                or f"HarakaPay request failed (HTTP {resp.status_code})"
            )
            raise PaymentProviderError(str(err_msg), code=str(resp.status_code), payload=data)

        order_id = str(data.get("order_id") or "").strip()
        if not order_id:
            raise PaymentProviderError("HarakaPay did not return an order_id.", payload=data)

        return DepositInitiateResult(
            success=True,
            reference=reference,
            provider_reference=order_id,
            resource_location=order_id,
            message=str(data.get("message") or "USSD push sent to phone"),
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
        order_id = (provider_reference or resource_location or reference or "").strip()
        if not order_id:
            raise PaymentProviderError("Missing order_id to query HarakaPay transaction status.")

        headers = {
            "Accept": "application/json",
            "X-API-Key": creds["api_key"],
        }
        url = f"{creds['base_url']}/api/v1/status/{order_id}"

        try:
            resp = requests.get(url, headers=headers, timeout=30)
        except requests.RequestException as exc:
            raise PaymentProviderError(f"HarakaPay status connection error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError:
            data = {"raw_text": resp.text}

        if resp.status_code == 404:
            return TransactionStatusResult(
                status="pending",
                provider_reference=order_id,
                reason="Transaction not found yet (404)",
                raw_response=data,
            )

        if not resp.ok:
            err_msg = data.get("error") or data.get("message") or f"HarakaPay status check failed (HTTP {resp.status_code})"
            raise PaymentProviderError(str(err_msg), code=str(resp.status_code), payload=data)

        payment_obj = data.get("payment") if isinstance(data.get("payment"), dict) else data
        raw_status = str(payment_obj.get("status") or data.get("status") or "").strip()
        mapped_status = self._map_status(raw_status)
        resolved_order_id = str(payment_obj.get("order_id") or order_id).strip()

        return TransactionStatusResult(
            status=mapped_status,
            provider_reference=resolved_order_id,
            receipt_number=resolved_order_id if mapped_status == "paid" else "",
            reason="" if mapped_status == "paid" else str(data.get("message") or raw_status),
            raw_response=data,
        )

    def parse_webhook(
        self,
        *,
        raw_body: bytes | str | dict,
        headers: dict | None = None,
    ) -> WebhookParseResult:
        if isinstance(raw_body, dict):
            data = raw_body
        elif isinstance(raw_body, bytes):
            data = json.loads(raw_body.decode("utf-8"))
        else:
            data = json.loads(raw_body)

        payment_obj = data.get("payment") if isinstance(data.get("payment"), dict) else data
        order_id = str(payment_obj.get("order_id") or data.get("order_id") or "").strip()
        raw_status = str(payment_obj.get("status") or data.get("status") or "").strip()
        mapped_status = self._map_status(raw_status)

        return WebhookParseResult(
            reference="",
            status=mapped_status,
            provider_reference=order_id,
            receipt_number=order_id if mapped_status == "paid" else "",
            reason="" if mapped_status == "paid" else str(data.get("message") or raw_status),
            raw_response=data,
        )
