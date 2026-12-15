import hashlib
import hmac
import json
import os
from decimal import Decimal
from unittest.mock import patch, MagicMock

from django.test import TestCase, override_settings

from payment.models import PaymentLedger, Wallet
from payment.providers import get_payment_provider, get_tz_payment_provider, PaymentProviderError
from payment.providers.base import TransactionStatusResult
from payment.providers.infinexpay import InfinexPayProvider
from payment.providers.lipalink import LipaLinkProvider
from payment.providers.mobiletz import MobileTzProvider


class LipaLinkProviderTests(TestCase):
    def setUp(self):
        self.api_key = "test_lipalink_api_key_123"
        self.business_id = 12

    @override_settings(LIPALINK_API_KEY="test_lipalink_api_key_123", LIPALINK_BUSINESS_ID="12")
    def test_factory_resolves_lipalink(self):
        provider = get_payment_provider("lipalink")
        self.assertIsInstance(provider, LipaLinkProvider)
        self.assertEqual(provider.name, "lipalink")

    @override_settings(LIPALINK_API_KEY="test_lipalink_api_key_123", LIPALINK_BUSINESS_ID="12")
    @patch("payment.providers.lipalink.requests.post")
    def test_initiate_deposit_success(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "transaction_id": "PFX20260101ABCDEF",
            "status": "Pending",
            "message": "STK push sent. Ask the customer to enter their M-Pesa PIN."
        }
        mock_post.return_value = mock_resp

        provider = LipaLinkProvider()
        result = provider.initiate_deposit(
            reference="DEP-20261029125500-1",
            phone="0712345678",
            amount_kes=100,
            amount_usd=Decimal("0.00"),
        )

        self.assertTrue(result.success)
        self.assertEqual(result.provider_reference, "PFX20260101ABCDEF")
        self.assertEqual(result.resource_location, "PFX20260101ABCDEF")
        self.assertIn("STK push sent", result.message)

        # Verify call arguments
        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "https://lipalink.co.ke/api/stk_push.php")
        self.assertEqual(kwargs["headers"]["X-Api-Key"], self.api_key)
        self.assertEqual(kwargs["json"]["msisdn"], "254712345678")
        self.assertEqual(kwargs["json"]["amount"], 100)
        self.assertEqual(kwargs["json"]["business_id"], 12)
        self.assertEqual(kwargs["json"]["reference"], "DEP-20261029125500-1")

    @override_settings(LIPALINK_API_KEY="test_lipalink_api_key_123", LIPALINK_BUSINESS_ID="12")
    @patch("payment.providers.lipalink.requests.get")
    def test_query_deposit_success(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "transaction_id": "PFX20260101ABCDEF",
            "status": "Success",
            "amount": 100,
            "msisdn": "254712345678",
            "mpesa_receipt": "TJ7ABC12XY",
            "reference": "ORDER-001",
            "result_desc": "The service request is processed successfully.",
            "transaction_date": "2026-10-07 10:14:00",
            "currency": "KES",
            "country": "KEN"
        }
        mock_get.return_value = mock_resp

        provider = LipaLinkProvider()
        result = provider.query_deposit(provider_reference="PFX20260101ABCDEF")

        self.assertEqual(result.status, "paid")
        self.assertEqual(result.provider_reference, "PFX20260101ABCDEF")
        self.assertEqual(result.receipt_number, "TJ7ABC12XY")

    @override_settings(LIPALINK_API_KEY="test_lipalink_api_key_123", LIPALINK_BUSINESS_ID="12")
    @patch("payment.providers.lipalink.requests.get")
    def test_query_deposit_failed(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "transaction_id": "PFX20260101ABCDEF",
            "status": "Failed",
            "result_desc": "Request Cancelled by user."
        }
        mock_get.return_value = mock_resp

        provider = LipaLinkProvider()
        result = provider.query_deposit(provider_reference="PFX20260101ABCDEF")

        self.assertEqual(result.status, "rejected")
        self.assertEqual(result.reason, "Request Cancelled by user.")

    @override_settings(LIPALINK_API_KEY="test_lipalink_api_key_123", LIPALINK_BUSINESS_ID="12")
    def test_parse_webhook_with_valid_hmac(self):
        payload = {
            "event": "payment.success",
            "transaction_id": "PFX20260101ABCDEF",
            "status": "Success",
            "amount": 1500,
            "currency": "KES",
            "amount_kes": 1500,
            "fx_rate": 1,
            "msisdn": "256771234567",
            "mpesa_receipt": "TJ7ABC12XY",
            "reference": "ORDER-001",
            "business_id": 12,
            "country": "UGA",
            "provider": "MPESA_XB",
            "redirected": False,
            "transaction_date": "2026-10-07 10:14:00",
            "test": False
        }
        raw_body = json.dumps(payload).encode("utf-8")
        timestamp = "1760000000"
        signature_mac = hmac.new(
            self.api_key.encode("utf-8"),
            f"{timestamp}.{raw_body.decode('utf-8')}".encode("utf-8"),
            hashlib.sha256
        ).hexdigest()

        headers = {
            "X-Pesaflux-Event": "payment.success",
            "X-Pesaflux-Signature": f"t={timestamp},v1={signature_mac}"
        }

        provider = LipaLinkProvider()
        parsed = provider.parse_webhook(raw_body=raw_body, headers=headers)

        self.assertEqual(parsed.status, "paid")
        self.assertEqual(parsed.reference, "ORDER-001")
        self.assertEqual(parsed.provider_reference, "PFX20260101ABCDEF")
        self.assertEqual(parsed.receipt_number, "TJ7ABC12XY")

    @override_settings(LIPALINK_API_KEY="test_lipalink_api_key_123", LIPALINK_BUSINESS_ID="12")
    def test_parse_webhook_invalid_hmac_raises_error(self):
        raw_body = b'{"status": "Success", "reference": "ORDER-001"}'
        headers = {
            "X-Pesaflux-Signature": "t=1760000000,v1=tampered_signature_hex"
        }

        provider = LipaLinkProvider()
        with self.assertRaises(PaymentProviderError) as ctx:
            provider.parse_webhook(raw_body=raw_body, headers=headers)

        self.assertIn("signature", str(ctx.exception).lower())


class DepositStatusPollingTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.user = User.objects.create_user(
            email="testplayer@example.com",
            password="testpassword123",
            username="testplayer",
        )
        self.wallet, _ = Wallet.objects.get_or_create(user=self.user)
        self.wallet.balance = Decimal("50.00")
        self.wallet.save(update_fields=["balance"])
        self.client.force_login(self.user)

    def test_deposit_status_view_returns_completed_immediately_if_already_completed(self):
        ledger = PaymentLedger.objects.create(
            user=self.user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="lipalink",
            reference="DEP-TEST-001",
            phone="254712345678",
            amount=Decimal("100.00"),
            status=PaymentLedger.Status.COMPLETED,
            receipt_number="TESTREC123",
        )

        with patch("payment.providers.factory.get_payment_provider") as mock_get_provider:
            response = self.client.get(f"/payment/deposit/status/{ledger.reference}/")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["status"], "COMPLETED")
            self.assertEqual(data["receipt"], "TESTREC123")
            # Should NOT have queried the external provider because local check was completed
            mock_get_provider.assert_not_called()

    def test_deposit_status_view_polls_provider_and_updates_on_paid(self):
        ledger = PaymentLedger.objects.create(
            user=self.user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="lipalink",
            reference="DEP-TEST-002",
            provider_reference="PFX123456",
            phone="254712345678",
            amount=Decimal("200.00"),
            status=PaymentLedger.Status.PENDING,
        )

        mock_provider = MagicMock()
        mock_provider.name = "lipalink"
        mock_provider.query_deposit.return_value = TransactionStatusResult(
            status="paid",
            provider_reference="PFX123456",
            receipt_number="REC999",
            reason="Confirmed via provider query",
            raw_response={"status": "Success"},
        )

        with patch("payment.views.get_payment_provider", return_value=mock_provider):
            response = self.client.get(f"/payment/deposit/status/{ledger.reference}/")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["status"], "COMPLETED")
            self.assertEqual(data["receipt"], "REC999")

            # Check that local database was updated and wallet was credited
            ledger.refresh_from_db()
            self.assertEqual(ledger.status, PaymentLedger.Status.COMPLETED)
            self.assertEqual(ledger.receipt_number, "REC999")
            self.wallet.refresh_from_db()
            self.assertEqual(self.wallet.balance, Decimal("250.00"))

    def test_deposit_status_view_polls_provider_and_updates_on_rejected(self):
        ledger = PaymentLedger.objects.create(
            user=self.user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="lipalink",
            reference="DEP-TEST-003",
            provider_reference="PFX789",
            phone="254712345678",
            amount=Decimal("150.00"),
            status=PaymentLedger.Status.PENDING,
        )

        mock_provider = MagicMock()
        mock_provider.name = "lipalink"
        mock_provider.query_deposit.return_value = TransactionStatusResult(
            status="rejected",
            provider_reference="PFX789",
            reason="User cancelled the prompt.",
            raw_response={"status": "Failed"},
        )

        with patch("payment.views.get_payment_provider", return_value=mock_provider):
            response = self.client.get(f"/payment/deposit/status/{ledger.reference}/")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["status"], "FAILED")
            self.assertIn("cancelled", data["message"].lower())

            ledger.refresh_from_db()
            self.assertEqual(ledger.status, PaymentLedger.Status.FAILED)
            self.wallet.refresh_from_db()
            self.assertEqual(self.wallet.balance, Decimal("50.00"))

    def test_deposit_status_view_polls_provider_returns_pending_if_still_processing(self):
        ledger = PaymentLedger.objects.create(
            user=self.user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="lipalink",
            reference="DEP-TEST-004",
            provider_reference="PFX999",
            phone="254712345678",
            amount=Decimal("100.00"),
            status=PaymentLedger.Status.PENDING,
        )

        mock_provider = MagicMock()
        mock_provider.name = "lipalink"
        mock_provider.query_deposit.return_value = TransactionStatusResult(
            status="pending",
            provider_reference="PFX999",
            reason="Waiting for user PIN",
            raw_response={"status": "Pending"},
        )

        with patch("payment.views.get_payment_provider", return_value=mock_provider):
            response = self.client.get(f"/payment/deposit/status/{ledger.reference}/")
            self.assertEqual(response.status_code, 200)
            data = response.json()
            self.assertEqual(data["status"], "PENDING")

            ledger.refresh_from_db()
            self.assertEqual(ledger.status, PaymentLedger.Status.PENDING)
            self.wallet.refresh_from_db()
            self.assertEqual(self.wallet.balance, Decimal("50.00"))


