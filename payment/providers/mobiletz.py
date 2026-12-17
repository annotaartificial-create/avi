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


class MobileTzProvider(BasePaymentProvider):
    """
    OptimaPayBridge Global API v2.0 payment adapter:
    - Create Payment: POST /api/v2/jjuma/create
    - Verify / Status: GET /api/v2/jjuma/status/{transactionId}
    Supports Tanzania (TZS), Uganda (UGX), Kenya (KES), and other Global API v2.0 corridors.
    """

    name = "mobiletz"
    COUNTRY_CURRENCIES = {
        "TZ": "TZS",
        "UG": "UGX",
        "KE": "KES",
        "RW": "RWF",
        "NG": "NGN",
        "GH": "GHS",
        "ZA": "ZAR",
        "US": "USD",
        "GB": "GBP",
    }
    COUNTRY_DIALS = {
        "TZ": "255",
        "UG": "256",
        "KE": "254",
        "RW": "250",
        "NG": "234",
        "GH": "233",
        "ZA": "27",
    }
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
        callback_secret = (
            getattr(settings, "OPB_CALLBACK_SECRET", "").strip()
            or os.getenv("OPB_CALLBACK_SECRET", "").strip()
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
            "callback_secret": callback_secret,
        }

    @classmethod
    def normalize_phone(cls, phone: str, country: str = "TZ") -> str:
        """
        Normalize phone number to international digits-only format without '+'.
        Supports TZ (+255), UG (+256), KE (+254), etc.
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
        if iso == "UG" and not re.match(r"^256[37][0-9]{8}$", digits):
            raise PaymentProviderError(
                "Please provide a valid Uganda phone number (e.g. 2567XXXXXXXX or 07XXXXXXXX)."
            )
        if len(digits) < 9:
            raise PaymentProviderError("Please provide a valid phone number.")
        return digits

    @staticmethod
    def _extract_error_message(data: dict[str, Any], status_code: int) -> str:
        if not isinstance(data, dict):
            return f"OptimaPayBridge error (HTTP {status_code})"
        msg = data.get("message") or data.get("error") or data.get("detail")
        errors = data.get("errors")
        if isinstance(errors, dict) and errors:
            first_err = next(iter(errors.values()))
            if isinstance(first_err, list) and first_err:
                msg = f"{msg}: {first_err[0]}" if msg else str(first_err[0])
            elif first_err:
                msg = f"{msg}: {first_err}" if msg else str(first_err)
        return str(msg or f"OptimaPayBridge error (HTTP {status_code})").strip()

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
        cancel_redirect_url: str = "",
        customer_name: str = "",
        customer_email: str = "",
        **kwargs: Any,
    ) -> DepositInitiateResult:
        """
        Initiate a Global API v2.0 payment:
        POST https://global.optimapaybridge.co.ke/api/v2/jjuma/create
        """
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
        effective_callback = (callback_url or creds["callback_url"]).strip()[:255]

        payload: dict[str, Any] = {
            "amount": api_amount,
            "currency": currency,
            "payment_method": "auto",
            "phone": f"+{clean_phone}" if not str(clean_phone).startswith("+") else clean_phone,
            "description": clean_desc,
            "idempotency_key": clean_ref,
        }
        if customer_name:
            payload["customer_name"] = str(customer_name).strip()[:120]
        if customer_email:
            payload["customer_email"] = str(customer_email).strip()[:150]
        if return_url:
            payload["return_url"] = str(return_url).strip()[:255]
        if cancel_redirect_url:
            payload["cancel_redirect_url"] = str(cancel_redirect_url).strip()[:255]
        if effective_callback:
            payload["callback_url"] = effective_callback

        headers = {
            "X-API-KEY": creds["api_key"],
            "X-API-SECRET": creds["api_secret"],
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        url = f"{creds['base_url']}/api/v2/jjuma/create"

        logger.info(
            "OptimaPay Global v2 create: country=%s, currency=%s, phone=%s, amount=%s, ref=%s",
            iso,
            currency,
            clean_phone,
            api_amount,
            clean_ref,
        )

        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=30)
        except requests.RequestException as exc:
            logger.error("OptimaPay Global v2 create failed: %s", exc)
            raise PaymentProviderError(f"Global payment network error: {exc}") from exc

        try:
            data = resp.json()
        except ValueError:
            logger.error("OptimaPay Global v2 non-JSON response (%s): %s", resp.status_code, resp.text[:300])
            raise PaymentProviderError(
                f"Global payment returned invalid response (HTTP {resp.status_code})",
                code=str(resp.status_code),
            )

        if resp.status_code >= 400 or not data.get("ok", data.get("success", False)):
            err_msg = self._extract_error_message(data, resp.status_code)
            logger.error("OptimaPay Global v2 rejected (%s): %s", resp.status_code, data)
            raise PaymentProviderError(err_msg, code=str(resp.status_code), payload=data)

        tx_data = data.get("data") if isinstance(data.get("data"), dict) else data
        transaction_id = str(
            tx_data.get("transaction_id")
            or tx_data.get("payment_id")
            or tx_data.get("checkout_id")
            or tx_data.get("id")
            or data.get("transaction_id")
            or data.get("payment_id")
            or data.get("id")
            or ""
        ).strip()
        opb_reference = str(
            tx_data.get("reference")
            or data.get("reference")
            or ""
        ).strip()
        checkout_url = str(
            tx_data.get("checkout_url")
            or tx_data.get("redirect_url")
            or tx_data.get("payment_url")
            or tx_data.get("url")
            or data.get("checkout_url")
            or data.get("redirect_url")
            or data.get("payment_url")
            or ""
        ).strip()

        provider_ref = transaction_id or opb_reference or clean_ref
        if checkout_url and isinstance(data, dict) and not data.get("redirect_url"):
            data["redirect_url"] = checkout_url

        message = str(
            data.get("message")
            or f"Payment checkout created for {clean_phone} ({currency}). Complete payment to confirm."
        ).strip()

        return DepositInitiateResult(
            success=True,
            reference=reference,
            provider_reference=provider_ref,
            resource_location=transaction_id or opb_reference,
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
        Query OptimaPayBridge Global API v2.0 for transaction status:
        GET /api/v2/jjuma/status/{transactionId}
        """
        creds = self._get_credentials()
        candidates: list[str] = []
        for raw_id in (resource_location, provider_reference, reference):
            val = str(raw_id or "").strip()
            if val and val not in candidates:
                candidates.append(val)

        if not candidates:
            raise PaymentProviderError("Missing transaction identifier for status query.")

        headers = {
            "X-API-KEY": creds["api_key"],
            "X-API-SECRET": creds["api_secret"],
            "Accept": "application/json",
        }

        endpoints = [
            f"{creds['base_url']}/api/v2/jjuma/status/{{ident}}",
            f"{creds['base_url']}/api/v2/godigital/tz/status/{{ident}}",
        ]

        last_reason = "Transaction is still pending."
        last_raw: dict[str, Any] = {}

        for template in endpoints:
            for ident in candidates:
                url = template.format(ident=ident)
                try:
                    resp = requests.get(url, headers=headers, timeout=20)
                except requests.RequestException as exc:
                    logger.warning("OptimaPay status check error for %s: %s", url, exc)
                    last_reason = f"Network error checking status: {exc}"
                    continue

                try:
                    data = resp.json()
                except ValueError:
                    last_reason = f"Invalid JSON from status endpoint (HTTP {resp.status_code})."
                    continue

                if resp.status_code == 404:
                    last_reason = self._extract_error_message(data, resp.status_code)
                    last_raw = data if isinstance(data, dict) else {}
                    continue

                if resp.status_code >= 400:
                    return TransactionStatusResult(
                        status="pending",
                        provider_reference=provider_reference or ident,
                        reason=self._extract_error_message(data, resp.status_code),
                        raw_response=data if isinstance(data, dict) else {},
                    )

                tx_data = data.get("data") if isinstance(data.get("data"), dict) else data
                raw_status = str(
                    tx_data.get("status")
                    or data.get("status")
                    or tx_data.get("payment_status")
                    or ""
                ).strip().upper()
                tx_id = str(
                    tx_data.get("transaction_id")
                    or tx_data.get("id")
                    or provider_reference
                    or ident
                ).strip()
                receipt = str(
                    tx_data.get("mpesa_receipt_number")
                    or tx_data.get("receipt_number")
                    or tx_data.get("receipt")
                    or tx_data.get("reference")
                    or tx_id
                ).strip()

                if raw_status in self.PAID_STATUSES:
                    return TransactionStatusResult(
                        status="paid",
                        provider_reference=tx_id,
                        receipt_number=receipt,
                        reason="Payment confirmed",
                        raw_response=data,
                    )

                if raw_status in self.FAILED_STATUSES:
                    return TransactionStatusResult(
                        status="rejected",
                        provider_reference=tx_id,
                        reason=str(tx_data.get("message") or data.get("message") or f"Payment {raw_status.lower()}."),
                        raw_response=data,
                    )

                return TransactionStatusResult(
                    status="pending",
                    provider_reference=tx_id,
                    reason=str(tx_data.get("message") or data.get("message") or "Transaction is still pending."),
                    raw_response=data,
                )

        return TransactionStatusResult(
            status="pending",
            provider_reference=provider_reference or candidates[0],
            reason=last_reason,
            raw_response=last_raw,
        )

    def parse_webhook(self, request_body: bytes, headers: dict[str, str]) -> WebhookParseResult:
        """
        Parse OptimaPayBridge Global API v2.0 signed callback (X-OPB-Signature).
        """
        creds = self._get_credentials()
        shared_secret = creds.get("callback_secret", "")
        if shared_secret:
            sig = str(
                headers.get("X-OPB-Signature")
                or headers.get("x-opb-signature")
                or headers.get("HTTP_X_OPB_SIGNATURE")
                or ""
            ).strip().lower()
            expected = hmac.new(
                shared_secret.encode("utf-8"),
                request_body,
                hashlib.sha256,
            ).hexdigest().lower()
            if not sig or not hmac.compare_digest(expected, sig):
                raise PaymentProviderError("Invalid X-OPB-Signature on webhook.")

        try:
            payload = json.loads(request_body.decode("utf-8"))
        except Exception as exc:
            raise PaymentProviderError("Invalid webhook JSON payload") from exc

        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        raw_status = str(data.get("status") or payload.get("status") or "").strip().upper()
        event_name = str(payload.get("event") or "").strip().lower()

        reference = str(
            data.get("idempotency_key")
            or data.get("client_reference")
            or data.get("reference")
            or payload.get("reference")
            or ""
        ).strip()
        provider_ref = str(
            data.get("transaction_id")
            or data.get("reference")
            or payload.get("transaction_id")
            or ""
        ).strip()
        receipt = str(
            data.get("mpesa_receipt_number")
            or data.get("receipt_number")
            or data.get("receipt")
            or provider_ref
        ).strip()

        if raw_status in self.PAID_STATUSES or event_name in ("payment.successful", "payment.success"):
            norm_status = "paid"
        elif raw_status in self.FAILED_STATUSES or event_name in ("payment.failed", "payment.cancelled"):
            norm_status = "rejected"
        else:
            norm_status = "pending"

        return WebhookParseResult(
            status=norm_status,
            reference=reference,
            provider_reference=provider_ref,
            receipt_number=receipt,
            reason=str(data.get("message") or payload.get("message") or ""),
            raw_response=payload,
        )
