from __future__ import annotations

import base64
import logging
import os
import threading
import time
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN
from typing import Any

import requests
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from eth_account import Account
from eth_utils import is_address, to_checksum_address

from payment.models import PaymentLedger, Wallet

from .models import (
    AdminCryptoWallet,
    CryptoDeposit,
    CryptoDepositRequest,
    HouseBalance,
    UserCryptoWallet,
)

logger = logging.getLogger(__name__)

DEFAULT_BSC_RPC_URL = "https://bsc-dataseed.binance.org/"
DEFAULT_BSC_FALLBACK_RPCS = [
    "https://bsc-dataseed1.defibit.io/",
    "https://bsc-dataseed1.ninicoin.io/",
    "https://bsc-rpc.publicnode.com",
]
DEFAULT_MAINNET_USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
DEFAULT_TESTNET_USDT_CONTRACT = "0x337610d27c682E347C9cD60BD4b3b107C9d34dDd"
TRANSFER_TOPIC_HEX = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

AMOUNT_SCALE = Decimal("0.000001")
USD_SCALE = Decimal("0.01")
KES_SCALE = Decimal("0.01")
OPS_MIN_USDT_BALANCE = Decimal("1")

_admin_tx_lock = threading.Lock()


class CryptoConfigError(RuntimeError):
    """Raised for missing or invalid BSC runtime configuration."""


@dataclass
class DepositCheckResult:
    scanned: int
    credited_this_check: list[CryptoDeposit]
    pending: list[CryptoDeposit]
    request: CryptoDepositRequest | None
    reconciled_txids: list[str]
    wallet_balance_kes: Decimal


@dataclass
class SweepResult:
    attempted_wallets: int
    swept_wallets: int
    failed_wallets: int
    swept_amount_token: Decimal
    errors: list[str]
    admin_address: str
    admin_usdt_balance: Decimal


