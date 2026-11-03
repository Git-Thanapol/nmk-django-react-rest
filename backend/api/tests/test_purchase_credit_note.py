import datetime
from decimal import Decimal

import openpyxl
import pytest

from api.models import PurchaseCreditNote, PurchaseItem
from api.utils_reports import generate_purchase_tax_report
from api.utils_stock_report import generate_stock_report

from .factories import ProductFactory, PurchaseItemFactory, PurchaseOrderFactory


@pytest.fixture
def batch(company):
    """PAID PO, VAT-inclusive: 10 units at 1,070."""
    po = PurchaseOrderFactory(company=company, vendor_invoice_number='INV-001',
                              order_date=datetime.date(2026, 10, 1))
    return PurchaseItemFactory(purchase_order=po, product=ProductFactory(company=company),
                               quantity=10, unit_cost=Decimal('1070.00'))


def _post(batch, qty, number='CN-001', **extra):
    data = {
        'purchase_order': batch.purchase_order_id, 'credit_note_number': number,
        'issue_date': '2026-10-10', 'reason': 'คืนสินค้าชำรุด',
        'tax_sequence_number': '', 'tax_sender_date': '', 'notes': '',
        f'qty_{batch.pk}': str(qty), f'price_{batch.pk}': '1070.00',
    }
    data.update(extra)
    return data


@pytest.mark.django_db
class TestCreate:
    def test_creates_note_and_cuts_stock(self, auth_client, batch):
        resp = auth_client.post('/purchases/credit-notes/new/', _post(batch, 2))

        cn = PurchaseCreditNote.objects.get()
        assert resp.status_code == 302
        assert cn.company == batch.purchase_order.company
        assert cn.total_amount == Decimal('2140.00')
        assert cn.tax_amount == Decimal('140.00')
        assert cn.pre_vat_amount == Decimal('2000.00')
        batch.refresh_from_db()
        assert batch.remaining_quantity == 8
        assert batch.product.current_stock == 8

    def test_cannot_return_more_than_remaining(self, auth_client, batch):
        PurchaseItem.objects.filter(pk=batch.pk).update(remaining_quantity=1)  # 9 already sold
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 2))
        assert not PurchaseCreditNote.objects.exists()

    def test_credit_cannot_exceed_bill_total(self, auth_client, batch):
        po = batch.purchase_order
        po.discount_amount = Decimal('10000')  # bill 10,700 - 10,000 = 700
        po.save()
        po.calculate_totals()
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 1))
        assert not PurchaseCreditNote.objects.exists()
        batch.refresh_from_db()
        assert batch.remaining_quantity == 10

    def test_duplicate_number_rejected(self, auth_client, batch):
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 1))
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 1))
        assert PurchaseCreditNote.objects.count() == 1

    def test_requires_a_line(self, auth_client, batch):
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 0))
        assert not PurchaseCreditNote.objects.exists()

    def test_vat_exclusive_po(self, auth_client, batch):
        batch.purchase_order.tax_include = False
        batch.purchase_order.save()
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 1))
        cn = PurchaseCreditNote.objects.get()
        assert cn.pre_vat_amount == Decimal('1070.00')
        assert cn.total_amount == Decimal('1144.90')

    def test_form_pages_render(self, auth_client, batch):
        assert auth_client.get('/purchases/credit-notes/new/').status_code == 200
        html = auth_client.get(f'/purchases/credit-notes/new/?po={batch.purchase_order_id}').content.decode()
        assert f'name="qty_{batch.pk}"' in html


