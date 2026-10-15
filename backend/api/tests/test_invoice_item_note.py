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
