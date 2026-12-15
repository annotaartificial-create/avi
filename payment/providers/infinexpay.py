from __future__ import annotations

import hashlib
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


class InfinexPayProvider(BasePaymentProvider):
    """
    Infinexpay Africa Mobile Money payment adapter.
    Documentation: https://infinexpay.co.ke/api-doc.php
    Supports STK Push / mobile money collections across 15 African countries:
    - POST /api/v2/stkpush.php
    - POST /api/v2/status.php
    - HMAC-SHA256 verified webhooks (X-Webhook-Signature: sha256=...)
    """

    name = "infinexpay"
    ZERO_DECIMAL_COUNTRIES = frozenset({"UG", "TZ", "RW", "CM", "GA", "CG", "SN", "BJ", "CI"})
    COUNTRY_DIAL_PREFIXES = {
        "KE": "254",
        "NG": "234",
        "GH": "233",
        "ZM": "260",
        "CD": "243",
        "SL": "232",
        "UG": "256",
        "TZ": "255",
        "RW": "250",
        "CM": "237",
        "GA": "241",
        "CG": "242",
        "SN": "221",
        "BJ": "229",
        "CI": "225",
    }
    TZ_PHONE_REGEX = re.compile(r"^255[67][0-9]{8}$")
    PAID_STATUSES = frozenset({
        "COMPLETED", "COMPLETE", "SUCCESS", "SUCCESSFUL", "SUCCEEDED",
        "PAID", "CONFIRMED", "SETTLED", "APPROVED",
    })
    FAILED_STATUSES = frozenset({
        "FAILED", "FAIL", "REJECTED", "CANCELLED", "CANCELED",
        "EXPIRED", "DECLINED", "TIMEOUT", "TIMED_OUT", "ERROR",
    })

    def _get_credentials(self) -> dict[str, Any]:
        api_key = (
            getattr(settings, "INFINEXPAY_API_KEY", "").strip()
            or os.getenv("INFINEXPAY_API_KEY", "").strip()
        )
        api_secret = (
            getattr(settings, "INFINEXPAY_API_SECRET", "").strip()
            or os.getenv("INFINEXPAY_API_SECRET", "").strip()
        )
        account_id_raw = (
            str(getattr(settings, "INFINEXPAY_PAYMENT_ACCOUNT_ID", "")).strip()
            or os.getenv("INFINEXPAY_PAYMENT_ACCOUNT_ID", "").strip()
        )
        base_url = (
            getattr(settings, "INFINEXPAY_BASE_URL", "https://infinexpay.co.ke").strip()
            or os.getenv("INFINEXPAY_BASE_URL", "https://infinexpay.co.ke").strip()
            or "https://infinexpay.co.ke"
        ).rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            base_url = "https://infinexpay.co.ke"
        webhook_secret = (
            getattr(settings, "INFINEXPAY_WEBHOOK_SECRET", "").strip()
            or os.getenv("INFINEXPAY_WEBHOOK_SECRET", "").strip()
        )

        if not api_key:
            raise PaymentProviderError("INFINEXPAY_API_KEY is missing or not configured in settings/.env")
        if not api_secret:
            raise PaymentProviderError("INFINEXPAY_API_SECRET is missing or not configured in settings/.env")
        if not account_id_raw:
            raise PaymentProviderError("INFINEXPAY_PAYMENT_ACCOUNT_ID is missing or not configured in settings/.env")

        try:
            payment_account_id = int(account_id_raw)
        except ValueError as exc:
            raise PaymentProviderError(
                f"INFINEXPAY_PAYMENT_ACCOUNT_ID must be an integer, got '{account_id_raw}'"
            ) from exc

        return {
            "api_key": api_key,
            "api_secret": api_secret,
            "payment_account_id": payment_account_id,
            "base_url": base_url,
            "webhook_secret": webhook_secret,
        }

    @classmethod
    def normalize_phone(cls, phone: str, country: str = "TZ") -> str:
        """
        Normalize phone number to international digits-only format without '+'.
        Defaults to Tanzania (255...) when local format (07.../06...) is provided.
        """
        digits = "".join(c for c in str(phone or "") if c.isdigit())
        iso = str(country or "TZ").strip().upper()
        dial = cls.COUNTRY_DIAL_PREFIXES.get(iso, "255")

        if digits.startswith("0") and len(digits) >= 10:
            digits = dial + digits[1:]
        elif len(digits) == 9 and digits[0] in ("6", "7"):
            digits = dial + digits

        if iso == "TZ" and not cls.TZ_PHONE_REGEX.match(digits):
            raise PaymentProviderError(
                "Please provide a valid Tanzania phone number (e.g. 2557XXXXXXXX or 07XXXXXXXX)."
            )
        if len(digits) < 10:
            raise PaymentProviderError("Please provide a valid phone number in international format.")
        return digits

    @staticmethod
    def _extract_error_message(data: dict[str, Any], status_code: int) -> str:
        if not isinstance(data, dict):
            return f"Infinexpay error (HTTP {status_code})"
        return str(
            data.get("message")
            or data.get("error")
            or data.get("detail")
            or f"Infinexpay error (HTTP {status_code})"
        ).strip()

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
        **kwargs: Any,
    ) -> DepositInitiateResult:
        """
        Initiate an Infinexpay STK Push / mobile-money collection:
        POST https://infinexpay.co.ke/api/v2/stkpush.php
        """
        creds = self._get_credentials()
        iso_country = str(country or "TZ").strip().upper()
        clean_phone = self.normalize_phone(phone, country=iso_country)

        raw_amount = amount_tzs if amount_tzs is not None else amount_kes
        try:
            amount_dec = Decimal(str(raw_amount))
        except Exception as exc:
            raise PaymentProviderError("Invalid deposit amount.") from exc

        if amount_dec <= 0:
            raise PaymentProviderError("Deposit amount must be greater than zero.")

        if iso_country in self.ZERO_DECIMAL_COUNTRIES:
            api_amount: int | float = int(round(float(amount_dec)))
        else:
            api_amount = float(amount_dec.quantize(Decimal("0.01")))

        payload: dict[str, Any] = {
            "payment_account_id": creds["payment_account_id"],
            "phone": clean_phone,
            "amount": api_amount,
            "country": iso_country,
        }
        if reference:
            payload["reference"] = str(reference).strip()
        if description:
            payload["description"] = str(description).strip()
        elif reference:
            payload["description"] = f"Deposit {reference}"

        headers = {
            "X-API-Key": creds["api_key"],
            "X-API-Secret": creds["api_secret"],
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        url = f"{creds['base_url']}/api/v2/stkpush.php"

        logger.info(
            "InfinexPay initiate_deposit: country=%s, phone=%s, amount=%s, ref=%s, account_id=%s",
            iso_country,
            clean_phone,
            api_amount,
            reference,
            creds["payment_account_id"],
        )

        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=60)
        except requests.RequestException as exc:
            logger.error("InfinexPay stkpush network error: %s", exc)
            raise PaymentProviderError(f"Infinexpay network error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError:
            logger.error("InfinexPay returned non-JSON response (%s): %s", resp.status_code, resp.text[:300])
            raise PaymentProviderError(
                f"Infinexpay returned invalid response (HTTP {resp.status_code})",
                code=str(resp.status_code),
            )

        if resp.status_code not in (200, 201, 202) or not data.get("success"):
            err_msg = self._extract_error_message(data, resp.status_code)
            logger.error("InfinexPay stkpush rejected (%s): %s", resp.status_code, data)
            raise PaymentProviderError(err_msg, code=str(resp.status_code), payload=data)

        tx_id = str(
            data.get("transaction_id")
            or data.get("checkout_request_id")
            or ""
        ).strip()
        action = str(data.get("action") or "prompt").strip().lower()
        redirect_url = str(data.get("redirect_url") or "").strip()

        message = str(
            data.get("message")
            or f"Payment request sent to {clean_phone}. Confirm the prompt on your phone."
        ).strip()
        if action == "redirect" and redirect_url:
            message = f"{message} Complete payment at: {redirect_url}"

        return DepositInitiateResult(
            success=True,
            reference=reference,
            provider_reference=tx_id,
            resource_location=tx_id,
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
        Query Infinexpay for transaction status:
        POST https://infinexpay.co.ke/api/v2/status.php
        """
        creds = self._get_credentials()
        headers = {
            "X-API-Key": creds["api_key"],
            "X-API-Secret": creds["api_secret"],
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = f"{creds['base_url']}/api/v2/status.php"

        candidates: list[str] = []
        for cand in (provider_reference, resource_location, reference):
            cand_str = str(cand or "").strip()
            if cand_str and cand_str not in candidates:
                candidates.append(cand_str)

        if not candidates:
            raise PaymentProviderError("A valid transaction_id or reference is required to query Infinexpay status.")

        data: dict[str, Any] = {}
        last_http_code = 200

        for tx_id_cand in candidates:
            try:
                resp = requests.post(url, json={"transaction_id": tx_id_cand}, headers=headers, timeout=30)
                last_http_code = resp.status_code
            except requests.RequestException as exc:
                logger.error("InfinexPay status query network error for %s: %s", tx_id_cand, exc)
                continue

            logger.info("InfinexPay status response [%s] for %s: %s", resp.status_code, tx_id_cand, resp.text[:500])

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
                reason=f"Transaction is still processing (HTTP {last_http_code}). Please wait a moment and try again.",
                raw_response={"status_code": last_http_code, "note": "Transaction not yet found or awaiting confirmation"},
            )

        tx_data = data.get("data") if isinstance(data.get("data"), dict) else data
        if isinstance(tx_data.get("transaction"), dict):
            tx_data = tx_data["transaction"]

        raw_status = str(
            tx_data.get("status")
            or tx_data.get("transaction_status")
            or tx_data.get("payment_status")
            or data.get("status")
            or ""
        ).strip().upper()
        is_paid_flag = tx_data.get("paid") is True or data.get("paid") is True

        tx_id = str(
            tx_data.get("transaction_id")
            or data.get("transaction_id")
            or provider_reference
            or ""
        ).strip()
        receipt = str(
            tx_data.get("mpesa_receipt")
            or tx_data.get("receipt_number")
            or tx_data.get("provider_reference")
            or data.get("mpesa_receipt")
            or tx_id
        ).strip()
        reason = str(
            tx_data.get("reason")
            or tx_data.get("result_desc")
            or data.get("message")
            or f"Status: {raw_status or 'PENDING'}"
        ).strip()

        if is_paid_flag or raw_status in self.PAID_STATUSES:
            return TransactionStatusResult(
                status="paid",
                provider_reference=tx_id,
                receipt_number=receipt or tx_id,
                reason="Payment confirmed via Infinexpay status query",
                raw_response=data,
            )

        if raw_status in self.FAILED_STATUSES:
            return TransactionStatusResult(
                status="rejected",
                provider_reference=tx_id,
                receipt_number=receipt,
                reason=reason or f"Payment {raw_status.lower()}",
                raw_response=data,
            )

        return TransactionStatusResult(
            status="pending",
            provider_reference=tx_id,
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
        """
        Parse incoming Infinexpay webhook callback and verify X-Webhook-Signature
        (sha256=<hmac_sha256>) when INFINEXPAY_WEBHOOK_SECRET is configured.
        """
        body_bytes: bytes = b""
        payload: dict[str, Any] = {}

        if isinstance(raw_body, dict):
            payload = raw_body
            body_bytes = json.dumps(raw_body).encode("utf-8")
        elif not raw_body:
            payload = {}
        else:
            try:
                body_bytes = raw_body if isinstance(raw_body, bytes) else str(raw_body).encode("utf-8")
                body_str = body_bytes.decode("utf-8")
                payload = json.loads(body_str) if body_str.strip() else {}
            except Exception as exc:
                raise PaymentProviderError(f"Could not parse InfinexPay webhook JSON: {exc}") from exc

        norm_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        sig_header = norm_headers.get("x-webhook-signature", "").strip()
        webhook_secret = (
            getattr(settings, "INFINEXPAY_WEBHOOK_SECRET", "").strip()
            or os.getenv("INFINEXPAY_WEBHOOK_SECRET", "").strip()
        )

        if sig_header and webhook_secret and body_bytes:
            expected = "sha256=" + hmac.new(
                webhook_secret.encode("utf-8"),
                body_bytes,
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(expected, sig_header):
                logger.warning("InfinexPay webhook signature mismatch.")
                raise PaymentProviderError("Invalid InfinexPay webhook signature")

        tx_data = payload.get("data") if isinstance(payload.get("data"), dict) else payload

        reference = str(
            tx_data.get("reference")
            or payload.get("reference")
            or tx_data.get("client_reference")
            or ""
        ).strip()
        tx_id = str(
            tx_data.get("transaction_id")
            or payload.get("transaction_id")
            or ""
        ).strip()
        receipt = str(
            tx_data.get("mpesa_receipt")
            or tx_data.get("receipt_number")
            or payload.get("mpesa_receipt")
            or tx_id
        ).strip()

        status_text = str(
            tx_data.get("status")
            or payload.get("status")
            or ""
        ).strip().upper()
        reason = str(
            tx_data.get("reason")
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
            reference=reference,
            status=normalized_status,
            provider_reference=tx_id,
            receipt_number=receipt or tx_id,
            reason=reason,
            raw_response=payload,
        )
