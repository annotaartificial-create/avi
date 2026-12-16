from django.urls import path

from . import views

app_name = "crypto"

urlpatterns = [
    path("deposit/info/", views.crypto_deposit_info, name="deposit_info"),
    path("deposit/check/", views.crypto_check_deposit, name="deposit_check"),
    path("signal/check/", views.crypto_signal_check, name="signal_check"),
    path("history/", views.crypto_history, name="history"),
]
