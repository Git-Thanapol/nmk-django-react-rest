"""Income/expense with discount, VAT and tax filing fields; expenses in the purchase tax report; expense report (ticket #23)."""
import datetime
import io
from decimal import Decimal

import openpyxl
import pytest

from api.models import Transaction

from .factories import CompanyFactory, TransactionFactory, VendorFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def mbk(company):
    return VendorFactory(company=company, name='บริษัท เอ็ม บี เค จำกัด (มหาชน)', tax_id='0107537001102')


def _form(company, vendor, **extra):
    data = {
        'transaction_number': 'EX-6909-01', 'transaction_date': '2026-09-12', 'type': 'EXPENSE', 'category': 'RENT',
        'amount': '320927.80', 'discount_amount': '', 'tax_percent': '7', 'tax_sequence_number': '6909-007',
        'tax_sender_date': '2026-10-15', 'reference': '5126091117', 'description': 'ค่าบริการส่วนกลาง ก.ย. 2569',
        'company': company.pk, 'vendor': vendor.pk,
    }
    data.update(extra)
    return data


class TestModel:
    def test_vat_on_amount_after_discount(self):
        t = TransactionFactory(amount=Decimal('1000'), discount_amount=Decimal('100'), tax_percent=Decimal('7'))
        assert (t.net_amount, t.tax_amount, t.total_amount) == (Decimal('900'), Decimal('63.00'), Decimal('963.00'))
        assert t.signed_amount == Decimal('963.00')

    def test_no_vat_keeps_amount(self):
        t = TransactionFactory(amount=Decimal('435312.50'))
        assert (t.tax_amount, t.total_amount) == (0, Decimal('435312.50'))


class TestForm:
    def test_saves_mbk_receipt_like_the_old_program(self, auth_client, company, mbk):
        resp = auth_client.post('/transactions/', _form(company, mbk))
        assert resp.status_code == 302
        t = Transaction.objects.get()
        assert t.company == company  # no longer forced to the first company
        assert (t.tax_amount, t.total_amount) == (Decimal('22464.95'), Decimal('343392.75'))
        assert (t.tax_sequence_number, t.tax_sender_date) == ('6909-007', datetime.date(2026, 10, 15))

    def test_vat_expense_needs_vendor_and_invoice_number(self, auth_client, company, mbk):
        resp = auth_client.post('/transactions/', _form(company, mbk, reference=''))
        assert resp.status_code == 200 and not Transaction.objects.exists()
        assert 'เลขที่ใบกำกับภาษี' in resp.content.decode()

    def test_discount_over_amount_rejected(self, auth_client, company, mbk):
        auth_client.post('/transactions/', _form(company, mbk, discount_amount='999999'))
        assert not Transaction.objects.exists()

    def test_edit_keeps_creator(self, auth_client, company, mbk, user):
        other = CompanyFactory()
        t = TransactionFactory(company=company, vendor=mbk, created_by=user)
        auth_client.post(f'/transactions/edit/{t.pk}/', _form(other, mbk, transaction_number=t.transaction_number))
        t.refresh_from_db()
        assert t.company == other and t.created_by == user


def _report(client, company, report_type, fmt=None, basis='create_date', month=9):
    data = {'report_type': report_type, 'company': company.pk, 'start_date': f'2026-{month:02d}-01',
            'end_date': f'2026-{month:02d}-30', 'report_basis': basis}
    if fmt:
        data['format'] = fmt
    return client.post('/reports/', data)


def _rows(resp, min_row=7):
    ws = openpyxl.load_workbook(io.BytesIO(resp.content)).active
    return [[c.value for c in r] for r in ws.iter_rows(min_row=min_row)]


class TestPurchaseTaxReport:
    def test_vat_expense_listed_with_receipt_number(self, auth_client, company, mbk):
        auth_client.post('/transactions/', _form(company, mbk))
        TransactionFactory(company=company, type='EXPENSE', transaction_date=datetime.date(2026, 9, 12),
                           amount=Decimal('435312.50'))  # no VAT: not in the tax report
        rows = _rows(_report(auth_client, company, 'purchase_tax'))
        assert rows[0][2] == '5126091117' and rows[0][3] == mbk.name and rows[0][4] == '0107537001102'
        assert rows[0][7] == pytest.approx(320927.80) and rows[0][8] == pytest.approx(22464.95)
        assert rows[1][0] == 'รวมทั้งสิ้น'

    def test_filing_date_basis_uses_tax_sender_date(self, auth_client, company, mbk):
        auth_client.post('/transactions/', _form(company, mbk))
        sep = _rows(_report(auth_client, company, 'purchase_tax', basis='tax_date'))
        octo = _rows(_report(auth_client, company, 'purchase_tax', basis='tax_date', month=10))
        assert sep[0][0] == 'รวมทั้งสิ้น' and octo[0][2] == '5126091117'

    def test_combined_report_labels_expense(self, auth_client, company, mbk):
        auth_client.post('/transactions/', _form(company, mbk))
        rows = _rows(_report(auth_client, company, 'combined_tax'))
        assert rows[0][3] == 'ค่าใช้จ่าย' and rows[0][9] == pytest.approx(22464.95)

    def test_pdf_includes_expense(self, auth_client, company, mbk):
        auth_client.post('/transactions/', _form(company, mbk))
        resp = _report(auth_client, company, 'purchase_tax', fmt='pdf')
        assert resp.status_code == 200 and resp.content[:4] == b'%PDF'


class TestExpenseReport:
    def test_grouped_by_category_with_subtotals(self, auth_client, company, mbk):
        auth_client.post('/transactions/', _form(company, mbk))
        TransactionFactory(company=company, type='EXPENSE', category='RENT', transaction_date=datetime.date(2026, 9, 12),
                           amount=Decimal('435312.50'), description='ค่าเช่า')
        TransactionFactory(company=company, type='EXPENSE', category='UTILITY', transaction_date=datetime.date(2026, 9, 20),
                           amount=Decimal('4474.34'), tax_percent=Decimal('7'), description='ค่าไฟ')
        TransactionFactory(company=company, type='INCOME', transaction_date=datetime.date(2026, 9, 20))
        rows = _rows(_report(auth_client, company, 'expense_report'), min_row=6)
        assert rows[0][0] == 'หมวด : ค่าเช่า'
        rent_sum = rows[3]
        assert rent_sum[0] == 'รวม ค่าเช่า (2 รายการ)' and rent_sum[10] == pytest.approx(778705.25)
        assert rows[4][0] == 'หมวด : ค่าสาธารณูปโภค'
        grand = rows[7]
        assert grand[0] == 'รวมค่าใช้จ่ายทั้งสิ้น' and grand[9] == pytest.approx(22778.15)

    def test_pdf(self, auth_client, company, mbk):
        auth_client.post('/transactions/', _form(company, mbk))
        resp = _report(auth_client, company, 'expense_report', fmt='pdf')
        assert resp.status_code == 200 and resp.content[:4] == b'%PDF'