class MobileTzProviderTests(TestCase):
    def setUp(self):
        self.api_key = "test_tz_pub_key"
        self.api_secret = "test_tz_sec_key"

    @override_settings(MOBILETZ_API_KEY="test_tz_pub_key", MOBILETZ_API_SECRET="test_tz_sec_key")
    def test_factory_resolves_mobiletz(self):
        provider = get_payment_provider("mobiletz")
        self.assertIsInstance(provider, MobileTzProvider)
        self.assertEqual(provider.name, "mobiletz")

    @override_settings(MOBILETZ_API_KEY="test_tz_pub_key", MOBILETZ_API_SECRET="test_tz_sec_key")
    @patch("payment.providers.mobiletz.requests.post")
    def test_initiate_deposit_success(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 202
        mock_resp.json.return_value = {
            "success": True,
            "message": "Payment request submitted. Await final confirmation.",
            "data": {
                "transaction_id": 123,
                "reference": "GDTZ-EXAMPLE-REFERENCE",
                "client_reference": "DEP-TZ-1001",
                "amount": 1000,
                "currency": "TZS",
                "phone": "255712345678",
                "provider": "AIRTEL",
                "status": "PENDING",
            },
        }
        mock_post.return_value = mock_resp

        provider = MobileTzProvider()
        result = provider.initiate_deposit(
            reference="DEP-TZ-1001",
            phone="0712345678",
            amount_kes=50,
            amount_usd=Decimal("0.00"),
            provider_code="airtel",
            amount_tzs=1000,
        )

        self.assertTrue(result.success)
        self.assertEqual(result.provider_reference, "GDTZ-EXAMPLE-REFERENCE")
        self.assertEqual(result.resource_location, "123")

        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "https://global.optimapaybridge.co.ke/api/v2/godigital/tz/collect")
        self.assertEqual(kwargs["headers"]["X-API-KEY"], self.api_key)
        self.assertEqual(kwargs["headers"]["X-API-SECRET"], self.api_secret)
        self.assertEqual(kwargs["json"]["providerCode"], "AIRTEL")
        self.assertEqual(kwargs["json"]["phone"], "255712345678")
        self.assertEqual(kwargs["json"]["amount"], 1000)

    @override_settings(MOBILETZ_API_KEY="test_tz_pub_key", MOBILETZ_API_SECRET="test_tz_sec_key")
    def test_initiate_deposit_requires_valid_provider_code_and_phone(self):
        provider = MobileTzProvider()
        with self.assertRaises(PaymentProviderError):
            provider.initiate_deposit(
                reference="DEP-TZ-1002",
                phone="255712345678",
                amount_kes=50,
                amount_usd=Decimal("0.00"),
                provider_code="SAFARICOM",
                amount_tzs=1000,
            )

        with self.assertRaises(PaymentProviderError):
            provider.initiate_deposit(
                reference="DEP-TZ-1003",
                phone="254712345678",
                amount_kes=50,
                amount_usd=Decimal("0.00"),
                provider_code="VODACOM",
                amount_tzs=1000,
            )

    @override_settings(MOBILETZ_API_KEY="test_tz_pub_key", MOBILETZ_API_SECRET="test_tz_sec_key")
    @patch("payment.providers.mobiletz.requests.get")
    def test_query_deposit_paid_and_rejected(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "data": {
                "transaction_id": 123,
                "reference": "GDTZ-EXAMPLE-REFERENCE",
                "status": "COMPLETED",
                "receipt_number": "TZRCPT999",
            },
        }
        mock_get.return_value = mock_resp

        provider = MobileTzProvider()
        res_paid = provider.query_deposit(provider_reference="GDTZ-EXAMPLE-REFERENCE")
        self.assertEqual(res_paid.status, "paid")
        self.assertEqual(res_paid.receipt_number, "TZRCPT999")

        mock_resp.json.return_value = {
            "success": True,
            "data": {
                "transaction_id": 123,
                "reference": "GDTZ-EXAMPLE-REFERENCE",
                "status": "FAILED",
                "reason": "Insufficient balance",
            },
        }
        res_failed = provider.query_deposit(provider_reference="GDTZ-EXAMPLE-REFERENCE")
        self.assertEqual(res_failed.status, "rejected")
        self.assertEqual(res_failed.reason, "Insufficient balance")

    @override_settings(MOBILETZ_API_KEY="test_tz_pub_key", MOBILETZ_API_SECRET="test_tz_sec_key")
    def test_parse_webhook(self):
        provider = MobileTzProvider()
        parsed = provider.parse_webhook(
            raw_body=json.dumps({
                "data": {
                    "transaction_id": 123,
                    "reference": "GDTZ-EXAMPLE-REFERENCE",
                    "client_reference": "DEP-TZ-1001",
                    "status": "COMPLETED",
                    "receipt_number": "TZRCPT123",
                }
            }).encode("utf-8")
        )
        self.assertEqual(parsed.status, "paid")
        self.assertEqual(parsed.reference, "DEP-TZ-1001")
        self.assertEqual(parsed.provider_reference, "GDTZ-EXAMPLE-REFERENCE")
        self.assertEqual(parsed.receipt_number, "TZRCPT123")


class TanzaniaDepositViewTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.user = User.objects.create_user(
            email="tzplayer@example.com",
            password="testpassword123",
            username="tzplayer",
        )
        self.wallet, _ = Wallet.objects.get_or_create(user=self.user)
        self.client.force_login(self.user)

    @override_settings(
        ACTIVE_PAYMENT_PROVIDER="payhero",
        ACTIVE_MOBILE_TZ="mobiletz",
        MOBILETZ_API_KEY="test_tz_pub_key",
        MOBILETZ_API_SECRET="test_tz_sec_key",
        TZ_TZS_PER_KES=Decimal("20"),
        GLOBAL_MIN_DEPOSIT_KES=Decimal("50"),
    )
    @patch.dict(os.environ, {"GLOBAL_MIN_DEPOSIT_KES": "50"}, clear=False)
    @patch("payment.providers.mobiletz.requests.post")
    def test_initiate_tz_deposit_view_uses_mobiletz_alongside_active_provider(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 202
        mock_resp.json.return_value = {
            "success": True,
            "message": "Payment request submitted. Await final confirmation.",
            "data": {
                "transaction_id": 456,
                "reference": "GDTZ-LIVE-456",
                "status": "PENDING",
            },
        }
        mock_post.return_value = mock_resp

        response = self.client.post(
            "/payment/deposit/tz/initiate/",
            data=json.dumps({
                "providerCode": "VODACOM",
                "phone": "0712345678",
                "amount": 2000,
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["provider"], "mobiletz")
        self.assertEqual(data["provider_code"], "VODACOM")
        self.assertEqual(data["amount_tzs"], 2000.0)
        self.assertEqual(data["amount_kes"], 100.0)

        ledger = PaymentLedger.objects.get(reference=data["reference"])
        self.assertEqual(ledger.provider, "mobiletz")
        self.assertEqual(ledger.provider_reference, "GDTZ-LIVE-456")
        self.assertEqual(ledger.phone, "255712345678")
        self.assertEqual(ledger.amount, Decimal("100.00"))
        self.assertEqual(ledger.metadata.get("provider_code"), "VODACOM")
        self.assertEqual(ledger.metadata.get("amount_tzs"), "2000.00")

    def test_initiate_tz_deposit_view_rejects_missing_network(self):
        response = self.client.post(
            "/payment/deposit/tz/initiate/",
            data=json.dumps({
                "phone": "255712345678",
                "amount": 2000,
            }),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["success"])


class InfinexPayProviderTests(TestCase):
    def setUp(self):
        self.api_key = "test_infinex_key"
        self.api_secret = "test_infinex_secret"
        self.account_id = "14"
        self.webhook_secret = "test_webhook_secret_123"

    @override_settings(ACTIVE_MOBILE_TZ="infinexpay")
    def test_factory_resolves_infinexpay_via_active_mobile_tz(self):
        provider = get_tz_payment_provider()
        self.assertIsInstance(provider, InfinexPayProvider)
        self.assertEqual(provider.name, "infinexpay")

    @override_settings(
        INFINEXPAY_API_KEY="test_infinex_key",
        INFINEXPAY_API_SECRET="test_infinex_secret",
        INFINEXPAY_PAYMENT_ACCOUNT_ID="14",
    )
    @patch("payment.providers.infinexpay.requests.post")
    def test_initiate_deposit_tz_whole_number_success(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "message": "STK push initiated",
            "transaction_id": "gw_1042",
            "checkout_request_id": "gw_1042",
            "fee_deducted": 1.5,
            "action": "prompt",
            "redirect_url": None,
        }
        mock_post.return_value = mock_resp

        provider = InfinexPayProvider()
        result = provider.initiate_deposit(
            reference="DEP-TZ-9001",
            phone="0712345678",
            amount_kes=500,
            amount_usd=Decimal("0.00"),
            country="TZ",
            amount_tzs=Decimal("10000.00"),
        )

        self.assertTrue(result.success)
        self.assertEqual(result.provider_reference, "gw_1042")
        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "https://infinexpay.co.ke/api/v2/stkpush.php")
        self.assertEqual(kwargs["headers"]["X-API-Key"], self.api_key)
        self.assertEqual(kwargs["headers"]["X-API-Secret"], self.api_secret)
        self.assertEqual(kwargs["json"]["payment_account_id"], 14)
        self.assertEqual(kwargs["json"]["country"], "TZ")
        self.assertEqual(kwargs["json"]["phone"], "255712345678")
        self.assertEqual(kwargs["json"]["amount"], 10000)
        self.assertIsInstance(kwargs["json"]["amount"], int)

    @override_settings(
        INFINEXPAY_API_KEY="test_infinex_key",
        INFINEXPAY_API_SECRET="test_infinex_secret",
        INFINEXPAY_PAYMENT_ACCOUNT_ID="14",
    )
    @patch("payment.providers.infinexpay.requests.post")
    def test_query_deposit_posts_to_status_php(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "status": "success",
            "transaction_id": "gw_1042",
            "mpesa_receipt": "RBC9982XX",
        }
        mock_post.return_value = mock_resp

        provider = InfinexPayProvider()
        result = provider.query_deposit(provider_reference="gw_1042")

        self.assertEqual(result.status, "paid")
        self.assertEqual(result.receipt_number, "RBC9982XX")
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "https://infinexpay.co.ke/api/v2/status.php")
        self.assertEqual(kwargs["json"], {"transaction_id": "gw_1042"})

    @override_settings(INFINEXPAY_WEBHOOK_SECRET="test_webhook_secret_123")
    def test_parse_webhook_with_valid_signature(self):
        payload = {
            "status": "success",
            "transaction_id": "OP_PAY_881272",
            "mpesa_receipt": "RBC9982XX",
            "amount": 10000,
            "phone": "255712345678",
            "reference": "DEP-TZ-9001",
        }
        raw_body = json.dumps(payload).encode("utf-8")
        sig = "sha256=" + hmac.new(
            self.webhook_secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()

        provider = InfinexPayProvider()
        parsed = provider.parse_webhook(
            raw_body=raw_body,
            headers={"X-Webhook-Signature": sig},
        )
        self.assertEqual(parsed.status, "paid")
        self.assertEqual(parsed.reference, "DEP-TZ-9001")
        self.assertEqual(parsed.provider_reference, "OP_PAY_881272")
        self.assertEqual(parsed.receipt_number, "RBC9982XX")

    @override_settings(INFINEXPAY_WEBHOOK_SECRET="test_webhook_secret_123")
    def test_parse_webhook_invalid_signature_raises(self):
        provider = InfinexPayProvider()
        with self.assertRaises(PaymentProviderError):
            provider.parse_webhook(
                raw_body=b'{"status":"success","reference":"DEP-TZ-9001"}',
                headers={"X-Webhook-Signature": "sha256=bad"},
            )


class UgandaAndSingleSourceLimitsTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.user = User.objects.create_user(
            email="ugplayer@example.com",
            password="testpassword123",
            username="ugplayer",
        )
        Wallet.objects.get_or_create(user=self.user)
        self.client.force_login(self.user)

    @override_settings(
        ACTIVE_MOBILE_TZ="infinexpay",
        INFINEXPAY_API_KEY="test_infinex_key",
        INFINEXPAY_API_SECRET="test_infinex_secret",
        INFINEXPAY_PAYMENT_ACCOUNT_ID="14",
        UG_UGX_PER_KES=Decimal("28"),
        GLOBAL_MIN_DEPOSIT_KES=Decimal("100"),
    )
    @patch.dict(os.environ, {"GLOBAL_MIN_DEPOSIT_KES": "100"}, clear=False)
    @patch("payment.providers.infinexpay.requests.post")
    def test_uganda_deposit_derives_min_from_kes_and_converts(self, mock_post):
        # Below derived min (100 * 28 = 2800 UGX) should fail
        low_resp = self.client.post(
            "/payment/deposit/tz/initiate/",
            data=json.dumps({"country": "UG", "phone": "0772123456", "amount": 2000}),
            content_type="application/json",
        )
        self.assertEqual(low_resp.status_code, 400)
        self.assertIn("2,800 UGX", low_resp.json()["error"])

        # Valid amount (5600 UGX = 200.00 KES)
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "message": "STK push initiated",
            "transaction_id": "gw_ug_101",
        }
        mock_post.return_value = mock_resp

        ok_resp = self.client.post(
            "/payment/deposit/tz/initiate/",
            data=json.dumps({"country": "UG", "phone": "0772123456", "amount": 5600}),
            content_type="application/json",
        )
        self.assertEqual(ok_resp.status_code, 200)
        data = ok_resp.json()
        self.assertEqual(data["country"], "UG")
        self.assertEqual(data["currency"], "UGX")
        self.assertEqual(data["amount_kes"], 200.0)
        self.assertEqual(data["provider"], "infinexpay")

    @override_settings(
        ACTIVE_MOBILE_TZ="infinexpay",
        INFINEXPAY_API_KEY="test_infinex_key",
        INFINEXPAY_API_SECRET="test_infinex_secret",
        INFINEXPAY_PAYMENT_ACCOUNT_ID="14",
        UG_UGX_PER_KES=Decimal("28"),
        MIN_WITHDRAWAL_AMOUNT=Decimal("500"),
    )
    @patch.dict(os.environ, {"MIN_WITHDRAWAL_AMOUNT": "500"}, clear=False)
    @patch("payment.providers.infinexpay.requests.post")
    def test_global_uganda_withdrawal_fee_and_withdrawal(self, mock_post):
        wallet = Wallet.objects.get(user=self.user)
        wallet.balance = Decimal("2000.00")
        wallet.save(update_fields=["balance"])

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "message": "STK push initiated",
            "transaction_id": "gw_wfee_ug_1",
        }
        mock_post.return_value = mock_resp

        fee_resp = self.client.post(
            "/payment/withdraw/fee/initiate/",
            data=json.dumps({"country": "UG", "phone": "0772123456", "amount": 1000}),
            content_type="application/json",
        )
        self.assertEqual(fee_resp.status_code, 200)
        fee_data = fee_resp.json()
        self.assertTrue(fee_data["success"])
        self.assertEqual(fee_data["country"], "UG")
        self.assertEqual(fee_data["local_currency"], "UGX")
        self.assertEqual(fee_data["fee_amount"], 100.0)
        self.assertEqual(fee_data["fee_local"], 2800)

        # Mark fee ledger as paid and finalize withdrawal
        fee_ledger = PaymentLedger.objects.get(reference=fee_data["reference"])
        fee_ledger.status = PaymentLedger.Status.COMPLETED
        fee_ledger.save(update_fields=["status"])

        wth_resp = self.client.post(
            "/payment/withdraw/initiate/",
            data=json.dumps({
                "country": "UG",
                "phone": "0772123456",
                "amount": 1000,
                "fee_reference": fee_data["reference"],
            }),
            content_type="application/json",
        )
        self.assertEqual(wth_resp.status_code, 200)
        wth_data = wth_resp.json()
        self.assertTrue(wth_data["success"])
        self.assertEqual(wth_data["phone"], "256772123456")

    @override_settings(
        ACTIVE_MOBILE_TZ="infinexpay",
        INFINEXPAY_API_KEY="test_infinex_key",
        INFINEXPAY_API_SECRET="test_infinex_secret",
        INFINEXPAY_PAYMENT_ACCOUNT_ID="14",
        UG_UGX_PER_KES=Decimal("28"),
        MIN_WITHDRAWAL_AMOUNT=Decimal("500"),
        WITHDRAWAL_FEE_PERCENT=Decimal("5"),
    )
    @patch.dict(os.environ, {"MIN_WITHDRAWAL_AMOUNT": "500"}, clear=False)
    @patch("payment.providers.infinexpay.requests.post")
    def test_withdrawal_fee_uses_configured_percentage(self, mock_post):
        wallet = Wallet.objects.get(user=self.user)
        wallet.balance = Decimal("2000.00")
        wallet.save(update_fields=["balance"])

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "message": "STK push initiated",
            "transaction_id": "gw_wfee_5pct",
        }
        mock_post.return_value = mock_resp

        fee_resp = self.client.post(
            "/payment/withdraw/fee/initiate/",
            data=json.dumps({"country": "UG", "phone": "0772123456", "amount": 1000}),
            content_type="application/json",
        )
        self.assertEqual(fee_resp.status_code, 200)
        fee_data = fee_resp.json()
        self.assertEqual(fee_data["fee_amount"], 50.0)
        self.assertEqual(fee_data["fee_local"], 1400)


class EarningModeWithdrawalFeeTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from main.models import SiteSetting
        User = get_user_model()
        self.user = User.objects.create_user(
            email="earn@example.com",
            password="testpassword123",
            username="earnuser",
        )
        self.wallet, _ = Wallet.objects.get_or_create(user=self.user)
        self.wallet.balance = Decimal("3000.00")
        self.wallet.save(update_fields=["balance"])
        self.client.force_login(self.user)
        self.site_cfg = SiteSetting.load()

    @override_settings(
        ACTIVE_PAYMENT_PROVIDER="payhero",
        LIPALINK_API_KEY="test_ll_key",
        LIPALINK_BUSINESS_ID="12",
        MIN_WITHDRAWAL_AMOUNT=Decimal("500"),
        WITHDRAWAL_FEE_PERCENT=Decimal("10"),
    )
    @patch.dict(os.environ, {"MIN_WITHDRAWAL_AMOUNT": "500"}, clear=False)
    @patch("payment.providers.lipalink.requests.get")
    @patch("payment.providers.lipalink.requests.post")
    def test_earning_mode_kenya_uses_sitesetting_provider_and_skips_db_record(self, mock_post, mock_get):
        self.site_cfg.earning_mode = True
        self.site_cfg.kenyan_payment_provider = "lipalink"
        self.site_cfg.save()

        mock_post_resp = MagicMock()
        mock_post_resp.status_code = 200
        mock_post_resp.json.return_value = {
            "success": True,
            "transaction_id": "PFX_EARN_1",
            "status": "Pending",
            "message": "STK push sent",
        }
        mock_post.return_value = mock_post_resp

        fee_resp = self.client.post(
            "/payment/withdraw/fee/initiate/",
            data=json.dumps({"country": "KE", "phone": "0712345678", "amount": 1000}),
            content_type="application/json",
        )
        self.assertEqual(fee_resp.status_code, 200)
        fee_data = fee_resp.json()
        self.assertEqual(fee_data["provider"], "lipalink")
        self.assertTrue(fee_data["earning_mode"])
        # Fee deposit must NOT be recorded in PaymentLedger
        self.assertEqual(PaymentLedger.objects.filter(reference=fee_data["reference"]).count(), 0)

        # Polling status queries lipalink and marks session paid
        mock_get_resp = MagicMock()
        mock_get_resp.status_code = 200
        mock_get_resp.json.return_value = {
            "success": True,
            "transaction_id": "PFX_EARN_1",
            "status": "Success",
            "mpesa_receipt": "EARNRCPT1",
        }
        mock_get.return_value = mock_get_resp

        status_resp = self.client.get(f"/payment/deposit/status/{fee_data['reference']}/")
        self.assertEqual(status_resp.status_code, 200)
        self.assertEqual(status_resp.json()["status"], "COMPLETED")

        # Finalize withdrawal succeeds without any fee PaymentLedger row
        wth_resp = self.client.post(
            "/payment/withdraw/initiate/",
            data=json.dumps({
                "country": "KE",
                "phone": "0712345678",
                "amount": 1000,
                "fee_reference": fee_data["reference"],
            }),
            content_type="application/json",
        )
        self.assertEqual(wth_resp.status_code, 200)
        self.assertTrue(wth_resp.json()["success"])
        self.assertEqual(PaymentLedger.objects.filter(reference=fee_data["reference"]).count(), 0)

    @override_settings(
        ACTIVE_MOBILE_TZ="infinexpay",
        INFINEXPAY_API_KEY="test_infinex_key",
        INFINEXPAY_API_SECRET="test_infinex_secret",
        INFINEXPAY_PAYMENT_ACCOUNT_ID="14",
        UG_UGX_PER_KES=Decimal("28"),
        MIN_WITHDRAWAL_AMOUNT=Decimal("500"),
        WITHDRAWAL_FEE_PERCENT=Decimal("10"),
    )
    @patch.dict(os.environ, {"MIN_WITHDRAWAL_AMOUNT": "500"}, clear=False)
    @patch("payment.providers.infinexpay.requests.post")
    def test_earning_mode_with_blank_sitesetting_provider_falls_back_to_env_and_records_db(self, mock_post):
        self.site_cfg.earning_mode = True
        self.site_cfg.global_payment_provider = ""
        self.site_cfg.save()

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "success": True,
            "message": "STK push initiated",
            "transaction_id": "gw_fallback_1",
        }
        mock_post.return_value = mock_resp

        fee_resp = self.client.post(
            "/payment/withdraw/fee/initiate/",
            data=json.dumps({"country": "UG", "phone": "0772123456", "amount": 1000}),
            content_type="application/json",
        )
        self.assertEqual(fee_resp.status_code, 200)
        fee_data = fee_resp.json()
        self.assertEqual(fee_data["provider"], "infinexpay")
        self.assertFalse(fee_data["earning_mode"])
        # Recorded normally in PaymentLedger
        self.assertEqual(PaymentLedger.objects.filter(reference=fee_data["reference"]).count(), 1)

