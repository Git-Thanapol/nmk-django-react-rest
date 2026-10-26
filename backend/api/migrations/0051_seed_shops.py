from django.db import migrations

ADDRESS = '444 อาคารเอ็มบีเค เซ็นเตอร์ ชั้น 4 โซนกลาง ถนนพญาไท แขวงวังใหม่ เขตปทุมวัน กรุงเทพ 10330'
PHONE = '083-555-7975'
SHOPS = [
    ('namkang', 'Namkangmobile', 'namkangmobile@gmail.com', 'โทร 09-224-55555 | LINE @namkang | Facebook Namkang.mobile'),
    ('sim1', 'SimMobile', 'simmobilebkk1@gmail.com', ''),
    ('sim2', 'SimMobile2', 'simmobilembk@gmail.com', ''),
    ('select', 'Namkangselect', 'namkangtwondhand@gmail.com', ''),
]
TERMS = (
    '1. รับประกันสินค้าตามเงื่อนไขของศูนย์ผู้ผลิต นับจากวันที่ซื้อ/เปิดใช้งาน\n'
    '2. การรับประกันไม่ครอบคลุมความเสียหายจากการตกหล่น กระแทก แตกหัก โดนน้ำ หรือการใช้งานผิดวิธี\n'
    '3. กรุณาเก็บใบเสร็จนี้ไว้เป็นหลักฐานในการรับบริการ'
)


def seed(apps, schema_editor):
    Shop = apps.get_model('api', 'Shop')
    for i, (code, name, email, footer) in enumerate(SHOPS):
        Shop.objects.get_or_create(code=code, defaults={
            'name': name, 'address': ADDRESS, 'phone': PHONE, 'email': email,
            'warranty_terms': TERMS, 'warranty_footer': footer or f'โทร {PHONE} | E-mail {email}',
            'sort_order': i,
        })


class Migration(migrations.Migration):
    dependencies = [('api', '0050_shop_documents')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
