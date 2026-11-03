"""Sales document chain (ticket #9): quotation → … → receipt, deposits, sales credit notes, sales tax report."""
import datetime
import io
from decimal import Decimal

import openpyxl
import pytest

from api.models import Invoice, InvoiceItem, PurchaseItem, SalesCreditNote

from .factories import ProductFactory, PurchaseItemFactory, PurchaseOrderFactory, VendorFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def batch(company):
    po = PurchaseOrderFactory(company=company, order_date=datetime.date(2026, 10, 1))
    return PurchaseItemFactory(purchase_order=po, product=ProductFactory(company=company, sku='AP4'),
                               quantity=10, unit_cost=Decimal('3000.00'))


def _doc(company, doc_type, number, rows, **extra):
    data = {
        'doc_type': doc_type, 'invoice_number': number, 'company': company.pk, 'status': 'UNPRINTED',
        'tax_include': 'on', 'tax_percent': '7.00', 'invoice_date': '2026-10-16',
        'invoice_items-TOTAL_FORMS': str(len(rows)), 'invoice_items-INITIAL_FORMS': '0',
        'invoice_items-MIN_NUM_FORMS': '0', 'invoice_items-MAX_NUM_FORMS': '1000',
    }
    for i, r in enumerate(rows):
        p = f'invoice_items-{i}'
        data[f'{p}-product'] = str(r['product'].pk) if r.get('product') else ''
        data[f'{p}-purchase_item'] = ''
        data[f'{p}-sku'] = r.get('sku', '')
        data[f'{p}-item_name'] = r.get('item_name', '')
        data[f'{p}-quantity'] = str(r.get('quantity', 1))
        data[f'{p}-unit_price'] = str(r['unit_price'])
        data[f'{p}-note'] = ''
        data[f'{p}-deposit_invoice'] = str(r['deposit'].pk) if r.get('deposit') else ''
    data.update(extra)
    return data


def _ap4(batch, qty=3):
    return {'product': batch.product, 'quantity': qty, 'unit_price': '3800.00'}


def _stock(batch):
    batch.refresh_from_db()
    return batch.remaining_quantity


