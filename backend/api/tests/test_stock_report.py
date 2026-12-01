"""Stock card report (ticket #21): past periods, several products, PDF like the client's sample, upgraded Excel."""
import datetime
import io
from decimal import Decimal

import openpyxl
import pytest

from api.models import InvoiceItem
from api.utils_stock_report import _pdf_pages, stock_card

from .factories import InvoiceFactory, ProductFactory, PurchaseItemFactory, PurchaseOrderFactory

pytestmark = pytest.mark.django_db
OCT_1, OCT_31 = datetime.date(2026, 10, 1), datetime.date(2026, 10, 31)


def _buy(product, day, qty, unit_cost):
    po = PurchaseOrderFactory(company=product.company, order_date=day, vendor_invoice_number=f'TAX-{day:%m%d}')
    return PurchaseItemFactory(purchase_order=po, product=product, quantity=qty, unit_cost=Decimal(unit_cost))


def _sell(batch, day, qty=1, **inv):
    invoice = InvoiceFactory(company=batch.purchase_order.company, invoice_date=day, **inv)
    item = InvoiceItem(invoice=invoice, product=batch.product, purchase_item=batch, quantity=qty, unit_price=Decimal('5000'))
    item.save()
    return item


@pytest.fixture
def phone(company):
    """Sep: buy 2 at 1,000 before VAT, sell 1. Oct: buy 2 at 1,500, sell 1 (billed), one cancelled sale."""
    p = ProductFactory(company=company, sku='IP18', name='APPLE IPHONE 18')
    sep = _buy(p, datetime.date(2026, 9, 1), 2, '1070.00')
    _sell(sep, datetime.date(2026, 9, 10))  # online bill, not printed: still cuts stock
    octb = _buy(p, datetime.date(2026, 10, 5), 2, '1605.00')
    _sell(octb, datetime.date(2026, 10, 6), status='BILLED')
    _sell(octb, datetime.date(2026, 10, 7), status='CANCELLED')
    return p


class TestStockCard:
    def test_past_period_brings_forward_and_moving_average(self, company, phone):
        [b] = stock_card(company, OCT_1, OCT_31)
        assert (b['bf']['qty'], b['bf']['amount']) == (1, Decimal('1000'))
        pur, sal = b['rows']
        assert (pur['type'], pur['ref'], pur['cost']) == ('PUR', 'TAX-1005', Decimal('1500'))  # before VAT
        assert pur['bal_qty'] == 3 and pur['bal_amount'] == Decimal('4000')
        assert sal['type'] == 'SAL' and sal['cost'].quantize(Decimal('0.0001')) == Decimal('1333.3333')
        assert b['end']['qty'] == 2 and b['end']['amount'].quantize(Decimal('0.01')) == Decimal('2666.67')
        assert (b['in_qty'], b['out_qty']) == (2, 1)

    def test_earlier_period_stops_at_its_end_date(self, company, phone):
        [b] = stock_card(company, datetime.date(2026, 9, 1), datetime.date(2026, 9, 30))
        assert [r['type'] for r in b['rows']] == ['PUR', 'SAL']
        assert b['end']['qty'] == 1

    def test_lines_without_a_batch_are_left_out(self, company, phone):
        invoice = InvoiceFactory(company=company, invoice_date=datetime.date(2026, 10, 8))
        InvoiceItem(invoice=invoice, sku='X', item_name='ไม่ได้ผูกสต็อก', quantity=1, unit_price=Decimal('99')).save()
        [b] = stock_card(company, OCT_1, OCT_31)
        assert len(b['rows']) == 2

    def test_pick_several_products(self, company, phone):
        other = ProductFactory(company=company, sku='ZF8')
        _buy(other, datetime.date(2026, 10, 2), 1, '107.00')
        idle = ProductFactory(company=company, sku='IDLE')
        assert [b['sku'] for b in stock_card(company, OCT_1, OCT_31)] == ['IP18', 'ZF8']
        assert [b['sku'] for b in stock_card(company, OCT_1, OCT_31, [other.pk])] == ['ZF8']
        # A picked product shows even with no movement
        assert [b['sku'] for b in stock_card(company, OCT_1, OCT_31, [other.pk, idle.pk])] == ['IDLE', 'ZF8']

    def test_pdf_pages_repeat_product_header(self, company):
        p = ProductFactory(company=company, sku='MANY')
        for i in range(40):
            _buy(p, datetime.date(2026, 10, 1 + i % 28), 1, '107.00')
        pages = _pdf_pages(stock_card(company, OCT_1, OCT_31))
        assert len(pages) == 2
        assert all(page[0]['kind'] == 'product' for page in pages)
        assert pages[-1][-1]['kind'] == 'total'


class TestDownloads:
    def _post(self, client, company, fmt=None, products=()):
        data = {'report_type': 'stock_report', 'company': company.pk, 'start_date': '2026-10-01',
                'end_date': '2026-10-31', 'report_basis': 'create_date', 'products': list(products)}
        if fmt:
            data['format'] = fmt
        return client.post('/reports/', data)

    def test_excel_layout_and_summary_sheet(self, auth_client, company, phone):
        resp = self._post(auth_client, company, products=[phone.pk])
        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        ws = wb['บัญชีคุมสินค้า']
        assert ws['D2'].value == '- รายงานบัญชีพิเศษและบัญชีคุมสินค้า -'
        rows = [[c.value for c in r] for r in ws.iter_rows(min_row=7)]
        assert rows[0][0] == 'รหัสสินค้า : IP18'
        assert rows[2][:2] == ['01/10/2569', 'B/F'] and rows[2][9] == 1
        assert rows[3][1] == 'PUR' and rows[4][1] == 'SAL'
        summary = [[c.value for c in r] for r in wb['สรุปคงเหลือ'].iter_rows(min_row=5)]
        assert summary[0][0] == 'IP18' and summary[0][8] == 2

    def test_pdf_download(self, auth_client, company, phone):
        resp = self._post(auth_client, company, fmt='pdf')
        assert resp.status_code == 200
        assert resp['Content-Type'] == 'application/pdf'
        assert resp.content[:4] == b'%PDF'

    def test_report_page_lists_products(self, auth_client, company, phone):
        body = auth_client.get('/reports/').content.decode()
        assert 'name="products"' in body and 'IP18' in body
