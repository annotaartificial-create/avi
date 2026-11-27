from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from payment.models import PaymentLedger, Wallet

User = get_user_model()


class OpsReasonFieldTests(TestCase):
    def setUp(self):
        self.ops_user = User.objects.create_user(
            email="ops_admin@example.com",
            password="testpassword123",
            username="opsadmin",
            is_ops=True,
            is_staff=True,
        )
        self.marketer_user = User.objects.create_user(
            email="marketer@example.com",
            password="testpassword123",
            username="marketer1",
            is_marketer=True,
        )
        self.player_user = User.objects.create_user(
            email="player@example.com",
            password="testpassword123",
            username="player1",
        )
        self.wallet, _ = Wallet.objects.get_or_create(user=self.player_user)
        self.wallet.balance = Decimal("1000.00")
        self.wallet.save(update_fields=["balance"])

    def test_payment_ledger_reason_property(self):
        # 1. Failed transaction with error_message
        failed_ledger = PaymentLedger.objects.create(
            user=self.player_user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="lipalink",
            reference="DEP-REASON-FAIL-1",
            amount=Decimal("100.00"),
            status=PaymentLedger.Status.FAILED,
            error_message="Request Cancelled by user.",
        )
        self.assertEqual(failed_ledger.reason, "Request Cancelled by user.")

        # 2. Completed transaction with description
        completed_ledger = PaymentLedger.objects.create(
            user=self.player_user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="lipalink",
            reference="DEP-REASON-SUCCESS-1",
            amount=Decimal("200.00"),
            status=PaymentLedger.Status.COMPLETED,
            receipt_number="TJ7ABC12XY",
            description="Payment confirmed via LipaLink callback",
        )
        self.assertEqual(completed_ledger.reason, "Payment confirmed via LipaLink callback")

        # 3. Fallback to raw_response if description/error_message is empty
        fallback_ledger = PaymentLedger.objects.create(
            user=self.player_user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="daraja",
            reference="DEP-REASON-FALLBACK-1",
            amount=Decimal("300.00"),
            status=PaymentLedger.Status.FAILED,
            raw_response={"ResultDesc": "The balance is insufficient for the transaction"},
        )
        self.assertEqual(fallback_ledger.reason, "The balance is insufficient for the transaction")

    def test_payments_view_displays_reason_column(self):
        PaymentLedger.objects.create(
            user=self.player_user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="daraja",
            reference="DEP-VIEW-TEST-1",
            amount=Decimal("250.00"),
            status=PaymentLedger.Status.FAILED,
            error_message="DS timeout waiting for response",
        )

        self.client.force_login(self.ops_user)
        response = self.client.get(reverse('ops:payments'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Reason / Details")
        self.assertContains(response, "DS timeout waiting for response")

    def test_marketer_daily_deposits_displays_reason_column(self):
        PaymentLedger.objects.create(
            user=self.player_user,
            wallet=self.wallet,
            transaction_type=PaymentLedger.TransactionType.DEPOSIT,
            provider="lipalink",
            reference="DEP-MKT-TEST-1",
            amount=Decimal("500.00"),
            status=PaymentLedger.Status.COMPLETED,
            receipt_number="XYZ12345",
            description="Deposit confirmed via M-Pesa STK",
        )

        self.client.force_login(self.marketer_user)
        response = self.client.get(reverse('ops:marketer'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Reason / Details")
        self.assertContains(response, "Deposit confirmed via M-Pesa STK")