@pytest.mark.django_db
class TestCancelAndPdf:
    def _note(self, auth_client, batch):
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 3))
        return PurchaseCreditNote.objects.get()

    def test_cancel_restores_stock(self, auth_client, batch):
        cn = self._note(auth_client, batch)
        auth_client.post(f'/purchases/credit-notes/{cn.pk}/', {'action': 'cancel', 'cancel_reason': 'ผิด'})

        cn.refresh_from_db()
        batch.refresh_from_db()
        assert cn.status == 'CANCELLED'
        assert '-Cancelled-' in cn.credit_note_number
        assert batch.remaining_quantity == 10
        assert batch.product.current_stock == 10

    def test_po_cancel_blocked_while_note_issued(self, auth_client, batch):
        self._note(auth_client, batch)
        po = batch.purchase_order
        auth_client.post(f'/purchases/edit/{po.pk}/', {
            'po_number': po.po_number, 'vendor': po.vendor_id, 'order_date': '2026-10-01',
            'purchase_type': 'Cash', 'company': po.company_id, 'tax_include': 'on', 'tax_percent': '7',
            'discount_amount': '0', 'status': 'CANCELLED',
            'purchase_items-TOTAL_FORMS': '0', 'purchase_items-INITIAL_FORMS': '0',
            'purchase_items-MIN_NUM_FORMS': '0', 'purchase_items-MAX_NUM_FORMS': '1000',
        })
        po.refresh_from_db()
        assert po.status == 'PAID'

    def test_pdf_and_pages(self, auth_client, batch):
        cn = self._note(auth_client, batch)
        resp = auth_client.get(f'/purchases/credit-notes/{cn.pk}/pdf/')
        assert resp.status_code == 200 and resp['Content-Type'] == 'application/pdf'
        assert auth_client.get('/purchases/credit-notes/').status_code == 200
        assert 'CN-001' in auth_client.get(f'/purchases/credit-notes/{cn.pk}/').content.decode()


def _sheet(response):
    import io
    return openpyxl.load_workbook(io.BytesIO(response.content)).active


@pytest.mark.django_db
class TestReports:
    def test_purchase_tax_report_subtracts_note(self, auth_client, batch):
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 2))
        resp = auth_client.post('/reports/', {
            'report_type': 'purchase_tax', 'company': batch.purchase_order.company_id,
            'start_date': '2026-10-01', 'end_date': '2026-10-31', 'report_basis': 'create_date',
        })
        ws = _sheet(resp)
        assert ws['C8'].value == 'CN-001'  # number only, no "(ลดหนี้)" suffix (ticket #29)
        assert ws['H8'].value == Decimal('-2000.00') or ws['H8'].value == -2000
        assert ws['I8'].value == -140
        assert ws['I9'].value == pytest.approx(float(batch.purchase_order.tax_amount) - 140)

    def test_tax_sender_basis_uses_note_date(self, company, batch):
        from api.views import _credit_notes_for_report
        cn = PurchaseCreditNote.objects.create(
            company=company, purchase_order=batch.purchase_order, credit_note_number='CN-9',
            issue_date=datetime.date(2026, 10, 5), reason='x', created_by=batch.purchase_order.created_by,
            tax_sender_date=datetime.date(2026, 11, 15))
        nov = _credit_notes_for_report({'company': company}, datetime.date(2026, 11, 1), datetime.date(2026, 11, 30), 'tax_sender_date')
        oct_ = _credit_notes_for_report({'company': company}, datetime.date(2026, 10, 1), datetime.date(2026, 10, 31), 'tax_sender_date')
        assert list(nov) == [cn] and not oct_.exists()

    def test_stock_report_shows_return(self, auth_client, company, batch):
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 2))
        ws = _sheet(generate_stock_report(company, datetime.date(2026, 10, 1), datetime.date(2026, 10, 31)))
        rows = [[c.value for c in r] for r in ws.iter_rows(min_row=7)]
        cn_row = next(r for r in rows if r[1] == 'CN')
        assert cn_row[3] == -2 and cn_row[9] == 8