def _get_crypto_setting(name: str, default: Any, *aliases: str) -> Any:
    for key in (name, *aliases):
        val = os.getenv(key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    for key in (name, *aliases):
        val = getattr(settings, key, None)
        if val is not None and str(val).strip() != "":
            return val
    return default


def get_crypto_kes_per_usd() -> Decimal:
    raw = _get_crypto_setting("CRYPTO_KES_PER_USD", "129.00", "USDT_KES_RATE")
    try:
        rate = Decimal(str(raw))
        return rate if rate > 0 else Decimal("129.00")
    except Exception:
        return Decimal("129.00")


def get_signal_price_kes() -> Decimal:
    raw = _get_crypto_setting("SIGNAL_ACCESS_FEE_KES", "1500", "SIGNAL_PRICE_KES")
    try:
        val = Decimal(str(raw))
        return val.quantize(KES_SCALE) if val > 0 else Decimal("1500.00")
    except Exception:
        return Decimal("1500.00")


def get_signal_price_usdt() -> tuple[Decimal, Decimal, Decimal]:
    price_kes = get_signal_price_kes()
    kes_per_usd = get_crypto_kes_per_usd()
    required_usdt = (price_kes / kes_per_usd).quantize(Decimal("0.01"), rounding=ROUND_CEILING)
    return price_kes, kes_per_usd, required_usdt


def _wallet_encryption_key() -> str:
    key = str(
        _get_crypto_setting(
            "CRYPTO_WALLET_ENCRYPTION_KEY",
            "",
            "BSC_WALLET_ENCRYPTION_KEY",
        )
    ).strip()
    if not key:
        secret = getattr(settings, "SECRET_KEY", "default-key-32-chars-minimum---")[:32].encode("utf-8")
        return base64.urlsafe_b64encode(secret.ljust(32, b"0")[:32]).decode("utf-8")
    return key


def _fernet() -> Fernet:
    try:
        return Fernet(_wallet_encryption_key().encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise CryptoConfigError("Invalid CRYPTO_WALLET_ENCRYPTION_KEY for Fernet") from exc


def encrypt_private_key(private_key_hex: str) -> str:
    return _fernet().encrypt(private_key_hex.encode("utf-8")).decode("utf-8")


def decrypt_private_key(encrypted_value: str) -> str:
    try:
        return _fernet().decrypt(encrypted_value.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise CryptoConfigError("Stored encrypted private key cannot be decrypted") from exc


def normalize_address(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        return to_checksum_address(raw)
    except Exception:
        return raw


def _rpc_url() -> str:
    return str(_get_crypto_setting("BSC_RPC_URL", DEFAULT_BSC_RPC_URL))


def _usdt_contract_address() -> str:
    network = str(_get_crypto_setting("BSC_NETWORK", "mainnet")).lower()
    default_contract = (
        DEFAULT_TESTNET_USDT_CONTRACT
        if network in ("testnet", "chapel")
        else DEFAULT_MAINNET_USDT_CONTRACT
    )
    return normalize_address(
        str(_get_crypto_setting("BSC_USDT_CONTRACT", default_contract))
    )


def _usdt_decimals() -> int:
    try:
        return int(_get_crypto_setting("BSC_USDT_DECIMALS", 18))
    except (TypeError, ValueError):
        return 18


def _min_confirmations() -> int:
    try:
        return max(1, int(_get_crypto_setting("BSC_MIN_CONFIRMATIONS", 3)))
    except (TypeError, ValueError):
        return 3


def _chain_id() -> int:
    try:
        return int(_get_crypto_setting("BSC_CHAIN_ID", 56))
    except (TypeError, ValueError):
        return 56


def _scan_blocks() -> int:
    try:
        return max(200, int(_get_crypto_setting("BSC_SCAN_BLOCKS", 1000)))
    except (TypeError, ValueError):
        return 1000


def _sweep_gas_bnb() -> Decimal:
    raw = _get_crypto_setting("SWEEP_GAS_BNB_AMOUNT", "0.0004")
    try:
        return Decimal(str(raw))
    except Exception:
        return Decimal("0.0004")


def _sweep_destination_address(admin_wallet: AdminCryptoWallet | None = None) -> str:
    configured = str(
        _get_crypto_setting(
            "BSC_SWEEP_DESTINATION_ADDRESS",
            "",
            "CRYPTO_SWEEP_DESTINATION_ADDRESS",
        )
    ).strip()
    if configured:
        norm = normalize_address(configured)
        if not is_address(norm):
            raise CryptoConfigError(f"Invalid sweep destination address: {configured}")
        return norm
    if admin_wallet is not None:
        return normalize_address(admin_wallet.address)
    admin, _ = ensure_admin_crypto_wallet()
    return normalize_address(admin.address)


def _rpc_call(method: str, params: list, timeout: int = 15) -> Any:
    primary = _rpc_url()
    urls = [primary] + [u for u in DEFAULT_BSC_FALLBACK_RPCS if u != primary]
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    last_err: Exception | None = None

    for url in urls:
        try:
            resp = requests.post(url, json=payload, timeout=timeout)
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict) and data.get("error"):
                err = data["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise RuntimeError(f"BSC RPC error ({method}): {msg}")
            return data.get("result") if isinstance(data, dict) else None
        except Exception as exc:
            last_err = exc
            logger.warning("BSC RPC %s failed on %s: %s", method, url, exc)
            continue

    raise last_err or RuntimeError(f"BSC RPC error ({method}): all endpoints failed")


def get_latest_block_number() -> int:
    res = _rpc_call("eth_blockNumber", [])
    if isinstance(res, str):
        return int(res, 16)
    return int(res or 0)


def get_bnb_balance(address: str) -> Decimal:
    addr = normalize_address(address)
    if not is_address(addr):
        return Decimal("0")
    res = _rpc_call("eth_getBalance", [addr, "latest"])
    wei = int(res, 16) if isinstance(res, str) else int(res or 0)
    return (Decimal(wei) / Decimal(10 ** 18)).quantize(AMOUNT_SCALE, rounding=ROUND_DOWN)


def get_token_balance(
    address: str,
    contract_address: str | None = None,
    decimals: int | None = None,
) -> Decimal:
    addr = normalize_address(address)
    if not is_address(addr):
        return Decimal("0")
    contract = normalize_address(contract_address or _usdt_contract_address())
    dec = _usdt_decimals() if decimals is None else decimals
    padded_addr = addr[2:].lower().rjust(64, "0")
    call_data = f"0x70a08231{padded_addr}"
    res = _rpc_call("eth_call", [{"to": contract, "data": call_data}, "latest"])
    if not res or res == "0x":
        return Decimal("0")
    raw_val = int(res, 16) if isinstance(res, str) else int(res)
    return (Decimal(raw_val) / Decimal(10 ** dec)).quantize(AMOUNT_SCALE, rounding=ROUND_DOWN)


def generate_bep20_wallet() -> tuple[str, str]:
    acct = Account.create()
    priv_hex = acct.key.hex()
    if not priv_hex.startswith("0x"):
        priv_hex = "0x" + priv_hex
    return to_checksum_address(acct.address), priv_hex


@transaction.atomic
def ensure_user_crypto_wallet(user) -> tuple[UserCryptoWallet, bool]:
    existing = UserCryptoWallet.objects.select_for_update().filter(user=user).first()
    if existing and is_address(existing.address):
        return existing, False

    address, private_key_hex = generate_bep20_wallet()
    encrypted_pk = encrypt_private_key(private_key_hex)
    try:
        wallet = UserCryptoWallet.objects.create(
            user=user,
            address=address,
            encrypted_private_key=encrypted_pk,
            network=UserCryptoWallet.NETWORK_BSC,
            coin=UserCryptoWallet.COIN_USDT,
        )
        return wallet, True
    except IntegrityError:
        wallet = UserCryptoWallet.objects.select_for_update().get(user=user)
        return wallet, False


@transaction.atomic
def ensure_pending_crypto_request(user, *, note: str = "") -> tuple[CryptoDepositRequest, bool]:
    wallet, _ = ensure_user_crypto_wallet(user)
    existing = (
        CryptoDepositRequest.objects.select_for_update()
        .filter(
            user=user,
            wallet=wallet,
            status=CryptoDepositRequest.STATUS_PENDING,
        )
        .order_by("-id")
        .first()
    )
    if existing:
        return existing, False

    req = CryptoDepositRequest.objects.create(
        user=user,
        wallet=wallet,
        network=wallet.network,
        coin=wallet.coin,
        status=CryptoDepositRequest.STATUS_PENDING,
        note=(note or "")[:255],
    )
    return req, True


@transaction.atomic
def get_or_create_house_balance() -> HouseBalance:
    obj, _ = HouseBalance.objects.select_for_update().get_or_create(name="default")
    return obj


@transaction.atomic
def ensure_admin_crypto_wallet(created_by=None) -> tuple[AdminCryptoWallet, bool]:
    existing = AdminCryptoWallet.objects.select_for_update().order_by("id").first()
    if existing and is_address(existing.address):
        return existing, False

    address, private_key_hex = generate_bep20_wallet()
    encrypted_pk = encrypt_private_key(private_key_hex)
    wallet = AdminCryptoWallet.objects.create(
        address=address,
        encrypted_private_key=encrypted_pk,
        network=UserCryptoWallet.NETWORK_BSC,
        coin=UserCryptoWallet.COIN_USDT,
        created_by=created_by,
    )
    return wallet, True


def _optional_admin_wallet() -> AdminCryptoWallet | None:
    wallet = AdminCryptoWallet.objects.order_by("id").first()
    if wallet and is_address(wallet.address):
        return wallet
    return None


def refresh_admin_wallet_balances(admin_wallet: AdminCryptoWallet | None = None) -> AdminCryptoWallet:
    if admin_wallet is None:
        admin_wallet = _optional_admin_wallet()
    if admin_wallet is None:
        raise CryptoConfigError("Admin BSC Crypto Wallet does not exist. Generate it first.")

    usdt = get_token_balance(admin_wallet.address)
    bnb = get_bnb_balance(admin_wallet.address)
    admin_wallet.usdt_balance = usdt
    admin_wallet.bnb_balance = bnb
    admin_wallet.save(update_fields=["usdt_balance", "bnb_balance", "updated_at"])
    return admin_wallet


def get_user_wallet_onchain_balances(wallet: UserCryptoWallet) -> tuple[Decimal, Decimal]:
    if not is_address(wallet.address):
        return Decimal("0"), Decimal("0")
    return get_token_balance(wallet.address), get_bnb_balance(wallet.address)


def _persist_user_wallet_balances(wallet: UserCryptoWallet, usdt: Decimal, bnb: Decimal) -> None:
    wallet.usdt_balance = usdt
    wallet.bnb_balance = bnb
    wallet.save(update_fields=["usdt_balance", "bnb_balance", "updated_at"])


def refresh_user_wallet_balances_from_chain(wallet: UserCryptoWallet) -> UserCryptoWallet:
    usdt, bnb = get_user_wallet_onchain_balances(wallet)
    _persist_user_wallet_balances(wallet, usdt, bnb)
    return wallet


def _fetch_inbound_token_transfers(to_address: str, from_block: int, to_block: int) -> list[dict]:
    addr = normalize_address(to_address)
    if not is_address(addr):
        return []
    contract = _usdt_contract_address()
    topic_to = "0x" + addr[2:].lower().rjust(64, "0")

    chunk_size = int(_get_crypto_setting("BSC_LOGS_CHUNK_SIZE", 500))
    logs: list[dict] = []
    cursor = max(0, from_block)
    while cursor <= to_block:
        chunk_end = min(to_block, cursor + chunk_size - 1)
        res = _rpc_call(
            "eth_getLogs",
            [
                {
                    "fromBlock": hex(cursor),
                    "toBlock": hex(chunk_end),
                    "address": contract,
                    "topics": [TRANSFER_TOPIC_HEX, None, topic_to],
                }
            ],
            timeout=20,
        )
        if isinstance(res, list):
            logs.extend(res)
        cursor = chunk_end + 1
    return logs


def _get_or_create_locked_deposit(
    *,
    user,
    wallet: UserCryptoWallet,
    log: dict,
    confirmations: int,
) -> tuple[CryptoDeposit, bool]:
    txid = str(log.get("transactionHash") or "").strip()
    topics = log.get("topics") or []
    tx_from = (
        normalize_address("0x" + str(topics[1])[-40:])
        if len(topics) > 1 and len(str(topics[1])) >= 42
        else ""
    )
    tx_to = normalize_address(wallet.address)

    log_idx_raw = log.get("logIndex", "0x0")
    transfer_index = int(log_idx_raw, 16) if isinstance(log_idx_raw, str) else int(log_idx_raw or 0)

    data_hex = str(log.get("data") or "0x0")
    raw_amount = int(data_hex, 16) if data_hex and data_hex != "0x" else 0
    decimals = _usdt_decimals()
    amount_token = (Decimal(raw_amount) / Decimal(10 ** decimals)).quantize(
        AMOUNT_SCALE, rounding=ROUND_DOWN
    )

    dep = (
        CryptoDeposit.objects.select_for_update()
        .filter(
            txid=txid,
            to_address=tx_to,
            amount_token=amount_token,
            transfer_index=transfer_index,
        )
        .first()
    )
    created = False
    if dep is None:
        dep = CryptoDeposit.objects.create(
            user=user,
            wallet=wallet,
            network=wallet.network,
            coin=wallet.coin,
            contract_address=_usdt_contract_address(),
            txid=txid,
            transfer_index=transfer_index,
            from_address=tx_from,
            to_address=tx_to,
            amount_token=amount_token,
            confirmations=confirmations,
            status=CryptoDeposit.STATUS_PENDING,
            raw_payload=log,
        )
        created = True
    else:
        dep.confirmations = confirmations
        dep.raw_payload = log
        if dep.status != CryptoDeposit.STATUS_CREDITED:
            dep.status = CryptoDeposit.STATUS_PENDING
        dep.save(update_fields=["confirmations", "raw_payload", "status", "updated_at"])

    return dep, created


def _mark_request_credited(request_row: CryptoDepositRequest, deposit: CryptoDeposit) -> None:
    if request_row.status == CryptoDepositRequest.STATUS_CREDITED:
        return
    request_row.status = CryptoDepositRequest.STATUS_CREDITED
    request_row.linked_txid = deposit.txid
    request_row.amount_token = deposit.amount_token
    request_row.credited_amount_kes = deposit.credited_amount_kes
    request_row.credited_at = timezone.now()
    request_row.save(
        update_fields=[
            "status",
            "linked_txid",
            "amount_token",
            "credited_amount_kes",
            "credited_at",
            "updated_at",
        ]
    )


def _credit_user_kes_wallet(*, user, dep: CryptoDeposit, crypto_address: str) -> Decimal:
    gross_usd = dep.amount_token.quantize(USD_SCALE, rounding=ROUND_DOWN)
    kes_rate = get_crypto_kes_per_usd()
    amount_kes = (gross_usd * kes_rate).quantize(KES_SCALE, rounding=ROUND_DOWN)
    if amount_kes <= 0:
        raise ValueError("Deposit amount too small to credit in KES.")

    ref = dep.merchant_transaction_ref
    if PaymentLedger.objects.filter(reference=ref).exists():
        user_wallet, _ = Wallet.objects.get_or_create(user=user, defaults={"balance": Decimal("0.00")})
        return user_wallet.available_balance

    user_wallet, _ = Wallet.objects.select_for_update().get_or_create(
        user=user,
        defaults={"balance": Decimal("0.00")},
    )
    user_wallet.credit(amount_kes, description=f"USDT BEP20 deposit ({dep.amount_token} USDT)")

    PaymentLedger.objects.create(
        user=user,
        wallet=user_wallet,
        transaction_type=PaymentLedger.TransactionType.DEPOSIT,
        provider="bsc",
        reference=ref,
        provider_reference=dep.txid[:150],
        receipt_number=dep.txid[:100],
        phone=crypto_address[:25],
        amount=amount_kes,
        currency="KES",
        status=PaymentLedger.Status.COMPLETED,
        description=f"USDT BEP20 deposit ({dep.amount_token} USDT @ {kes_rate} KES/USD)"[:255],
        metadata={
            "network": "BSC",
            "coin": "USDT",
            "amount_usdt": str(dep.amount_token),
            "gross_usd": str(gross_usd),
            "kes_per_usd": str(kes_rate),
            "crypto_address": crypto_address,
            "txid": dep.txid,
        },
        completed_at=timezone.now(),
    )

    dep.credited_amount_usd = gross_usd
    dep.credited_amount_kes = amount_kes
    return user_wallet.available_balance


def check_user_usdt_deposits(user, *, request_id: int | None = None) -> DepositCheckResult:
    wallet, _ = ensure_user_crypto_wallet(user)
    latest_block = get_latest_block_number()
    from_block = max(0, latest_block - _scan_blocks())
    logs = _fetch_inbound_token_transfers(wallet.address, from_block, latest_block)
    min_conf = _min_confirmations()

    credited_this_check: list[CryptoDeposit] = []
    pending_list: list[CryptoDeposit] = []
    reconciled_txids: list[str] = []

    req_obj: CryptoDepositRequest | None = None
    if request_id:
        req_obj = CryptoDepositRequest.objects.filter(pk=request_id, user=user).first()
    if req_obj is None:
        req_obj = (
            CryptoDepositRequest.objects.filter(
                user=user,
                wallet=wallet,
                status=CryptoDepositRequest.STATUS_PENDING,
            )
            .order_by("-id")
            .first()
        )

    for log in logs:
        txid = str(log.get("transactionHash") or "").strip()
        if not txid:
            continue
        blk_hex = log.get("blockNumber")
        tx_block = int(blk_hex, 16) if isinstance(blk_hex, str) else int(blk_hex or 0)
        confirmations = max(0, latest_block - tx_block + 1) if tx_block > 0 else 0

        with transaction.atomic():
            dep, _ = _get_or_create_locked_deposit(
                user=user,
                wallet=wallet,
                log=log,
                confirmations=confirmations,
            )
            if dep.amount_token <= 0:
                continue

            if dep.status == CryptoDeposit.STATUS_CREDITED:
                reconciled_txids.append(dep.txid)
                if req_obj and req_obj.status == CryptoDepositRequest.STATUS_PENDING:
                    _mark_request_credited(req_obj, dep)
                continue

            if confirmations >= min_conf:
                _credit_user_kes_wallet(user=user, dep=dep, crypto_address=wallet.address)
                dep.status = CryptoDeposit.STATUS_CREDITED
                dep.credited_at = timezone.now()
                dep.save(
                    update_fields=[
                        "status",
                        "credited_amount_usd",
                        "credited_amount_kes",
                        "credited_at",
                        "updated_at",
                    ]
                )
                credited_this_check.append(dep)
                reconciled_txids.append(dep.txid)
                if req_obj and req_obj.status == CryptoDepositRequest.STATUS_PENDING:
                    _mark_request_credited(req_obj, dep)
            else:
                pending_list.append(dep)

    try:
        refresh_user_wallet_balances_from_chain(wallet)
    except Exception as exc:
        logger.warning("Balance refresh failed for wallet %s: %s", wallet.address, exc)

    if credited_this_check:
        try:
            sweep_user_wallet_onchain_usdt(wallet_id=wallet.pk)
        except Exception as exc:
            logger.warning("Auto-sweep skipped/failed for wallet %s: %s", wallet.address, exc)

    pay_wallet, _ = Wallet.objects.get_or_create(user=user, defaults={"balance": Decimal("0.00")})
    return DepositCheckResult(
        scanned=len(logs),
        credited_this_check=credited_this_check,
        pending=pending_list,
        request=req_obj,
        reconciled_txids=reconciled_txids,
        wallet_balance_kes=pay_wallet.available_balance,
    )


def _wait_for_tx_receipt(tx_hash: str, timeout_sec: int = 25, check_interval: float = 1.5) -> dict:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            receipt = _rpc_call("eth_getTransactionReceipt", [tx_hash])
            if isinstance(receipt, dict) and receipt.get("blockNumber"):
                status_hex = receipt.get("status", "0x1")
                if int(status_hex, 16) == 0:
                    raise RuntimeError(f"BSC transaction reverted on-chain: {tx_hash}")
                return receipt
        except RuntimeError:
            raise
        except Exception:
            pass
        time.sleep(check_interval)
    raise RuntimeError(f"Timed out waiting for BSC transaction confirmation: {tx_hash}")


def _send_bnb_from_admin(admin_wallet: AdminCryptoWallet, to_address: str, amount_bnb: Decimal) -> str:
    dest = normalize_address(to_address)
    if not is_address(dest):
        raise ValueError(f"Invalid destination BSC address: {to_address}")

    with _admin_tx_lock:
        bal = get_bnb_balance(admin_wallet.address)
        if bal < amount_bnb:
            raise ValueError(f"Admin wallet has insufficient BNB ({bal} BNB available)")

        priv_hex = decrypt_private_key(admin_wallet.encrypted_private_key)
        account = Account.from_key(priv_hex)
        raw_value = int((amount_bnb * Decimal(10 ** 18)).quantize(Decimal("1"), rounding=ROUND_DOWN))
        nonce_hex = _rpc_call("eth_getTransactionCount", [account.address, "latest"])
        nonce = int(nonce_hex, 16) if isinstance(nonce_hex, str) else int(nonce_hex or 0)
        gas_price_hex = _rpc_call("eth_gasPrice", [])
        gas_price = int(gas_price_hex, 16) if isinstance(gas_price_hex, str) else int(gas_price_hex or 0)

        tx_dict = {
            "nonce": nonce,
            "gasPrice": max(gas_price, 3000000000),
            "gas": 21000,
            "to": dest,
            "value": raw_value,
            "chainId": _chain_id(),
        }
        signed = Account.sign_transaction(tx_dict, priv_hex)
        raw_tx = signed.raw_transaction.hex() if hasattr(signed, "raw_transaction") else signed.rawTransaction.hex()
        tx_hash = str(_rpc_call("eth_sendRawTransaction", ["0x" + raw_tx]))
        _wait_for_tx_receipt(tx_hash, timeout_sec=20)
        return tx_hash


def _transfer_bep20_usdt(
    *,
    from_address: str,
    encrypted_private_key: str,
    to_address: str,
    amount_token: Decimal,
) -> str:
    dest = normalize_address(to_address)
    if not is_address(dest):
        raise ValueError(f"Invalid destination BEP-20 address: {to_address}")
    if amount_token <= 0:
        raise ValueError("Amount to transfer must be positive")

    contract_addr = _usdt_contract_address()
    decimals = _usdt_decimals()
    raw_amount = int((amount_token * Decimal(10 ** decimals)).quantize(Decimal("1"), rounding=ROUND_DOWN))
    if raw_amount <= 0:
        raise ValueError("Amount too small to transfer")

    priv_hex = decrypt_private_key(encrypted_private_key)
    account = Account.from_key(priv_hex)
    dest_padded = dest[2:].lower().rjust(64, "0")
    amount_padded = hex(raw_amount)[2:].rjust(64, "0")
    tx_data = f"0xa9059cbb{dest_padded}{amount_padded}"

    nonce_hex = _rpc_call("eth_getTransactionCount", [account.address, "latest"])
    nonce = int(nonce_hex, 16) if isinstance(nonce_hex, str) else int(nonce_hex or 0)
    gas_price_hex = _rpc_call("eth_gasPrice", [])
    gas_price = int(gas_price_hex, 16) if isinstance(gas_price_hex, str) else int(gas_price_hex or 0)

    tx_dict = {
        "nonce": nonce,
        "gasPrice": max(gas_price, 3000000000),
        "gas": 65000,
        "to": contract_addr,
        "value": 0,
        "data": tx_data,
        "chainId": _chain_id(),
    }
    signed = Account.sign_transaction(tx_dict, priv_hex)
    raw_tx = signed.raw_transaction.hex() if hasattr(signed, "raw_transaction") else signed.rawTransaction.hex()
    tx_hash = str(_rpc_call("eth_sendRawTransaction", ["0x" + raw_tx]))
    _wait_for_tx_receipt(tx_hash, timeout_sec=25)
    return tx_hash


def _ops_crypto_wallet_queryset():
    unswept_wallet_ids = (
        CryptoDeposit.objects.filter(
            status=CryptoDeposit.STATUS_CREDITED,
            swept_to_admin=False,
        )
        .values_list("wallet_id", flat=True)
        .distinct()
    )
    return (
        UserCryptoWallet.objects.select_related("user")
        .filter(Q(usdt_balance__gt=OPS_MIN_USDT_BALANCE) | Q(pk__in=unswept_wallet_ids))
        .order_by("user__username", "id")
    )


def _ops_wallet_row(wallet: UserCryptoWallet) -> dict:
    has_unswept = CryptoDeposit.objects.filter(
        wallet_id=wallet.pk,
        status=CryptoDeposit.STATUS_CREDITED,
        swept_to_admin=False,
    ).exists()
    return {
        "wallet_id": wallet.pk,
        "user_id": wallet.user_id,
        "username": wallet.user.username,
        "address": wallet.address,
        "network": wallet.network,
        "coin": wallet.coin,
        "usdt_balance": str(wallet.usdt_balance),
        "bnb_balance": str(wallet.bnb_balance),
        "has_unswept_deposits": has_unswept,
    }


def list_ops_crypto_wallets() -> list[dict]:
    return [_ops_wallet_row(wallet) for wallet in _ops_crypto_wallet_queryset()]


def refresh_ops_crypto_wallet_balances() -> tuple[list[dict], list[str]]:
    errors: list[str] = []
    refreshed: list[dict] = []
    for wallet in _ops_crypto_wallet_queryset():
        try:
            refresh_user_wallet_balances_from_chain(wallet)
            refreshed.append(_ops_wallet_row(wallet))
        except Exception as exc:
            logger.warning("refresh wallet balances failed wallet_id=%s: %s", wallet.pk, exc)
            errors.append(f"wallet_id={wallet.pk}: {exc}")
            refreshed.append(_ops_wallet_row(wallet))
    return refreshed, errors


@transaction.atomic
def sweep_user_wallet_onchain_usdt(*, wallet_id: int) -> dict:
    user_wallet = UserCryptoWallet.objects.select_for_update().get(pk=wallet_id)
    admin_wallet = _optional_admin_wallet()
    dest = _sweep_destination_address(admin_wallet)

    usdt, live_bnb = get_user_wallet_onchain_balances(user_wallet)
    if usdt <= 0:
        raise ValueError("No USDT balance to sweep on this wallet")

    if live_bnb < Decimal("0.0002"):
        if admin_wallet is None:
            raise CryptoConfigError("Admin BSC Crypto Wallet does not exist to fund BNB gas.")
        _send_bnb_from_admin(admin_wallet, user_wallet.address, _sweep_gas_bnb())

    txid = _transfer_bep20_usdt(
        from_address=user_wallet.address,
        encrypted_private_key=user_wallet.encrypted_private_key,
        to_address=dest,
        amount_token=usdt,
    )

    CryptoDeposit.objects.filter(
        wallet=user_wallet,
        status=CryptoDeposit.STATUS_CREDITED,
        swept_to_admin=False,
    ).update(
        swept_to_admin=True,
        sweep_txid=txid,
        swept_at=timezone.now(),
    )

    usdt_after, bnb_after = get_user_wallet_onchain_balances(user_wallet)
    _persist_user_wallet_balances(user_wallet, usdt_after, bnb_after)

    if admin_wallet is not None:
        try:
            refresh_admin_wallet_balances(admin_wallet)
        except Exception:
            pass

    house = get_or_create_house_balance()
    house.crypto_balance += usdt
    house.save(update_fields=["crypto_balance", "updated_at"])

    return {
        "wallet_id": user_wallet.pk,
        "from_address": user_wallet.address,
        "destination": dest,
        "amount_token": str(usdt),
        "txid": txid,
        "usdt_balance_after": str(usdt_after),
        "bnb_balance_after": str(bnb_after),
    }


def sweep_credited_deposits_to_admin(*, requested_by=None) -> SweepResult:
    admin_wallet, _ = ensure_admin_crypto_wallet(created_by=requested_by)
    dest = _sweep_destination_address(admin_wallet)
    wallets = list(_ops_crypto_wallet_queryset())

    attempted = len(wallets)
    swept = 0
    failed = 0
    swept_total = Decimal("0")
    errors: list[str] = []

    for wallet in wallets:
        try:
            res = sweep_user_wallet_onchain_usdt(wallet_id=wallet.pk)
            swept += 1
            swept_total += Decimal(str(res.get("amount_token") or "0"))
        except Exception as exc:
            failed += 1
            errors.append(f"{wallet.address[:10]}...: {exc}")

    try:
        admin_wallet = refresh_admin_wallet_balances(admin_wallet)
    except Exception:
        pass

    return SweepResult(
        attempted_wallets=attempted,
        swept_wallets=swept,
        failed_wallets=failed,
        swept_amount_token=swept_total,
        errors=errors,
        admin_address=dest,
        admin_usdt_balance=admin_wallet.usdt_balance,
    )


def send_usdt_from_admin(*, to_address: str, amount_token: Decimal) -> str:
    admin_wallet = _optional_admin_wallet()
    if admin_wallet is None:
        raise CryptoConfigError("Admin BSC Crypto Wallet does not exist. Generate it first.")

    dest = normalize_address(to_address)
    if not is_address(dest):
        raise ValueError(f"Invalid recipient BEP-20 address: {to_address}")

    amount_usdt = Decimal(amount_token).quantize(AMOUNT_SCALE, rounding=ROUND_DOWN)
    if amount_usdt <= 0:
        raise ValueError("Amount to send must be positive")

    with _admin_tx_lock:
        live_usdt = get_token_balance(admin_wallet.address)
        if live_usdt < amount_usdt:
            raise ValueError(
                f"Treasury wallet has insufficient USDT ({live_usdt} USDT available, requested {amount_usdt} USDT)."
            )
        live_bnb = get_bnb_balance(admin_wallet.address)
        if live_bnb < Decimal("0.0003"):
            raise ValueError(
                f"Treasury wallet has insufficient BNB for gas ({live_bnb} BNB available)."
            )
        tx_hash = _transfer_bep20_usdt(
            from_address=admin_wallet.address,
            encrypted_private_key=admin_wallet.encrypted_private_key,
            to_address=dest,
            amount_token=amount_usdt,
        )
        refresh_admin_wallet_balances(admin_wallet)
        return tx_hash


def check_signal_crypto_payment(user) -> dict:
    """
    Verify on-chain BSC (BEP-20) USDT payment to unlock User.signal access.
    Requires at least SIGNAL_ACCESS_FEE_KES (converted to USDT via CRYPTO_KES_PER_USD).
    """
    price_kes, kes_per_usd, required_usdt = get_signal_price_usdt()
    if getattr(user, "signal", False):
        return {
            "unlocked": True,
            "already_unlocked": True,
            "signal_price_kes": float(price_kes),
            "required_usdt": str(required_usdt),
            "pending_count": 0,
            "pending": [],
            "min_confirmations": _min_confirmations(),
        }

    wallet, _ = ensure_user_crypto_wallet(user)
    latest_block = get_latest_block_number()
    from_block = max(0, latest_block - _scan_blocks())
    logs = _fetch_inbound_token_transfers(wallet.address, from_block, latest_block)
    min_conf = _min_confirmations()

    unlocked = False
    pending_rows: list[dict] = []
    underpaid_amount: Decimal | None = None
    unlocked_txid = ""

    for log in logs:
        txid = str(log.get("transactionHash") or "").strip()
        if not txid:
            continue
        blk_hex = log.get("blockNumber")
        tx_block = int(blk_hex, 16) if isinstance(blk_hex, str) else int(blk_hex or 0)
        confirmations = max(0, latest_block - tx_block + 1) if tx_block > 0 else 0

        with transaction.atomic():
            dep, _ = _get_or_create_locked_deposit(
                user=user,
                wallet=wallet,
                log=log,
                confirmations=confirmations,
            )
            if dep.amount_token <= 0 or dep.status == CryptoDeposit.STATUS_CREDITED:
                continue

            if confirmations < min_conf:
                pending_rows.append(
                    {
                        "txid": dep.txid,
                        "amount_token": str(dep.amount_token),
                        "confirmations": confirmations,
                    }
                )
                continue

            if dep.amount_token < required_usdt:
                underpaid_amount = dep.amount_token
                continue

            gross_usd = dep.amount_token.quantize(USD_SCALE, rounding=ROUND_DOWN)
            amount_kes = (gross_usd * kes_per_usd).quantize(KES_SCALE, rounding=ROUND_DOWN)
            sig_ref = f"SIG-{dep.txid[:36]}-{dep.transfer_index}"[:100]

            pay_wallet, _ = Wallet.objects.select_for_update().get_or_create(
                user=user,
                defaults={"balance": Decimal("0.00")},
            )
            if not PaymentLedger.objects.filter(reference=sig_ref).exists():
                PaymentLedger.objects.create(
                    user=user,
                    wallet=pay_wallet,
                    transaction_type=PaymentLedger.TransactionType.DEPOSIT,
                    provider="bsc",
                    reference=sig_ref,
                    provider_reference=dep.txid[:150],
                    receipt_number=dep.txid[:100],
                    phone=wallet.address[:25],
                    amount=amount_kes,
                    currency="KES",
                    status=PaymentLedger.Status.COMPLETED,
                    description=f"Signal Access Unlock ({dep.amount_token} USDT BEP20)"[:255],
                    metadata={
                        "purpose": "SIGNAL_ACCESS",
                        "network": "BSC",
                        "coin": "USDT",
                        "amount_usdt": str(dep.amount_token),
                        "signal_price_kes": str(price_kes),
                        "kes_per_usd": str(kes_per_usd),
                        "txid": dep.txid,
                    },
                    completed_at=timezone.now(),
                )

            dep.status = CryptoDeposit.STATUS_CREDITED
            dep.credited_amount_usd = gross_usd
            dep.credited_amount_kes = amount_kes
            dep.credited_at = timezone.now()
            dep.save(
                update_fields=[
                    "status",
                    "credited_amount_usd",
                    "credited_amount_kes",
                    "credited_at",
                    "updated_at",
                ]
            )

            user.signal = True
            user.save(update_fields=["signal"])
            unlocked = True
            unlocked_txid = dep.txid
            break

    try:
        refresh_user_wallet_balances_from_chain(wallet)
    except Exception as exc:
        logger.warning("Balance refresh failed for wallet %s: %s", wallet.address, exc)

    if unlocked:
        try:
            sweep_user_wallet_onchain_usdt(wallet_id=wallet.pk)
        except Exception as exc:
            logger.warning("Auto-sweep skipped/failed after signal unlock %s: %s", wallet.address, exc)

    return {
        "unlocked": unlocked,
        "already_unlocked": False,
        "txid": unlocked_txid,
        "signal_price_kes": float(price_kes),
        "required_usdt": str(required_usdt),
        "underpaid_amount": str(underpaid_amount) if underpaid_amount is not None else None,
        "pending_count": len(pending_rows),
        "pending": pending_rows,
        "min_confirmations": min_conf,
    }
