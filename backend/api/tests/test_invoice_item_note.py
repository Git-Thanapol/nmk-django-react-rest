import io

import openpyxl
import pytest

from api.forms import InvoiceItemForm

from .factories import InvoiceFactory, InvoiceItemFactory


def _item_lines(auth_client, invoice):
    ws = openpyxl.load_workbook(io.BytesIO(auth_client.get(f'/invoice/{invoice.pk}/excel/').content)).worksheets[0]
    return [(r[0].value, r[2].value) for r in ws.iter_rows() if r[2].value not in (None, 'รายการ')]


@pytest.mark.django_db
class TestInvoiceItemNote:
    def test_note_row_printed_under_item(self, auth_client):
        inv = InvoiceFactory()
        a = InvoiceItemFactory(invoice=inv, note='Color Pink')
        b = InvoiceItemFactory(invoice=inv)  # blank note -> no sub-row
        lines = _item_lines(auth_client, inv)
        names = [n for _, n in lines]
        i = names.index(a.product.name)
        assert names[i + 1] == 'Color Pink' and lines[i + 1][0] is None
        assert names[i + 2] == b.product.name and lines[i + 2][0] == 2

    def test_form_has_note_field(self, auth_client):
        assert 'note' in InvoiceItemForm().fields
        html = auth_client.get('/invoices/').content.decode()
        assert 'item-note' in html and 'empty-note-template' in html

    def test_note_is_saved_from_form(self):
        item = InvoiceItemFactory()
        form = InvoiceItemForm({'product': item.product_id, 'quantity': 1, 'unit_price': '10', 'note': 'สีชมพู'}, instance=item)
        assert form.is_valid(), form.errors
        assert form.save().note == 'สีชมพู'


@pytest.mark.django_db
class TestInvoicePdfLayout:
    def _html(self, auth_client, inv, abbr=False):
        from unittest import mock
        with mock.patch('api.views.weasyprint.HTML') as html:
            html.return_value.write_pdf.return_value = b'%PDF'
            auth_client.get(f'/invoice/{inv.pk}/pdf/' + ('?abbr=1' if abbr else ''))
            return html.call_args.kwargs['string']

    def test_note_row_and_fixed_lines(self, auth_client):
        from api.views import INVOICE_PDF_ITEM_LINES
        inv = InvoiceFactory(notes=None)
        InvoiceItemFactory(invoice=inv, note='Color Pink')
        InvoiceItemFactory(invoice=inv)
        html = self._html(auth_client, inv)
        assert 'Color Pink' in html
        body = html.split('<tbody>')[1].split('</tbody>')[0]
        assert body.count('<tr') == INVOICE_PDF_ITEM_LINES
        assert 'หมายเหตุ: None' not in html and 'ค่าขนส่ง' not in html
        assert 'โปรดแจ้งภายใน 7 วัน' in html and 'คูปองและอื่นๆ' in html

    def test_abbreviated_title(self, auth_client):
        inv = InvoiceFactory()
        InvoiceItemFactory(invoice=inv)
        assert 'doc-title abbr">ใบเสร็จรับเงิน / ใบกำกับภาษีอย่างย่อ' in self._html(auth_client, inv, abbr=True)


@pytest.mark.django_db
def test_invoice_form_has_no_shipping(auth_client):
    from api.forms import InvoiceForm
    assert 'shipping_cost' not in InvoiceForm().fields
    assert 'id_shipping_cost' not in auth_client.get('/invoices/').content.decode()


@pytest.mark.django_db
def test_migration_zeroes_shipping():
    import importlib
    from decimal import Decimal
    from django.apps import apps
    mig = importlib.import_module('api.migrations.0041_zero_invoice_shipping')
    inv = InvoiceFactory()
    InvoiceItemFactory(invoice=inv, quantity=1, unit_price=Decimal('5150'))
    type(inv).objects.filter(pk=inv.pk).update(shipping_cost=Decimal('270'), grand_total=Decimal('5420'))
    mig.zero_shipping(apps, None)
    inv.refresh_from_db()
    assert inv.shipping_cost == 0 and inv.grand_total == Decimal('5150.00')
    assert inv.tax_amount == Decimal('336.92')
