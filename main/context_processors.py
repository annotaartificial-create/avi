from decimal import Decimal
from django.conf import settings
from .models import SiteSetting


def site_settings(request):
    """
    Exposes the singleton site settings instance to all templates globally.
    Usage: {{ site_settings.name }}, {{ site_settings.contact_email }}, etc.
    """
    try:
        settings_obj = SiteSetting.load()
    except Exception:
        # Fallback if database or table is not yet migrated
        class DummySettings:
            name = 'Avingine'
            logo = None
            favicon = None
            tagline = 'High-Frequency Market & Execution Engine'
            contact_email = 'support@avingine.com'
            contact_phone = '+1 (555) 019-2834'
            currency_symbol = '$'
            currency_code = 'USD'
            copyright_text = 'Avingine Systems. All rights reserved.'
            is_maintenance_mode = False
        settings_obj = DummySettings()

    import os
    min_env = os.getenv('MIN_DEPOSIT_AMOUNT', '').strip()
    if min_env:
        try:
            min_dep = Decimal(min_env)
        except Exception:
            min_dep = getattr(settings, 'MIN_DEPOSIT_AMOUNT', Decimal('10.00'))
    else:
        min_dep = getattr(settings, 'MIN_DEPOSIT_AMOUNT', Decimal('10.00'))
    max_dep = getattr(settings, 'MAX_DEPOSIT_AMOUNT', Decimal('150000.00'))
    tzs_per_kes = getattr(settings, 'MOBILETZ_TZS_PER_KES', Decimal('20'))
    min_dep_tzs = getattr(settings, 'MOBILETZ_MIN_DEPOSIT_TZS', Decimal('100'))
    max_dep_tzs = getattr(settings, 'MOBILETZ_MAX_DEPOSIT_TZS', Decimal('100000000'))

    min_wth_env = (os.getenv('MIN_WITHDRAWAL_AMOUNT', '') or os.getenv('MINIMUM_WITHDRAWAL', '')).strip()
    if min_wth_env:
        try:
            min_wth = Decimal(min_wth_env)
        except Exception:
            min_wth = getattr(settings, 'MIN_WITHDRAWAL_AMOUNT', Decimal('500.00'))
    else:
        min_wth = getattr(settings, 'MIN_WITHDRAWAL_AMOUNT', Decimal('500.00'))
    max_wth = getattr(settings, 'MAX_WITHDRAWAL_AMOUNT', Decimal('150000.00'))

    return {
        'site_settings': settings_obj,
        'min_deposit_amount': min_dep,
        'max_deposit_amount': max_dep,
<<<<<<< HEAD
        'mobiletz_tzs_per_kes': tzs_per_kes,
        'mobiletz_min_deposit_tzs': min_dep_tzs,
        'mobiletz_max_deposit_tzs': max_dep_tzs,
=======
        'min_withdrawal_amount': min_wth,
        'max_withdrawal_amount': max_wth,
>>>>>>> 7df4e6ca824f92d99fe2677a6ed7bca9c2cacf69
    }