class TestChain:
    def test_quotation_cuts_stock_and_conversion_moves_it(self, auth_client, company, batch):
        auth_client.post('/invoices/', _doc(company, 'QUOTATION', 'SO001', [_ap4(batch)]))
        quote = Invoice.objects.get(doc_type='QUOTATION')
        assert _stock(batch) == 7 and batch.product.current_stock == 7

        page = auth_client.get(f'/invoices/?from={quote.pk}&type=RECEIPT').content.decode()
        assert 'value="3800.00"' in page and f'name="source_id" value="{quote.pk}"' in page

        resp = auth_client.post('/invoices/', _doc(company, 'RECEIPT', 'IV001', [_ap4(batch)], source_id=quote.pk))
        assert resp.status_code == 302
        quote.refresh_from_db()
        receipt = Invoice.objects.get(doc_type='RECEIPT')
        assert quote.status == 'CONVERTED' and receipt.source == quote
        # Cut once for the whole sale
        assert _stock(batch) == 7 and batch.product.current_stock == 7

    def test_conversion_when_quotation_holds_the_whole_batch(self, auth_client, company, batch):
        """QT1.SMN.691027: the quotation took the batch's last units, so the conversion page (which posts the
        same batch) must not be refused for 'not enough stock' — the sale already owns those units."""
        auth_client.post('/invoices/', _doc(company, 'QUOTATION', 'SO001', [_ap4(batch, qty=10)]))
        quote = Invoice.objects.get(doc_type='QUOTATION')
        assert _stock(batch) == 0
        data = _doc(company, 'BILLING', 'BL001', [_ap4(batch, qty=10)], source_id=quote.pk)
        data['invoice_items-0-purchase_item'] = str(batch.pk)      # prefilled by the conversion page
        resp = auth_client.post('/invoices/', data)
        assert resp.status_code == 302, resp.context['formset'].errors
        quote.refresh_from_db()
        billing = Invoice.objects.get(doc_type='BILLING')
        assert quote.status == 'CONVERTED' and billing.source == quote
        assert _stock(batch) == 0 and billing.invoice_items.get().purchase_item == batch

    def test_conversion_with_auto_batch_when_quotation_holds_the_whole_batch(self, auth_client, company, batch):
        auth_client.post('/invoices/', _doc(company, 'QUOTATION', 'SO001', [_ap4(batch, qty=10)]))
        quote = Invoice.objects.get(doc_type='QUOTATION')
        resp = auth_client.post('/invoices/', _doc(company, 'BILLING', 'BL001', [_ap4(batch, qty=10)], source_id=quote.pk))
        assert resp.status_code == 302
        assert Invoice.objects.get(doc_type='BILLING').invoice_items.get().purchase_item == batch and _stock(batch) == 0

    def test_converted_document_is_locked(self, auth_client, company, batch):
        auth_client.post('/invoices/', _doc(company, 'QUOTATION', 'SO001', [_ap4(batch)]))
        quote = Invoice.objects.get()
        auth_client.post('/invoices/', _doc(company, 'BILLING', 'BL001', [_ap4(batch)], source_id=quote.pk))
        # A second conversion of the same quotation is refused
        auth_client.post('/invoices/', _doc(company, 'DELIVERY', 'DL001', [_ap4(batch)], source_id=quote.pk))
        assert not Invoice.objects.filter(doc_type='DELIVERY').exists()
        assert _stock(batch) == 7

    def test_cancel_quotation_returns_stock(self, auth_client, company, batch):
        auth_client.post('/invoices/', _doc(company, 'QUOTATION', 'SO001', [_ap4(batch)]))
        quote = Invoice.objects.get()
        item = quote.invoice_items.get()
        data = _doc(company, 'QUOTATION', 'SO001', [], status='CANCELLED')
        data.update({'invoice_items-TOTAL_FORMS': '1', 'invoice_items-INITIAL_FORMS': '1',
                     'invoice_items-0-id': item.pk, 'invoice_items-0-product': batch.product.pk,
                     'invoice_items-0-purchase_item': batch.pk, 'invoice_items-0-quantity': '3',
                     'invoice_items-0-unit_price': '3800.00'})
        auth_client.post(f'/invoices/edit/{quote.pk}/', data)
        quote.refresh_from_db()
        assert quote.status == 'CANCELLED'
        assert _stock(batch) == 10 and batch.product.current_stock == 10

    def test_same_number_allowed_across_types_not_within(self, auth_client, company):
        dep = {'sku': 'DPS1', 'item_name': 'เงินมัดจำ', 'unit_price': '5000.00'}
        auth_client.post('/invoices/', _doc(company, 'DEPOSIT', '691016-002', [dep]))
        auth_client.post('/invoices/', _doc(company, 'DEPOSIT', '691016-002', [dep]))
        auth_client.post('/invoices/', _doc(company, 'RECEIPT', '691016-002', [dep]))
        assert Invoice.objects.filter(doc_type='DEPOSIT').count() == 1
        assert Invoice.objects.filter(doc_type='RECEIPT').count() == 1


