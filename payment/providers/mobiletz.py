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


class MobileTzProvider(BasePaymentProvider):
    """
    OptimaPayBridge Tanzania Mobile Money payment adapter.
    Supports VODACOM, YAS, AIRTEL, and HALOTEL collections in TZS:
    - POST /api/v2/godigital/tz/collect
    - GET  /api/v2/godigital/tz/status/{identifier}
    """

    name = "mobiletz"
    SUPPORTED_PROVIDERS = ("VODACOM", "YAS", "AIRTEL", "HALOTEL")
    PHONE_REGEX = re.compile(r"^255[67][0-9]{8}$")
    MAX_AMOUNT_TZS = Decimal("100000000")
    PAID_STATUSES = frozenset({
        "COMPLETED", "COMPLETE", "SUCCESS", "SUCCESSFUL", "SUCCEEDED",
        "PAID", "CONFIRMED", "SETTLED", "APPROVED",
    })
    FAILED_STATUSES = frozenset({
        "FAILED", "FAIL", "REJECTED", "CANCELLED", "CANCELED",
        "EXPIRED", "DECLINED", "TIMEOUT", "TIMED_OUT", "ERROR",
    })

    def _get_credentials(self) -> dict[str, str]:
        api_key = (
            getattr(settings, "MOBILETZ_API_KEY", "").strip()
            or os.getenv("MOBILETZ_API_KEY", "").strip()
        )
        api_secret = (
            getattr(settings, "MOBILETZ_API_SECRET", "").strip()
            or os.getenv("MOBILETZ_API_SECRET", "").strip()
        )
        base_url = (
            getattr(settings, "MOBILETZ_BASE_URL", "https://global.optimapaybridge.co.ke").strip()
            or os.getenv("MOBILETZ_BASE_URL", "https://global.optimapaybridge.co.ke").strip()
            or "https://global.optimapaybridge.co.ke"
        ).rstrip("/")
        callback_url = (
            getattr(settings, "MOBILETZ_CALLBACK_URL", "").strip()
            or os.getenv("MOBILETZ_CALLBACK_URL", "").strip()
        )

        if not api_key:
            raise PaymentProviderError("MOBILETZ_API_KEY is missing or not configured in settings/.env")

        if not api_secret:
            raise PaymentProviderError("MOBILETZ_API_SECRET is missing or not configured in settings/.env")

        return {
            "api_key": api_key,
            "api_secret": api_secret,
            "base_url": base_url,
            "callback_url": callback_url,
        }

    @classmethod
    def normalize_phone(cls, phone: str, country: str = "TZ") -> str:
        """
        Normalize Tanzania phone numbers to international format 255[67]XXXXXXXX.
        Accepts 2557XXXXXXXX, +2557XXXXXXXX, 07XXXXXXXX, 06XXXXXXXX, or 9-digit 7XXXXXXXX/6XXXXXXXX.
        """
        if str(country or "TZ").strip().upper() != "TZ":
            raise PaymentProviderError("The mobiletz provider only supports Tanzania (TZ).")
        digits = "".join(c for c in str(phone or "") if c.isdigit())
        if digits.startswith("0") and len(digits) == 10:
            digits = "255" + digits[1:]
        elif len(digits) == 9 and digits[0] in ("6", "7"):
            digits = "255" + digits

        if not cls.PHONE_REGEX.match(digits):
            raise PaymentProviderError(
                "Please provide a valid Tanzania phone number (e.g. 2557XXXXXXXX or 07XXXXXXXX)."
            )
        return digits

    @classmethod
    def validate_provider_code(cls, provider_code: str) -> str:
        """Validate that providerCode is one of VODACOM, YAS, AIRTEL, or HALOTEL."""
        code = str(provider_code or "").strip().upper()
        if code not in cls.SUPPORTED_PROVIDERS:
            supported = ", ".join(cls.SUPPORTED_PROVIDERS)
            raise PaymentProviderError(
                f"Please select a valid Tanzania mobile network ({supported})."
            )
        return code

    @staticmethod
    def _extract_error_message(data: dict[str, Any], status_code: int) -> str:
        """Extract human-readable error message from OptimaPayBridge / Laravel error responses."""
        if not isinstance(data, dict):
            return f"Tanzania Mobile Money error (HTTP {status_code})"

        errors = data.get("errors")
        if isinstance(errors, dict):
            for field_errors in errors.values():
                if isinstance(field_errors, list) and field_errors:
                    return str(field_errors[0])
                if isinstance(field_errors, str) and field_errors.strip():
                    return field_errors.strip()

        return (
            str(
                data.get("message")
                or data.get("error")
                or data.get("error_message")
                or f"Tanzania Mobile Money error (HTTP {status_code})"
            ).strip()
        )

    def initiate_deposit(
        self,
        *,
        reference: str,
        phone: str,
        amount_kes: int,
        amount_usd: Decimal,
        callback_url: str = "",
        provider_code: str = "",
        amount_tzs: int | float | Decimal | None = None,
        description: str = "",
        **kwargs: Any,
    ) -> DepositInitiateResult:
        """
        Initiate a Tanzania mobile-money collection:
        POST https://global.optimapaybridge.co.ke/api/v2/godigital/tz/collect
        """
        creds = self._get_credentials()
        valid_provider_code = self.validate_provider_code(provider_code)
        clean_phone = self.normalize_phone(phone)

        raw_amount = amount_tzs if amount_tzs is not None else amount_kes
        try:
            amount_dec = Decimal(str(raw_amount))
        except Exception as exc:
            raise PaymentProviderError("Invalid TZS deposit amount.") from exc

        if amount_dec <= 0 or amount_dec > self.MAX_AMOUNT_TZS:
            raise PaymentProviderError("Amount must be greater than 0 and no greater than 100,000,000 TZS.")

        api_amount: int | float = int(amount_dec) if amount_dec == int(amount_dec) else float(amount_dec)
        clean_ref = str(reference or "").strip()[:100]
        clean_desc = (str(description or "").strip() or f"Deposit {clean_ref}")[:255]
        effective_callback = (callback_url or creds["callback_url"]).strip()[:255]

        payload: dict[str, Any] = {
            "providerCode": valid_provider_code,
            "phone": clean_phone,
            "amount": api_amount,
        }
        if clean_ref:
            payload["reference"] = clean_ref
        if clean_desc:
            payload["description"] = clean_desc
        if effective_callback:
            payload["callback_url"] = effective_callback

        headers = {
            "X-API-KEY": creds["api_key"],
            "X-API-SECRET": creds["api_secret"],
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        url = f"{creds['base_url']}/api/v2/godigital/tz/collect"

        logger.info(
            "MobileTz initiate_deposit: providerCode=%s, phone=%s, amount_tzs=%s, ref=%s",
            valid_provider_code,
            clean_phone,
            api_amount,
            clean_ref,
        )

        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=30)
        except requests.RequestException as exc:
            logger.error("MobileTz collect request failed: %s", exc)
            raise PaymentProviderError(f"Tanzania Mobile Money network error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError:
            logger.error("MobileTz returned non-JSON response (%s): %s", resp.status_code, resp.text[:300])
            raise PaymentProviderError(
                f"Tanzania Mobile Money returned invalid response (HTTP {resp.status_code})",
                code=str(resp.status_code),
            )

        if resp.status_code not in (200, 201, 202) or not data.get("success"):
            err_msg = self._extract_error_message(data, resp.status_code)
            logger.error("MobileTz collection rejected (%s): %s", resp.status_code, data)
            raise PaymentProviderError(err_msg, code=str(resp.status_code), payload=data)

        tx_data = data.get("data") if isinstance(data.get("data"), dict) else data
        transaction_id = str(tx_data.get("transaction_id") or "").strip()
        gd_reference = str(tx_data.get("reference") or "").strip()
        status_val = str(tx_data.get("status") or "PENDING").strip().upper()

        if status_val in ("FAILED", "REJECTED", "CANCELLED", "CANCELED"):
            err_msg = str(data.get("message") or f"Payment request was {status_val.lower()}.").strip()
            raise PaymentProviderError(err_msg, code=status_val, payload=data)

        provider_ref = gd_reference or transaction_id
        message = str(
            data.get("message")
            or f"Payment request sent to {clean_phone} ({valid_provider_code}). Confirm the prompt on your phone."
        ).strip()

        return DepositInitiateResult(
            success=True,
            reference=reference,
            provider_reference=provider_ref,
            resource_location=transaction_id or gd_reference,
            message=message,
            raw_response=data,
        )

    def query_deposit(
        self,
        *,
        reference: str = "",
        resource_location: str = "",
        provider_reference: str = "",
    ) -> TransactionStatusResult:
        """
        Query OptimaPayBridge for Tanzania transaction status:
        GET /api/v2/godigital/tz/status/{identifier}
        """
        creds = self._get_credentials()
        headers = {
            "X-API-KEY": creds["api_key"],
            "X-API-SECRET": creds["api_secret"],
            "Accept": "application/json",
        }

        candidates: list[str] = []
        for cand in (provider_reference, resource_location, reference):
            cand_str = str(cand or "").strip()
            if cand_str and cand_str not in candidates:
                candidates.append(cand_str)

        if not candidates:
            raise PaymentProviderError("A valid transaction ID or reference is required to query MobileTz status.")

        data: dict[str, Any] = {}
        last_http_code = 200

        for identifier in candidates:
            url = f"{creds['base_url']}/api/v2/godigital/tz/status/{identifier}"
            try:
                resp = requests.get(url, headers=headers, timeout=25)
                last_http_code = resp.status_code
            except requests.RequestException as exc:
                logger.error("MobileTz status query network error for %s: %s", identifier, exc)
                continue

            logger.info("MobileTz status response [%s] for %s: %s", resp.status_code, identifier, resp.text[:500])

            if resp.status_code == 404:
                continue

            if resp.status_code in (401, 403):
                try:
                    err_data = resp.json()
                except ValueError:
                    err_data = {}
                raise PaymentProviderError(
                    self._extract_error_message(err_data, resp.status_code),
                    code=str(resp.status_code),
                    payload=err_data if isinstance(err_data, dict) else {},
                )

            try:
                resp_json = resp.json()
            except ValueError:
                continue

            if resp.status_code in (200, 201, 202) and isinstance(resp_json, dict):
                data = resp_json
                break

        if not data:
            return TransactionStatusResult(
                status="pending",
                provider_reference=provider_reference or resource_location,
                reason=f"Transaction is still processing (HTTP {last_http_code}). Please wait a moment and click Check Status again.",
                raw_response={"status_code": last_http_code, "note": "Transaction not yet found or awaiting confirmation"},
            )

        tx_data = data.get("data") if isinstance(data.get("data"), dict) else data
        if isinstance(tx_data.get("transaction"), dict):
            tx_data = tx_data["transaction"]

        raw_status = str(
            tx_data.get("status")
            or tx_data.get("transaction_status")
            or tx_data.get("payment_status")
            or tx_data.get("state")
            or data.get("status")
            or ""
        ).strip().upper()
        is_paid_flag = tx_data.get("paid") is True or data.get("paid") is True
        tx_ref = str(tx_data.get("reference") or provider_reference or "").strip()
        tx_id = str(tx_data.get("transaction_id") or tx_data.get("id") or "").strip()
        receipt = str(
            tx_data.get("receipt_number")
            or tx_data.get("mpesa_receipt")
            or tx_data.get("provider_reference")
            or tx_ref
            or tx_id
        ).strip()
        reason = str(
            tx_data.get("reason")
            or tx_data.get("result_desc")
            or tx_data.get("status_description")
            or data.get("message")
            or f"Status: {raw_status or 'PENDING'}"
        ).strip()

        if is_paid_flag or raw_status in self.PAID_STATUSES:
            return TransactionStatusResult(
                status="paid",
                provider_reference=tx_ref or tx_id,
                receipt_number=receipt or tx_ref or tx_id,
                reason="Payment confirmed via Tanzania Mobile Money status query",
                raw_response=data,
            )

        if raw_status in self.FAILED_STATUSES:
            return TransactionStatusResult(
                status="rejected",
                provider_reference=tx_ref or tx_id,
                receipt_number=receipt,
                reason=reason or f"Payment {raw_status.lower()}",
                raw_response=data,
            )

        return TransactionStatusResult(
            status="pending",
            provider_reference=tx_ref or tx_id,
            receipt_number=receipt,
            reason=reason or "Waiting for mobile money confirmation...",
            raw_response=data,
        )

    def parse_webhook(
        self,
        *,
        raw_body: bytes | str | dict,
        headers: dict | None = None,
    ) -> WebhookParseResult:
        """Parse incoming OptimaPayBridge Tanzania callback payload."""
        if isinstance(raw_body, dict):
            payload: dict[str, Any] = raw_body
        elif not raw_body:
            payload = {}
        else:
            try:
                body_str = raw_body.decode("utf-8") if isinstance(raw_body, bytes) else str(raw_body)
                payload = json.loads(body_str) if body_str.strip() else {}
            except Exception as exc:
                raise PaymentProviderError(f"Could not parse MobileTz webhook JSON: {exc}") from exc

        tx_data = payload.get("data") if isinstance(payload.get("data"), dict) else payload

        client_ref = str(
            tx_data.get("client_reference")
            or payload.get("client_reference")
            or tx_data.get("external_reference")
            or tx_data.get("reference")
            or payload.get("reference")
            or ""
        ).strip()

        provider_ref = str(
            tx_data.get("reference")
            or tx_data.get("transaction_id")
            or payload.get("transaction_id")
            or ""
        ).strip()

        receipt = str(
            tx_data.get("receipt_number")
            or tx_data.get("provider_reference")
            or provider_ref
        ).strip()

        status_text = str(
            tx_data.get("status")
            or tx_data.get("transaction_status")
            or tx_data.get("payment_status")
            or payload.get("status")
            or ""
        ).strip().upper()
        reason = str(
            tx_data.get("reason")
            or tx_data.get("result_desc")
            or payload.get("message")
            or f"Status: {status_text or 'PENDING'}"
        ).strip()

        if tx_data.get("paid") is True or payload.get("paid") is True or status_text in self.PAID_STATUSES:
            normalized_status = "paid"
        elif status_text in self.FAILED_STATUSES:
            normalized_status = "rejected"
        else:
            normalized_status = "pending"

        return WebhookParseResult(
            reference=client_ref,
            status=normalized_status,
            provider_reference=provider_ref,
            receipt_number=receipt or provider_ref,
            reason=reason,
            raw_response=payload,
        )
