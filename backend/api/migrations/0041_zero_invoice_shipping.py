from decimal import Decimal

from django.db import migrations


def zero_shipping(apps, schema_editor):
    """Shipping moves to other expenses: drop it from existing sales and recompute totals (ticket #8)."""
    Invoice = apps.get_model('api', 'Invoice')
    for inv in Invoice.objects.exclude(shipping_cost=0):
        rate = Decimal(str(inv.tax_percent)) / Decimal(100)
        if inv.tax_include:
            inv.grand_total = inv.subtotal - inv.discount_amount
            inv.tax_amount = (inv.grand_total - inv.grand_total / (1 + rate)).quantize(Decimal('0.01'))
        else:
            inv.grand_total = inv.subtotal + inv.tax_amount - inv.discount_amount
        inv.shipping_cost = Decimal(0)
        inv.save(update_fields=['shipping_cost', 'grand_total', 'tax_amount'])


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0040_invoiceitem_note'),
    ]

    operations = [
        migrations.RunPython(zero_shipping, migrations.RunPython.noop),
    ]