class TestDeposit:
    """Client's example 691016-002: deposit 5,000 then receipt AP4 ×3 = 11,400 less deposit."""

    def _flow(self, auth_client, company, batch):
        auth_client.post('/invoices/', _doc(company, 'QUOTATION', 'SO001', [_ap4(batch)]))
        quote = Invoice.objects.get()
        auth_client.post('/invoices/', _doc(company, 'DEPOSIT', '691016-002',
                                            [{'sku': 'DPS1', 'item_name': 'เงินมัดจำ', 'unit_price': '5000.00'}],
                                            source_id=quote.pk))
        deposit = Invoice.objects.get(doc_type='DEPOSIT')
        return quote, deposit

    def test_amounts_match_client_example(self, auth_client, company, batch):
        quote, deposit = self._flow(auth_client, company, batch)
        assert deposit.grand_total == Decimal('5000.00') and deposit.tax_amount == Decimal('327.10')
        quote.refresh_from_db()
        assert quote.status == 'UNPRINTED'  # deposit carries no stock; the quotation keeps it
        assert _stock(batch) == 7

        # Converting the deposit pre-fills the products and the deduction line
        page = auth_client.get(f'/invoices/?from={deposit.pk}&type=RECEIPT').content.decode()
        assert 'หักเงินมัดจำ ตามใบ 691016-002' in page and 'value="-5000.00"' in page

        rows = [_ap4(batch), {'sku': 'DPS1', 'item_name': 'หักเงินมัดจำ', 'unit_price': '-5000.00', 'deposit': deposit}]
        resp = auth_client.post('/invoices/', _doc(company, 'RECEIPT', '691016-002', rows, source_id=deposit.pk))
        assert resp.status_code == 302
        receipt = Invoice.objects.get(doc_type='RECEIPT')
        assert receipt.grand_total == Decimal('6400.00') and receipt.tax_amount == Decimal('418.69')
        quote.refresh_from_db()
        assert quote.status == 'CONVERTED' and _stock(batch) == 7

        Invoice.objects.filter(doc_type__in=['DEPOSIT', 'RECEIPT']).update(status='BILLED')
        ws = _report(auth_client, company, 'sales_tax')
        rows = [(ws[f'C{r}'].value, ws[f'H{r}'].value, ws[f'I{r}'].value) for r in (7, 8)]
        assert sorted(rows) == sorted([('691016-002', 4672.9, 327.1), ('691016-002', 5981.31, 418.69)])
        assert ws['H9'].value == pytest.approx(10654.21) and ws['I9'].value == pytest.approx(745.79)

    def test_deposit_cannot_be_deducted_twice(self, auth_client, company, batch):
        _, deposit = self._flow(auth_client, company, batch)
        line = {'sku': 'DPS1', 'item_name': 'หักเงินมัดจำ', 'unit_price': '-5000.00', 'deposit': deposit}
        auth_client.post('/invoices/', _doc(company, 'RECEIPT', 'R1', [line]))
        auth_client.post('/invoices/', _doc(company, 'RECEIPT', 'R2', [line]))
        assert InvoiceItem.objects.filter(deposit_invoice=deposit).count() == 1

    def test_deduction_cannot_exceed_deposit(self, auth_client, company, batch):
        _, deposit = self._flow(auth_client, company, batch)
        line = {'sku': 'DPS1', 'item_name': 'หักเงินมัดจำ', 'unit_price': '-6000.00', 'deposit': deposit}
        auth_client.post('/invoices/', _doc(company, 'RECEIPT', 'R1', [line]))
        assert not Invoice.objects.filter(doc_type='RECEIPT').exists()

    def test_deposit_document_takes_no_products(self, auth_client, company, batch):
        auth_client.post('/invoices/', _doc(company, 'DEPOSIT', 'D1', [_ap4(batch)]))
        assert not Invoice.objects.exists() and _stock(batch) == 10


def _report(auth_client, company, report_type):
    resp = auth_client.post('/reports/', {
        'report_type': report_type, 'company': company.pk,
        'start_date': '2026-10-01', 'end_date': '2026-10-31', 'report_basis': 'create_date',
    })
    return openpyxl.load_workbook(io.BytesIO(resp.content)).active


class TestSalesTaxReport:
    def test_only_tax_documents_are_reported(self, auth_client, company, batch):
        """Ticket #28: only full tax invoices (deposit / receipt) and credit notes; quotations, billing notes,
        delivery notes and abbreviated receipts stay out."""
        for t, n in [('QUOTATION', 'Q1'), ('BILLING', 'B1'), ('DELIVERY', 'D1'), ('ABBREVIATED', 'A1'), ('RECEIPT', 'R1')]:
            auth_client.post('/invoices/', _doc(company, t, n, [_ap4(batch, 1)]))
        Invoice.objects.update(status='BILLED')
        ws = _report(auth_client, company, 'sales_tax')
        assert ws['C7'].value == 'R1' and ws['C8'].value is None


