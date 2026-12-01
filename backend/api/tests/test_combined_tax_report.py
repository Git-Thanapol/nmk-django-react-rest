"""Combined VAT report (ticket #22): one date-ordered table laid out like the tax reports, Excel and PDF."""
import datetime
import io
from decimal import Decimal

import openpyxl
import pytest

from api.models import InvoiceItem

from .factories import InvoiceFactory, ProductFactory, PurchaseItemFactory, PurchaseOrderFactory, VendorFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def docs(company):
    """Buy 10,700 incl. VAT from a branch on 2 Oct; sell 5,350 incl. VAT on 1 Oct and 3 Oct."""
    branch = VendorFactory(company=company, name='Power Buy สาขา 55', tax_id='0105539004352', branch_number='00055')
    po = PurchaseOrderFactory(company=company, vendor=branch, vendor_invoice_number='BUY-1',
                              order_date=datetime.date(2026, 10, 2))
    PurchaseItemFactory(purchase_order=po, product=ProductFactory(company=company), quantity=1, unit_cost=Decimal('10700'))
    for n, day in (('S-1', 1), ('S-2', 3)):
        inv = InvoiceFactory(company=company, invoice_number=n, status='BILLED', doc_type='RECEIPT',
                             recipient_name='ลูกค้า ก', invoice_date=datetime.date(2026, 10, day))
        InvoiceItem(invoice=inv, item_name='x', quantity=1, unit_price=Decimal('5350')).save()


def _post(client, company, fmt=None):
    data = {'report_type': 'combined_tax', 'company': company.pk, 'start_date': '2026-10-01',
            'end_date': '2026-10-31', 'report_basis': 'create_date'}
    if fmt:
        data['format'] = fmt
    return client.post('/reports/', data)


def test_excel_one_table_in_date_order_with_branch_and_summary(auth_client, company, docs):
    ws = openpyxl.load_workbook(io.BytesIO(_post(auth_client, company).content)).active
    assert ws['D2'].value.startswith('รายงานสรุปภาษีซื้อ - ขาย')
    assert ws['J3'].value == f'เลขประจำตัวผู้เสียภาษี {company.tax_id}'
    rows = [[c.value for c in r] for r in ws.iter_rows(min_row=7, max_row=9)]
    assert [r[2] for r in rows] == ['S-1', 'BUY-1', 'S-2']
    buy = rows[1]
    assert buy[3] == 'ซื้อ' and not buy[6] and buy[7] == '00055'
    assert buy[8] == Decimal('10000.00') and buy[9] == Decimal('700.00') and buy[10] is None
    assert rows[0][3] == 'ขาย' and rows[0][6] == 'X' and rows[0][11] == Decimal('350.00')
    total = [c.value for c in ws[10]]
    assert total[0] == 'รวมทั้งสิ้น 3 รายการ' and total[9] == Decimal('700.00') and total[11] == Decimal('700.00')
    labels = {ws.cell(row=r, column=9).value: ws.cell(row=r, column=12).value for r in range(12, 15)}
    assert labels['ภาษีขาย'] == Decimal('700.00') and labels['ภาษีที่ต้องชำระ'] == 0


def test_pdf_download(auth_client, company, docs):
    resp = _post(auth_client, company, fmt='pdf')
    assert resp.status_code == 200
    assert resp['Content-Type'] == 'application/pdf' and resp.content[:4] == b'%PDF'


def test_pdf_button_offered_for_combined_report(auth_client):
    assert "'combined_tax'" in auth_client.get('/reports/').content.decode()
