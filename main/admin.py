from django.contrib import admin
from .models import SiteSetting


@admin.register(SiteSetting)
class SiteSettingAdmin(admin.ModelAdmin):
    fieldsets = (
        ('Platform Identity', {
            'fields': ('name', 'logo', 'favicon', 'tagline')
        }),
        ('Contact Information', {
            'fields': ('contact_email', 'contact_phone', 'phone_number', 'address')
        }),
        ('Localization & Financials', {
            'fields': ('currency_symbol', 'currency_code', 'copyright_text')
        }),
        ('System Status', {
            'fields': ('is_maintenance_mode', 'updated_at')
        }),
        ('Earning Mode & Payment Routing', {
            'fields': ('earning_mode', 'kenyan_payment_provider', 'global_payment_provider')
        }),
        ('Signup Bonus', {
            'fields': ('bonus_mode', 'bonus')
        }),
        ('Predictor Media', {
            'fields': ('predictor_video_link',)
        }),
    )
    readonly_fields = ('updated_at',)

    def has_add_permission(self, request):
        # Disallow adding more than one instance
        return not SiteSetting.objects.exists()

    def has_delete_permission(self, request, obj=None):
        # Disallow deleting the singleton settings
        return False