class TestSalesCreditNote:
    def _receipt(self, auth_client, company, batch):
        auth_client.post('/invoices/', _doc(company, 'RECEIPT', 'IV001', [_ap4(batch)]))
        return Invoice.objects.get()

    def _post(self, inv, qty, number='RT1-691012'):
        item = inv.invoice_items.get()
        return {'invoice': inv.pk, 'credit_note_number': number, 'issue_date': '2026-10-20',
                'reason': 'สินค้าชำรุด', 'saleperson': '', 'tax_sequence_number': '', 'tax_sender_date': '',
                'notes': '', f'qty_{item.pk}': str(qty), f'price_{item.pk}': '3800.00'}

    def test_return_adds_stock_and_shows_negative_in_report(self, auth_client, company, batch):
        inv = self._receipt(auth_client, company, batch)
        resp = auth_client.post('/invoices/credit-notes/new/', self._post(inv, 1))
        cn = SalesCreditNote.objects.get()
        assert resp.status_code == 302
        assert cn.total_amount == Decimal('3800.00') and cn.tax_amount == Decimal('248.60')
        assert _stock(batch) == 8 and batch.product.current_stock == 8

        Invoice.objects.update(status='BILLED')
        ws = _report(auth_client, company, 'sales_tax')
        assert ws['C8'].value == 'RT1-691012'  # number only, no "(ลดหนี้)" suffix (ticket #29)
        assert ws['H8'].value == pytest.approx(-3551.40) and ws['I8'].value == pytest.approx(-248.60)

    def test_cannot_return_more_than_sold(self, auth_client, company, batch):
        inv = self._receipt(auth_client, company, batch)
        auth_client.post('/invoices/credit-notes/new/', self._post(inv, 4))
        assert not SalesCreditNote.objects.exists()

    def test_cancel_takes_stock_back_out(self, auth_client, company, batch):
        inv = self._receipt(auth_client, company, batch)
        auth_client.post('/invoices/credit-notes/new/', self._post(inv, 2))
        cn = SalesCreditNote.objects.get()
        auth_client.post(f'/invoices/credit-notes/{cn.pk}/', {'action': 'cancel', 'cancel_reason': 'x'})
        cn.refresh_from_db()
        assert cn.status == 'CANCELLED' and _stock(batch) == 7

    def test_invoice_with_credit_note_cannot_be_cancelled(self, auth_client, company, batch):
        inv = self._receipt(auth_client, company, batch)
        auth_client.post('/invoices/credit-notes/new/', self._post(inv, 1))
        data = _doc(company, 'RECEIPT', 'IV001', [], status='CANCELLED')
        auth_client.post(f'/invoices/edit/{inv.pk}/', data)
        inv.refresh_from_db()
        assert inv.status != 'CANCELLED'

    def test_pages_and_pdf(self, auth_client, company, batch):
        inv = self._receipt(auth_client, company, batch)
        auth_client.post('/invoices/credit-notes/new/', self._post(inv, 1))
        cn = SalesCreditNote.objects.get()
        assert auth_client.get('/invoices/credit-notes/').status_code == 200
        assert auth_client.get(f'/invoices/credit-notes/new/?inv={inv.pk}').status_code == 200
        assert 'RT1-691012' in auth_client.get(f'/invoices/credit-notes/{cn.pk}/').content.decode()
        resp = auth_client.get(f'/invoices/credit-notes/{cn.pk}/pdf/')
        assert resp['Content-Type'] == 'application/pdf'


