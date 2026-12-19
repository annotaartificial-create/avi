from decimal import Decimal
from django.db import models
from django.utils.translation import gettext_lazy as _


class SiteSetting(models.Model):
    """
    Singleton model holding global site-wide constants and contact details.
    Only one instance exists (pk=1).
    """
    name = models.CharField(
        _('Site Name'),
        max_length=100,
        default='Avingine',
        help_text=_('Public name of the project/platform')
    )
    logo = models.FileField(
        _('Site Logo'),
        upload_to='site/logos/',
        blank=True,
        null=True,
        help_text=_('Upload logo file (SVG, PNG, WebP). Used across all site headers.')
    )
    favicon = models.FileField(
        _('Site Favicon'),
        upload_to='site/favicons/',
        blank=True,
        null=True,
        help_text=_('Upload browser favicon (.ico, .png, .svg).')
    )
    tagline = models.CharField(
        _('Tagline'),
        max_length=255,
        default='High-Frequency Market & Execution Engine',
        blank=True
    )
    contact_email = models.EmailField(
        _('Contact Email'),
        default='support@avingine.com',
        help_text=_('Primary email for support and notifications')
    )
    contact_phone = models.CharField(
        _('Contact Phone'),
        max_length=50,
        blank=True,
        default='+1 (555) 019-2834',
        help_text=_('Customer or operations contact phone')
    )
    phone_number = models.CharField(
        _('WhatsApp Phone Number'),
        max_length=50,
        blank=True,
        default='',
        help_text=_('Phone number used for the floating WhatsApp chat button (e.g. 2547XXXXXXXX).')
    )
    address = models.CharField(
        _('Physical / Legal Address'),
        max_length=255,
        blank=True,
        default=''
    )
    currency_symbol = models.CharField(
        _('Currency Symbol'),
        max_length=5,
        default='$',
        help_text=_('Default currency symbol for display (e.g. $, KES)')
    )
    currency_code = models.CharField(
        _('Currency Code'),
        max_length=10,
        default='USD',
        help_text=_('ISO currency code (e.g. USD, KES)')
    )
    copyright_text = models.CharField(
        _('Copyright Text'),
        max_length=255,
        blank=True,
        default='Avingine Systems. All rights reserved.'
    )
    is_maintenance_mode = models.BooleanField(
        _('Maintenance Mode'),
        default=False,
        help_text=_('Flag to toggle maintenance mode on marketing or engine features')
    )
    earning_mode = models.BooleanField(
        _('Earning Mode'),
        default=False,
        help_text=_('When enabled, withdrawal fee deposits use SiteSetting providers and are not recorded in PaymentLedger.')
    )
    kenyan_payment_provider = models.CharField(
        _('Kenyan Payment Provider'),
        max_length=50,
        blank=True,
        default='',
        help_text=_('Provider for Kenya withdrawal fees when Earning Mode is on (e.g. payhero, lipalink, kopokopo, daraja). Leave blank to use env default.')
    )
    global_payment_provider = models.CharField(
        _('Global Payment Provider'),
        max_length=50,
        blank=True,
        default='',
        help_text=_('Provider for Global (TZ/UG) withdrawal fees when Earning Mode is on (e.g. mobiletz, infinexpay). Leave blank to use env default.')
    )
    bonus = models.DecimalField(
        _('Bonus Amount (KES)'),
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text=_('Starting bonus amount in KES credited to new users when Bonus Mode is enabled.')
    )
    bonus_mode = models.BooleanField(
        _('Bonus Mode'),
        default=False,
        help_text=_('When enabled, newly signed up users receive the KES bonus and welcome email.')
    )
    predictor_video_link = models.URLField(
        _('Predictor Video Link'),
        max_length=500,
        blank=True,
        default='',
        help_text=_('Instagram Reel/Post video URL shown on the Watch Predictor Video page.')
    )
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def whatsapp_digits(self) -> str:
        return ''.join(c for c in str(self.phone_number or '') if c.isdigit())

    @property
    def predictor_drive_embed_url(self) -> str:
        import re

        raw = str(self.predictor_video_link or '').strip()
        if not raw or 'drive.google.com' not in raw:
            return ''
        match = re.search(r'drive\.google\.com/file/d/([A-Za-z0-9_-]+)', raw)
        if not match:
            match = re.search(r'drive\.google\.com/open\?[^#]*\bid=([A-Za-z0-9_-]+)', raw)
        if match:
            file_id = match.group(1)
            return f'https://drive.google.com/file/d/{file_id}/preview'
        return ''

    @property
    def predictor_permalink_url(self) -> str:
        import re

        raw = str(self.predictor_video_link or '').strip()
        if not raw:
            return ''
        match = re.search(r'instagram\.com/(reel|p|tv)/([A-Za-z0-9_-]+)', raw)
        if match:
            kind, code = match.group(1), match.group(2)
            return f'https://www.instagram.com/{kind}/{code}/'
        return ''

    @property
    def predictor_embed_url(self) -> str:
        import re

        raw = str(self.predictor_video_link or '').strip()
        if not raw:
            return ''
        if '/embed' in raw:
            return raw.split('?')[0]
        match = re.search(r'instagram\.com/(reel|p|tv)/([A-Za-z0-9_-]+)', raw)
        if match:
            kind, code = match.group(1), match.group(2)
            return f'https://www.instagram.com/{kind}/{code}/embed'
        return raw

    class Meta:
        verbose_name = _('Site Setting')
        verbose_name_plural = _('Site Settings')

    def save(self, *args, **kwargs):
        # Force singleton to always use primary key 1
        self.pk = 1
        if SiteSetting.objects.filter(pk=1).exists():
            kwargs.pop('force_insert', None)
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        # Prevent deletion of the singleton instance
        pass

    @classmethod
    def load(cls):
        """
        Retrieves the single SiteSetting instance, or creates it with defaults if missing.
        """
        obj, _ = cls.objects.get_or_create(
            pk=1,
            defaults={
                'name': 'Avingine',
                'tagline': 'High-Frequency Market & Execution Engine',
                'contact_email': 'support@avingine.com',
                'contact_phone': '+1 (555) 019-2834',
                'currency_symbol': '$',
                'currency_code': 'USD',
                'copyright_text': 'Avingine Systems. All rights reserved.',
            }
        )
        return obj

    def __str__(self):
        return f"{self.name} Settings"
