from __future__ import annotations

import json
import logging
from functools import wraps

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods

from .models import CryptoDeposit
from .services import (
    CryptoConfigError,
    check_signal_crypto_payment,
    check_user_usdt_deposits,
    ensure_pending_crypto_request,
    get_crypto_kes_per_usd,
)

logger = logging.getLogger(__name__)


def _usdt_contract() -> str:
    return getattr(settings, "BSC_USDT_CONTRACT", "0x55d398326f99059fF775485246999027B3197955")


def _login_required_json(view):
    @wraps(view)
    def inner(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Authentication required"}, status=401)
        return view(request, *args, **kwargs)

    return inner


@_login_required_json
@require_http_methods(["GET"])
def crypto_deposit_info(request):
    try:
        deposit_req, created = ensure_pending_crypto_request(
            request.user,
            note="Auto-created when user opened crypto deposit modal.",
        )
    except CryptoConfigError as exc:
        return JsonResponse({"detail": str(exc)}, status=500)

    wallet = deposit_req.wallet
    return JsonResponse(
        {
            "ok": True,
            "created_pending_request": created,
            "request_id": deposit_req.pk,
            "request_status": deposit_req.status,
            "network": wallet.network,
            "coin": wallet.coin,
            "address": wallet.address,
            "contract_address": _usdt_contract(),
            "min_confirmations": int(getattr(settings, "BSC_MIN_CONFIRMATIONS", 3) or 3),
            "kes_per_usd": float(get_crypto_kes_per_usd()),
        }
    )


@_login_required_json
@require_http_methods(["POST"])
def crypto_check_deposit(request):
    try:
        body = json.loads(request.body.decode("utf-8")) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"detail": "Invalid JSON"}, status=400)

    expected_network = str(body.get("network") or "BSC").upper()
    expected_coin = str(body.get("coin") or "USDT").upper()
    if expected_network != "BSC" or expected_coin != "USDT":
        return JsonResponse({"detail": "Only USDT on BSC (BEP20) is supported."}, status=400)

    request_id = body.get("request_id")
    try:
        request_id = int(request_id) if request_id not in (None, "") else None
    except (TypeError, ValueError):
        return JsonResponse({"detail": "request_id must be an integer"}, status=400)

    try:
        result = check_user_usdt_deposits(request.user, request_id=request_id)
    except CryptoConfigError as exc:
        return JsonResponse({"detail": str(exc)}, status=500)
    except Exception as exc:
        logger.exception("Crypto deposit check failed for user=%s", request.user.pk)
        return JsonResponse({"detail": str(exc)}, status=502)

    credited_rows = [
        {
            "txid": d.txid,
            "transfer_index": d.transfer_index,
            "amount_token": str(d.amount_token),
            "credited_amount_kes": str(d.credited_amount_kes),
            "confirmations": d.confirmations,
            "status": d.status,
            "credited_at": d.credited_at.isoformat() if d.credited_at else None,
        }
        for d in result.credited_this_check
    ]
    pending_rows = [
        {
            "txid": d.txid,
            "transfer_index": d.transfer_index,
            "amount_token": str(d.amount_token),
            "confirmations": d.confirmations,
            "status": d.status,
        }
        for d in result.pending
    ]
    return JsonResponse(
        {
            "ok": True,
            "scanned": result.scanned,
            "credited_count": len(credited_rows),
            "credited": credited_rows,
            "pending_count": len(pending_rows),
            "pending": pending_rows,
            "min_confirmations": int(getattr(settings, "BSC_MIN_CONFIRMATIONS", 3) or 3),
            "balance": float(result.wallet_balance_kes),
        }
    )


@_login_required_json
@require_http_methods(["GET"])
def crypto_history(request):
    deposits = CryptoDeposit.objects.filter(user=request.user).order_by("-detected_at")[:25]
    return JsonResponse(
        {
            "ok": True,
            "deposits": [
                {
                    "txid": d.txid,
                    "network": d.network,
                    "coin": d.coin,
                    "amount_token": str(d.amount_token),
                    "credited_amount_kes": str(d.credited_amount_kes),
                    "confirmations": d.confirmations,
                    "status": d.status,
                    "detected_at": d.detected_at.isoformat(),
                }
                for d in deposits
            ],
        }
    )


@_login_required_json
@require_http_methods(["POST"])
def crypto_signal_check(request):
    try:
        res = check_signal_crypto_payment(request.user)
    except CryptoConfigError as exc:
        return JsonResponse({"detail": str(exc)}, status=500)
    except Exception as exc:
        logger.exception("Signal crypto payment check failed for user=%s", request.user.pk)
        return JsonResponse({"detail": str(exc)}, status=502)

    return JsonResponse({"ok": True, **res})