@pytest.mark.parametrize('doc_type,prefix', [
    ('QUOTATION', 'Quotation'), ('BILLING', 'BillingNote'), ('DELIVERY', 'DeliveryNote'),
    ('DEPOSIT', 'Deposit'), ('RECEIPT', 'Invoice'), ('ABBREVIATED', 'Invoice'),
])
def test_pdf_per_document_type(auth_client, company, doc_type, prefix):
    rows = [{'sku': 'DPS1', 'item_name': 'เงินมัดจำ', 'unit_price': '5000.00'}]
    auth_client.post('/invoices/', _doc(company, doc_type, 'X1', rows))
    inv = Invoice.objects.get()
    resp = auth_client.get(f'/invoice/{inv.pk}/pdf/')
    assert resp['Content-Type'] == 'application/pdf' and prefix in resp['Content-Disposition']
    inv.refresh_from_db()
    assert inv.status == 'BILLED'


@pytest.mark.parametrize('doc_type,first_sig', [
    ('QUOTATION', 'ผู้สั่งซื้อสินค้า'), ('BILLING', 'ผู้สั่งซื้อสินค้า'), ('DELIVERY', 'ผู้รับสินค้า'),
    ('DEPOSIT', 'ผู้รับสินค้า'), ('RECEIPT', 'ผู้รับสินค้า'), ('ABBREVIATED', 'ผู้รับสินค้า'),
])
def test_signature_boxes_per_type(auth_client, company, doc_type, first_sig):
    from unittest import mock
    rows = [{'sku': 'DPS1', 'item_name': 'เงินมัดจำ', 'unit_price': '5000.00'}]
    auth_client.post('/invoices/', _doc(company, doc_type, 'X1', rows))
    inv = Invoice.objects.get()
    with mock.patch('api.views.render_to_string', return_value='<p></p>') as rts:
        auth_client.get(f'/invoice/{inv.pk}/pdf/')
    assert rts.call_args[0][1]['sig_labels'][0] == first_sig


class TestSalesTaxPdf:
    def test_pdf_paginates_with_credit_note_negative(self, auth_client, company, batch):
        from unittest import mock
        cust = VendorFactory(company=company, name='บริษัท แซลม่อน', tax_id='0115564013831', branch_number='00002')
        for i in range(30):
            auth_client.post('/invoices/', _doc(company, 'RECEIPT', f'IV{i:03d}', [{'sku': 'X', 'item_name': 'x', 'unit_price': '1070.00'}],
                                                vendor=cust.pk))
        inv = Invoice.objects.get(invoice_number='IV000')
        inv.invoice_items.create(product=batch.product, purchase_item=batch, quantity=1, unit_price=Decimal('1070.00'))
        Invoice.objects.update(status='BILLED')
        item = inv.invoice_items.get(product=batch.product)
        auth_client.post('/invoices/credit-notes/new/', {
            'invoice': inv.pk, 'credit_note_number': 'RT1-691012', 'issue_date': '2026-10-20', 'reason': 'x',
            'saleperson': '', 'tax_sequence_number': '', 'tax_sender_date': '', 'notes': '',
            f'qty_{item.pk}': '1', f'price_{item.pk}': '1070.00'})
        post = {'report_type': 'sales_tax', 'company': company.pk, 'format': 'pdf',
                'start_date': '2026-10-01', 'end_date': '2026-10-31', 'report_basis': 'create_date'}
        from django.template import loader
        with mock.patch.object(loader, 'render_to_string', wraps=loader.render_to_string) as rts:
            resp = auth_client.post('/reports/', post)
        assert resp['Content-Type'] == 'application/pdf'
        ctx = rts.call_args[0][1]
        assert len(ctx['pages']) == 2 and ctx['row_count'] == 31
        cn_row = next(r for p in ctx['pages'] for r in p if r['is_credit'])
        assert cn_row['doc_no'] == 'RT1-691012' and cn_row['value'] == Decimal('-1000.00')
        assert ctx['pages'][0][0]['branch'] == '00002'
        assert ctx['total_vat'] == Decimal('2170.00') - Decimal('70.00')
        html = loader.render_to_string('pdf/sales_tax_report.html', ctx)
        assert '-1,000.00' in html and '1,000.00-' not in html and '- ต่อ -' in html