@pytest.mark.django_db
class TestPurchaseTaxPdf:
    def _rows(self, company, n):
        from .factories import VendorFactory
        branch = VendorFactory(company=company, name='Power Buy สาขา 55', tax_id='0105539004352', branch_number='00055')
        for i in range(n):
            po = PurchaseOrderFactory(company=company, vendor=branch,
                                      vendor_invoice_number=f'INV-{i:04d}', order_date=datetime.date(2026, 10, 1 + i % 28))
            PurchaseItemFactory(purchase_order=po, product=ProductFactory(company=company), quantity=1, unit_cost=Decimal('1070.00'))

    def test_excel_uses_pre_vat_vendor_number_and_branch(self, auth_client, company):
        self._rows(company, 1)
        resp = auth_client.post('/reports/', {
            'report_type': 'purchase_tax', 'company': company.pk,
            'start_date': '2026-10-01', 'end_date': '2026-10-31', 'report_basis': 'create_date',
        })
        ws = _sheet(resp)
        assert ws['C7'].value == 'INV-0000'
        assert ws['H7'].value == 1000 and ws['I7'].value == 70
        assert ws['F7'].value in (None, '') and ws['G7'].value == '00055'
        assert company.tax_id in ws['H3'].value if company.tax_id else True

    def test_pdf_paginates(self, auth_client, company):
        self._rows(company, 60)
        resp = auth_client.post('/reports/', {
            'report_type': 'purchase_tax', 'company': company.pk, 'format': 'pdf',
            'start_date': '2026-10-01', 'end_date': '2026-10-31', 'report_basis': 'create_date',
        })
        assert resp.status_code == 200 and resp['Content-Type'] == 'application/pdf'
        import os
        out = os.environ.get('PDF_OUT')
        if out:
            open(out, 'wb').write(resp.content)


def test_parse_branch():
    from api.utils_purchase_pdf import parse_branch
    assert parse_branch('สำนักงานใหญ่') == ''
    assert parse_branch('00000') == ''
    assert parse_branch('สาขาที่ 00055') == '00055'
    assert parse_branch('31') == '00031'
    assert parse_branch(None) == ''


@pytest.mark.django_db
def test_pdf_import_vendor_per_branch(company):
    from api.utils_purchase_pdf import find_or_create_vendor
    from .factories import VendorFactory
    hq = VendorFactory(company=company, name='Power Buy', tax_id='0105539004352')
    assert find_or_create_vendor(company, 'Power Buy', '0105539004352', '') == hq
    br = find_or_create_vendor(company, 'Power Buy สาขา 55', '0105539004352', '00055')
    assert br != hq and br.branch_number == '00055'
    assert find_or_create_vendor(company, 'x', '0105539004352', '00055') == br


@pytest.mark.django_db
class TestCreditNoteAttachmentsAndLayout:
    def test_attach_on_create_upload_and_delete(self, auth_client, batch, settings, tmp_path):
        from django.core.files.uploadedfile import SimpleUploadedFile
        settings.MEDIA_ROOT = str(tmp_path)
        data = _post(batch, 1)
        data['attachments'] = SimpleUploadedFile('vendor_cn.pdf', b'%PDF-1.4 x', content_type='application/pdf')
        auth_client.post('/purchases/credit-notes/new/', data)
        cn = PurchaseCreditNote.objects.get()
        assert cn.attachments.count() == 1

        auth_client.post(f'/purchases/credit-notes/{cn.pk}/', {
            'action': 'upload', 'attachments': SimpleUploadedFile('scan.jpg', b'jpg', content_type='image/jpeg')})
        assert cn.attachments.count() == 2
        assert 'scan' in auth_client.get(f'/purchases/credit-notes/{cn.pk}/').content.decode()

        att = cn.attachments.first()
        auth_client.post(f'/purchases/credit-notes/{cn.pk}/', {'action': 'delete_attachment', 'attachment_id': att.pk})
        assert cn.attachments.count() == 1

    def test_pdf_uses_sales_credit_note_layout(self, auth_client, batch):
        from unittest import mock
        auth_client.post('/purchases/credit-notes/new/', _post(batch, 1))
        cn = PurchaseCreditNote.objects.get()
        with mock.patch('api.views.render_to_string', return_value='<p></p>') as rts:
            auth_client.get(f'/purchases/credit-notes/{cn.pk}/pdf/')
        template, ctx = rts.call_args[0]
        assert template == 'pdf/invoice_print.html'
        assert ctx['sig_labels'][0] == 'ผู้ส่งคืนสินค้า'
        assert ctx['info_rows'][2] == ('ตามใบกำกับเลขที่', 'INV-001')
        assert ctx['party_rows'][1][0] == ('นามลูกค้า', batch.purchase_order.vendor.name)
        assert ctx['party_rows'][3][0][1] == 'คืนสินค้าชำรุด'
