from decimal import Decimal, ROUND_CEILING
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

    global_min_env = os.getenv('GLOBAL_MIN_DEPOSIT_KES', '').strip()
    if global_min_env:
        try:
            global_min_kes = Decimal(global_min_env)
        except Exception:
            global_min_kes = getattr(settings, 'GLOBAL_MIN_DEPOSIT_KES', Decimal('500.00'))
    else:
        global_min_kes = getattr(settings, 'GLOBAL_MIN_DEPOSIT_KES', Decimal('500.00'))

    tz_rate = getattr(settings, 'TZ_TZS_PER_KES', getattr(settings, 'MOBILETZ_TZS_PER_KES', Decimal('20')))
    if tz_rate <= 0:
        tz_rate = Decimal('20')
    ug_rate = getattr(settings, 'UG_UGX_PER_KES', Decimal('28'))
    if ug_rate <= 0:
        ug_rate = Decimal('28')

    min_dep_tzs = int((global_min_kes * tz_rate).to_integral_value(rounding=ROUND_CEILING))
    max_dep_tzs = min(int((max_dep * tz_rate).to_integral_value(rounding=ROUND_CEILING)), 100000000)
    min_dep_ugx = int((global_min_kes * ug_rate).to_integral_value(rounding=ROUND_CEILING))
    max_dep_ugx = int((max_dep * ug_rate).to_integral_value(rounding=ROUND_CEILING))

    min_wth_env = (os.getenv('MIN_WITHDRAWAL_AMOUNT', '') or os.getenv('MINIMUM_WITHDRAWAL', '')).strip()
    if min_wth_env:
        try:
            min_wth = Decimal(min_wth_env)
        except Exception:
            min_wth = getattr(settings, 'MIN_WITHDRAWAL_AMOUNT', Decimal('500.00'))
    else:
        min_wth = getattr(settings, 'MIN_WITHDRAWAL_AMOUNT', Decimal('500.00'))
    max_wth = getattr(settings, 'MAX_WITHDRAWAL_AMOUNT', Decimal('150000.00'))

    fee_pct_env = os.getenv('WITHDRAWAL_FEE_PERCENT', '').strip()
    if fee_pct_env:
        try:
            fee_pct = Decimal(fee_pct_env)
        except Exception:
            fee_pct = getattr(settings, 'WITHDRAWAL_FEE_PERCENT', Decimal('10'))
    else:
        fee_pct = getattr(settings, 'WITHDRAWAL_FEE_PERCENT', Decimal('10'))
    if fee_pct < 0:
        fee_pct = Decimal('0')
    fee_pct_display = int(fee_pct) if fee_pct == int(fee_pct) else float(fee_pct)

    return {
        'site_settings': settings_obj,
        'active_mobile_tz': getattr(settings, 'ACTIVE_MOBILE_TZ', 'mobiletz'),
        'min_deposit_amount': min_dep,
        'max_deposit_amount': max_dep,
        'tz_tzs_per_kes': tz_rate,
        'ug_ugx_per_kes': ug_rate,
        'min_deposit_tzs': min_dep_tzs,
        'max_deposit_tzs': max_dep_tzs,
        'min_deposit_ugx': min_dep_ugx,
        'max_deposit_ugx': max_dep_ugx,
        'mobiletz_tzs_per_kes': tz_rate,
        'mobiletz_min_deposit_tzs': min_dep_tzs,
        'mobiletz_max_deposit_tzs': max_dep_tzs,
        'min_withdrawal_amount': min_wth,
        'max_withdrawal_amount': max_wth,
        'withdrawal_fee_percent': fee_pct_display,
        'crypto_kes_per_usd': float(getattr(settings, 'CRYPTO_KES_PER_USD', Decimal('129'))),
    }