def test_english_labels():
    from api.templatetags.report_tags import to_english
    assert to_english('ใบเสนอราคา') == 'QUOTATION'
    assert to_english('ใบเสร็จรับเงิน / ใบกำกับภาษีอย่างย่อ') == 'RECEIPT / ABBREVIATED TAX INVOICE'
    assert to_english('ภาษีมูลค่าเพิ่ม 7%') == 'VAT 7%'
    assert to_english('ตามใบกำกับเลขที่') == 'Ref. Tax Invoice No.'
    from api.views import OFFER_SIGNATURES, SALE_SIGNATURES, CREDIT_NOTE_SIGNATURES, _doc_info_rows
    for label in OFFER_SIGNATURES + SALE_SIGNATURES + CREDIT_NOTE_SIGNATURES:
        assert to_english(label), label
    for t, _ in Invoice.DOC_TYPE_CHOICES:
        for label, _v in _doc_info_rows(Invoice(doc_type=t, invoice_number='X')):
            assert to_english(label), label


class TestPdfSummary:
    """Ticket #17: รวมเป็นเงิน is the value before VAT; credit notes deduct only what was returned."""

    def _ctx(self, auth_client, url):
        from unittest import mock
        with mock.patch('api.views.render_to_string', return_value='<p></p>') as rts:
            auth_client.get(url)
        return rts.call_args[0][1]

    @pytest.mark.parametrize('doc_type', ['QUOTATION', 'BILLING', 'DELIVERY', 'DEPOSIT', 'RECEIPT', 'ABBREVIATED'])
    def test_sub_total_is_before_vat_after_discount(self, auth_client, company, doc_type):
        rows = [{'sku': 'X', 'item_name': 'x', 'unit_price': '36900.00'}]
        auth_client.post('/invoices/', _doc(company, doc_type, 'D1', rows, discount_amount='27200.00'))
        inv = Invoice.objects.get()
        ctx = self._ctx(auth_client, f'/invoice/{inv.pk}/pdf/')
        assert ctx['totals_rows'] == [('ส่วนลด', Decimal('27200.00')), ('รวมเป็นเงิน', Decimal('9065.42')),
                                      ('ภาษีมูลค่าเพิ่ม 7%', Decimal('634.58'))]
        assert ctx['net_total'] == Decimal('9700.00') and ctx['net_en'] == 'Net Value'

    def test_partial_credit_note_deducts_only_returned(self, auth_client, company, batch):
        rows = [_ap4(batch, qty=2), {'sku': 'B', 'item_name': 'b', 'unit_price': '1070.00'}]
        auth_client.post('/invoices/', _doc(company, 'RECEIPT', 'IV1', rows))
        inv = Invoice.objects.get()
        inv.status = 'BILLED'
        inv.save(update_fields=['status'])
        item = inv.invoice_items.get(product=batch.product)
        auth_client.post('/invoices/credit-notes/new/', {
            'invoice': inv.pk, 'credit_note_number': 'RT1', 'issue_date': '2026-10-20', 'reason': 'x',
            'saleperson': '', 'tax_sequence_number': '', 'tax_sender_date': '', 'notes': '',
            f'qty_{item.pk}': '1', f'price_{item.pk}': '3800.00'})
        cn = SalesCreditNote.objects.get()
        rows = dict(self._ctx(auth_client, f'/invoices/credit-notes/{cn.pk}/pdf/')['totals_rows'])
        # Original 7600 + 1070 = 8670 incl. VAT → 8102.80; one AP4 returned 3800 → 3551.40
        assert rows['ยอดรวมตามใบกำกับเดิม'] == Decimal('8102.80')
        assert rows['คงเหลือที่เป็นผลต่าง'] == Decimal('3551.40')
        assert rows['ยอดรวมตามใบกำกับที่ถูกต้อง'] == Decimal('4551.40')
