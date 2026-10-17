from django.db import migrations

# Order and names as on the customer form
CHANNELS = [
    ('TIKTOK_NAMKANG', 'TIKTOK NAMKANG'),
    ('TIKTOK_SIM1', 'TIKTOK SIM1'),
    ('TIKTOK_SIM2', 'TIKTOK SIM2'),
    ('LAZADA_NAMKANG', 'LAZADA NAMKANG'),
    ('LAZADA_SIM', 'LAZADA SIM'),
    ('SHOPEE_WAVE', 'SHOPEE WAVE'),
    ('SHOPEE_NAMKANG', 'SHOPEE NAMKANG'),
    ('LINE', 'LINE'),
    ('STOREFRONT', 'หน้าร้าน'),
    ('OTHER', 'อื่นๆ'),
]

STAFF_GROUP = 'Admin Staff'


def seed(apps, schema_editor):
    SellingChannel = apps.get_model('api', 'SellingChannel')
    for i, (code, name) in enumerate(CHANNELS, start=1):
        SellingChannel.objects.update_or_create(code=code, defaults={'name': name, 'sort_order': i, 'is_active': True})
    apps.get_model('auth', 'Group').objects.get_or_create(name=STAFF_GROUP)


def unseed(apps, schema_editor):
    apps.get_model('api', 'SellingChannel').objects.filter(
        code__in=[c for c, _ in CHANNELS], tax_requests__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('api', '0044_tax_invoice_requests'),
        ('auth', '0012_alter_user_first_name_max_length'),
    ]
    operations = [migrations.RunPython(seed, unseed)]
