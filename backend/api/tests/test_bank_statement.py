"""Bank statement upload, parsing, notes and reports (ticket #24). Text lines stand in for the PDFs."""
import io
from datetime import date
from decimal import Decimal
from unittest import mock

import openpyxl
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from api.models import BankAccount, BankTransaction
from api.utils_bank_statement import (
    BANK_KBANK, BANK_SCB, BANK_SCB_CORP, BANK_TTB, BANK_BBL, StatementError, balance_gaps, decrypt_password,
    encrypt_password, parse_statement,
)

pytestmark = pytest.mark.django_db

KBANK_AUG = [[
    'หน้าที่ (PAGE/OF) 1/2',
    'ชื่อบัญชี บจก. เอส 16 เลขที่อ้างอิง 26090113070316638241',
    '444 ถ.พญาไท วังใหม่ กทม. 10330 เลขที่บัญชีเงินฝาก 224-1-21833-6',
    'รอบระหว่างวันที่ 01/08/2026 - 31/08/2026',
    'รวมถอนเงิน 2 รายการ 13,390.38',
    'รวมฝากเงิน 2 รายการ 8,677.36',
    'วันที่ รายการ ถอนเงิน / ฝากเงิน ช่องทาง รายละเอียด',
    '01-08-26 ยอดยกมา 848,839.09',
    '01-08-26 08:11 รับโอนเงิน 3,900.00 852,739.09 K PLUS จาก X3554 นาย ชิษณุพงศ์ ปาน++',
    '01-08-26 12:30 ชำระเงิน 3,350.00 849,389.09 K BIZ เพื่อชำระ EXP20260802121925 SCB Ref',
    'XKTOK โอมิเซะ - ติ๊กต๊อก แอดส์',
    ')52-30(',
    'FDPBK',
], [
    'หน้าที่ (PAGE/OF) 2/2',
    'วันที่ รายการ ถอนเงิน / ฝากเงิน ช่องทาง รายละเอียด',
    '05-08-26 ยอดยกมา 849,389.09',
    '05-08-26 16:00 โอนเงิน 10,040.38 839,348.71 K BIZ โอนไป X4046 บจก. คิงส์ คาร์ตั้++',
    '05-08-26 23:59 รับเงินจากการขาย เต็มจำนวน/ 4,777.36 844,126.07 โอนเข้า/หักบัญชีอัตโนมัติ จาก 401800038336001 WAVEMOBILE',
    'ผ่อนชำระ/คะแนนสะสม',
    'สอบถามข้อมูลเพิ่มเติม บุคคลธรรมดา K Contact Center 02-8888888',
    'ออกโดย K BIZ',
]]

KBANK_SEP = [[
    'ชื่อบัญชี บจก. เอส 16 เลขที่อ้างอิง 1',
    'K BIZ เลขที่บัญชีเงินฝาก 224-1-21833-6',
    'รอบระหว่างวันที่ 01/09/2026 - 30/09/2026',
    '01-09-26 ยอดยกมา 844,126.07',
    '05-08-26 23:59 รับเงินจากการขาย เต็มจำนวน/ 4,777.36 844,126.07 โอนเข้า/หักบัญชีอัตโนมัติ จาก 4018 WAVEMOBILE',
    '01-09-26 12:40 ชำระเงิน 16,020.00 828,106.07 K BIZ เพื่อชำระ Ref XKTOK',
]]

SCB_CORP = [[
    'รายการเดินบัญชีย้อนหลัง อัปเดตล่าสุดเมื่อ: 01/09/2026',
    'Historical Statement',
    'ชื่อบัญชี: บริษัท เอส 16 จำกัด เลขที่บัญชี: 038-484593-6 วันที่: เริ่ม(Start): 01/08/2026',
    'Account Name Account No. Date สิ้นสุด(End): 31/08/2026',
    'Date/Time Code Channel Cheque No. Withdrawal (Debit) Deposit (Credit) Balance Description',
    'ยอดยกมา (Balance Forward) 598,663.64',
    'รับโอนจาก KTB x7932 MISSPIYAPORN',
    '25/08/2026 14:41 X1 ENET 6,056.40 604,720.04',
    'SANGFEA',
    '28/08/2026 17:19 X2 BCMS 528,900.00 75,820.04 Transfer to SCB x8738 บริษัท พี่ตั้ม โมบ',
    'ยอดยกไป (Balance Carried Forward) 75,820.04',
    'จำนวนเงินนำเข้าบัญชีทั้งหมด',
    '1 รายการ (Items) 6,056.40',
    'จำนวนเงินที่หักบัญชีทั้งหมด',
    '1 รายการ (Item) 528,900.00',
    'SCB',
]]


class TestParse:
    def test_kbank_rows_directions_and_wrapped_text(self):
        st = parse_statement(KBANK_AUG)
        assert (st.bank, st.account_number, st.account_name) == (BANK_KBANK, '2241218336', 'บจก. เอส 16')
        assert (st.period_start, st.period_end, st.opening_balance) == (date(2026, 8, 1), date(2026, 8, 31), Decimal('848839.09'))
        assert [(r.deposit, r.withdrawal) for r in st.rows] == [
            (Decimal('3900.00'), None), (None, Decimal('3350.00')), (None, Decimal('10040.38')), (Decimal('4777.36'), None)]
        assert st.rows[1].description.endswith('SCB Ref XKTOK โอมิเซะ - ติ๊กต๊อก แอดส์')
        assert st.rows[1].channel == 'K BIZ' and st.rows[3].channel == 'โอนเข้า/หักบัญชีอัตโนมัติ'
        assert 'Contact' not in st.rows[3].description and st.rows[3].description.endswith('ผ่อนชำระ/คะแนนสะสม')
        assert st.warnings == []  # matches the bank's own totals

    def test_kbank_totals_mismatch_warns(self):
        pages = [KBANK_AUG[0][:9] + KBANK_AUG[0][11:], KBANK_AUG[1]]  # drop one withdrawal row
        assert any('เงินออก' in w for w in parse_statement(pages).warnings)

    def test_scb_business_description_printed_around_row(self):
        st = parse_statement(SCB_CORP)
        assert (st.bank, st.account_number) == (BANK_SCB_CORP, '0384845936')
        assert st.rows[0].description == 'รับโอนจาก KTB x7932 MISSPIYAPORN SANGFEA'
        assert st.rows[0].deposit == Decimal('6056.40') and st.rows[1].withdrawal == Decimal('528900.00')
        assert st.warnings == []

    def test_scb_personal_buddhist_year(self):
        st = parse_statement([['ธนาคารไทยพาณิชย์ SCB', 'เลขที่บัญชี 038-485856-5', 'ยอดยกมา 1,000.00',
                               '02/10/69 09:15 X2 ENET 250.00 750.00 โอนไป KBANK', '03/10/69 10:00 X1 ENET 100.00 850.00 รับโอน']])
        assert st.bank == BANK_SCB and st.rows[0].date == date(2026, 10, 2)
        assert (st.rows[0].withdrawal, st.rows[1].deposit) == (Decimal('250.00'), Decimal('100.00'))

    def test_ttb_sign_and_thai_month(self):
        st = parse_statement([['ttb statement', 'เลขที่บัญชี 043-7-44890-5',
                               '1 ต.ค. 69 10:05 โอนเงิน mobile -1,500.00 8,500.00 ไปยัง SCB', '2 ต.ค. 69 11:00 รับโอน mobile +200.00 8,700.00 จาก KTB']])
        assert st.bank == BANK_TTB and st.rows[0].date == date(2026, 10, 1)
        assert (st.rows[0].withdrawal, st.rows[1].deposit) == (Decimal('1500.00'), Decimal('200.00'))

    def test_bbl_without_time(self):
        st = parse_statement([['Bangkok Bank', 'Account No. 876-0-31733-2', 'B/F 5,000.00',
                               '01/10/26 TRF 1,000.00 4,000.00 mPhone']])
        assert st.bank == BANK_BBL and st.rows[0].time is None and st.rows[0].withdrawal == Decimal('1000.00')

    def test_unknown_file(self):
        with pytest.raises(StatementError):
            parse_statement([['hello world']])


def test_password_round_trip():
    token = encrypt_password('10082001')
    assert '10082001' not in token and decrypt_password(token) == '10082001'
    assert decrypt_password('garbage') == ''


def _upload(client, *names, follow=False, **data):
    files = [SimpleUploadedFile(n, n.encode(), content_type='application/pdf') for n in names]
    return client.post('/bank-statements/upload/', {'files': files, **data}, follow=follow)


PAGES = {b'aug.pdf': KBANK_AUG, b'sep.pdf': KBANK_SEP, b'scb.pdf': SCB_CORP}


def _fake_pages(data, passwords=()):
    return PAGES[data], ''


@pytest.fixture
def fake_pdf(settings, tmp_path):
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path)
    with mock.patch('api.utils_bank_statement.pdf_pages', side_effect=_fake_pages) as m:
        yield m


class TestUpload:
    def test_creates_accounts_and_skips_duplicates(self, auth_client, fake_pdf):
        resp = _upload(auth_client, 'aug.pdf', 'scb.pdf')
        assert resp.status_code == 302
        kb = BankAccount.objects.get(account_number='2241218336')
        assert kb.bank == BANK_KBANK and kb.transactions.count() == 4
        assert BankAccount.objects.get(account_number='0384845936').transactions.count() == 2

        _upload(auth_client, 'aug.pdf')  # same file again
        _upload(auth_client, 'sep.pdf')  # repeats the last August row
        assert kb.transactions.count() == 5
        assert kb.files.count() == 2
        assert balance_gaps(kb) == []

        page = auth_client.get('/bank-statements/')
        body = page.content.decode()
        assert 'ไฟล์นี้เคยอัปโหลดแล้ว' not in body  # results shown once, then cleared
        assert '828,106.07' in body

    def test_upload_results_shown(self, auth_client, fake_pdf):
        resp = _upload(auth_client, 'aug.pdf', 'aug.pdf', follow=True)
        body = resp.content.decode()
        assert 'ผลการอ่านไฟล์ล่าสุด' in body and 'ยอดตรง' in body and 'ไฟล์นี้เคยอัปโหลดแล้ว' in body

    def test_gap_found_when_a_month_is_missing(self, auth_client, fake_pdf):
        PAGES[b'oct.pdf'] = [['K BIZ เลขที่บัญชีเงินฝาก 224-1-21833-6', '01-10-26 ยอดยกมา 900,000.00',
                              '01-10-26 09:00 โอนเงิน 100.00 899,900.00 K BIZ โอนไป']]
        _upload(auth_client, 'aug.pdf', 'oct.pdf')
        kb = BankAccount.objects.get()
        assert len(balance_gaps(kb)) == 1
        assert 'ยอดไม่ต่อเนื่อง 1 จุด' in auth_client.get('/bank-statements/accounts/').content.decode()

    def test_typed_password_saved_on_account(self, auth_client, fake_pdf):
        fake_pdf.side_effect = lambda data, passwords=(): (PAGES[data], 'secret')
        _upload(auth_client, 'aug.pdf', password='secret')
        assert decrypt_password(BankAccount.objects.get().pdf_password) == 'secret'

    def test_wrong_account_chosen(self, auth_client, fake_pdf):
        other = BankAccount.objects.create(bank=BANK_SCB, account_number='1111111111', name='อื่น')
        resp = _upload(auth_client, 'aug.pdf', account=other.pk, follow=True)
        assert 'ไม่ตรงกับบัญชีที่เลือก' in resp.content.decode() and not BankTransaction.objects.exists()


class TestBrowse:
    @pytest.fixture
    def kb(self, auth_client, fake_pdf):
        _upload(auth_client, 'aug.pdf', 'sep.pdf')
        return BankAccount.objects.get()

    def test_note_saved(self, auth_client, kb, user):
        tx = kb.transactions.first()
        resp = auth_client.post(f'/bank-statements/{tx.pk}/note/', {'note': ' ค่าโฆษณา TikTok '})
        assert resp.json()['note'] == 'ค่าโฆษณา TikTok'
        tx.refresh_from_db()
        assert tx.note == 'ค่าโฆษณา TikTok' and tx.note_updated_by == user

    def test_filters(self, auth_client, kb):
        def rows(**q):
            return auth_client.get('/bank-statements/', q).context['page'].paginator.count
        assert rows() == 5
        assert rows(type='IN') == 2 and rows(type='OUT') == 3
        assert rows(date_from='2026-09-01') == 1
        assert rows(q='WAVEMOBILE') == 1 and rows(q='10,040.38') == 1

    def test_opening_balance_for_one_account(self, auth_client, kb):
        resp = auth_client.get('/bank-statements/', {'account': kb.pk, 'date_from': '2026-09-01'})
        assert resp.context['bf'] == Decimal('844126.07')

    def test_excel(self, auth_client, kb):
        resp = auth_client.get('/bank-statements/', {'account': kb.pk, 'date_from': '2026-08-01', 'date_to': '2026-08-31', 'export': 'xlsx'})
        ws = openpyxl.load_workbook(io.BytesIO(resp.content)).active
        values = [[c.value for c in r] for r in ws.iter_rows(min_row=5)]
        assert values[0][3] == 'ยอดยกมา' and values[0][8] == pytest.approx(848839.09)
        assert values[-1][6] == pytest.approx(13390.38) and values[-1][7] == pytest.approx(8677.36)

    def test_pdf_needs_one_account(self, auth_client, kb):
        assert auth_client.get('/bank-statements/', {'export': 'pdf'}).status_code == 302
        resp = auth_client.get('/bank-statements/', {'account': kb.pk, 'date_from': '2026-08-01', 'date_to': '2026-08-31', 'export': 'pdf'})
        assert resp.status_code == 200 and resp.content[:4] == b'%PDF'

    def test_account_edit_and_file_delete(self, auth_client, kb, company):
        auth_client.post(f'/bank-statements/accounts/{kb.pk}/', {
            'bank': BANK_KBANK, 'name': 'KBANK เอส16', 'company': company.pk, 'is_active': 'on', 'password': 'pw'})
        kb.refresh_from_db()
        assert (kb.name, kb.company, decrypt_password(kb.pdf_password)) == ('KBANK เอส16', company, 'pw')
        sep = kb.files.get(original_name='sep.pdf')
        auth_client.post(f'/bank-statements/files/{sep.pk}/delete/')
        assert kb.transactions.count() == 4 and kb.files.count() == 1


def _notes_xlsx(rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['Account_Source', 'Date', 'Time', 'Code', 'Channel', 'Amount', 'Balance', 'Description', 'Note'])
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return SimpleUploadedFile('notes.xlsx', buf.getvalue())


class TestOldNotes:
    ROWS = [
        ['2241218336_KBANK_บจก.เอส16', '01-08-26', '', 'ยอดยกมา', '', '', '848,839.09', '', ''],
        ['2241218336_KBANK_บจก.เอส16', '01-08-26', '12:30', 'ชำระเงิน', '', '3,350.00', '849,389.09', 'K BIZ', 'ADS=3,350'],
        ['2241218336_KBANK_บจก.เอส16', '05-08-26', '16:00', 'โอนเงิน', '', '10,040.38', '839,348.71', 'K BIZ', 'KING/IV6908002'],
        ['2241218336_KBANK_บจก.เอส16', '01-09-26', '12:40', 'ชำระเงิน', '', '16,020.00', '828,106.07', 'K BIZ', 'ADS กันยายน'],
        ['1798512567_KBANK_บจก.เคไอที23', '01-09-26', '07:57', 'โอนเงิน', '', '41,645.98', '1,696,935.00', 'K BIZ', 'Rung – (Live Streaming Fee)'],
    ]

    def test_notes_applied_now_and_when_statement_arrives(self, auth_client, fake_pdf):
        _upload(auth_client, 'aug.pdf')
        kb = BankAccount.objects.get()
        tx = kb.transactions.get(withdrawal=Decimal('3350.00'))
        tx.note = 'ของเดิม'
        tx.save()
        resp = auth_client.post('/bank-statements/notes/import/', {'notes_file': _notes_xlsx(self.ROWS)}, follow=True)
        body = resp.content.decode()
        assert 'ใส่ให้แล้ว 1 รายการ' in body and 'คงหมายเหตุเดิมไว้ 1 รายการ' in body and 'รอ statement ที่ยังไม่ได้อัปโหลด 2 รายการ' in body
        assert kb.transactions.get(withdrawal=Decimal('10040.38')).note == 'KING/IV6908002'
        tx.refresh_from_db()
        assert tx.note == 'ของเดิม'

        _upload(auth_client, 'sep.pdf')  # the waiting September note goes on automatically
        assert kb.transactions.get(withdrawal=Decimal('16020.00')).note == 'ADS กันยายน'
        from api.models import BankPendingNote
        assert list(BankPendingNote.objects.values_list('account_number', flat=True)) == ['1798512567']

    def test_overwrite(self, auth_client, fake_pdf):
        _upload(auth_client, 'aug.pdf')
        tx = BankTransaction.objects.get(withdrawal=Decimal('3350.00'))
        tx.note = 'ของเดิม'
        tx.save()
        auth_client.post('/bank-statements/notes/import/', {'notes_file': _notes_xlsx(self.ROWS), 'overwrite': 'on'})
        tx.refresh_from_db()
        assert tx.note == 'ADS=3,350'

    def test_bad_file(self, auth_client):
        resp = auth_client.post('/bank-statements/notes/import/', {'notes_file': SimpleUploadedFile('x.xlsx', b'nope')}, follow=True)
        assert 'อ่านไฟล์ Excel ไม่ได้' in resp.content.decode()


class TestDocumentCandidates:
    def test_purchase_orders_and_expenses_near_the_amount(self, auth_client, fake_pdf, company):
        from .factories import InvoiceFactory, PurchaseOrderFactory, TransactionFactory
        _upload(auth_client, 'aug.pdf')
        kb = BankAccount.objects.get()
        kb.company = company
        kb.save()
        tx = kb.transactions.get(withdrawal=Decimal('10040.38'))  # 05/08/2026
        exact = PurchaseOrderFactory(company=company, po_number='PO-KING-01', order_date=date(2026, 8, 3), total_amount=Decimal('10040.38'))
        near = PurchaseOrderFactory(po_number='PO-NEAR', order_date=date(2026, 8, 20), total_amount=Decimal('10100.00'))
        PurchaseOrderFactory(company=company, po_number='PO-FAR', order_date=date(2026, 8, 3), total_amount=Decimal('20000.00'))
        PurchaseOrderFactory(company=company, po_number='PO-OLD', order_date=date(2025, 8, 3), total_amount=Decimal('10040.38'))
        PurchaseOrderFactory(company=company, po_number='PO-CANCEL', status='CANCELLED', order_date=date(2026, 8, 3), total_amount=Decimal('10040.38'))
        TransactionFactory(company=company, type='EXPENSE', transaction_number='EX-01', transaction_date=date(2026, 8, 5), amount=Decimal('10040.38'))

        rows = auth_client.get(f'/bank-statements/{tx.pk}/candidates/').json()['rows']
        # exact amounts first, then the closest date
        assert [r['number'] for r in rows] == ['EX-01', 'PO-KING-01', 'PO-NEAR']
        assert rows[1]['exact'] and rows[1]['url'] == f'/purchases/edit/{exact.pk}/' and rows[2]['diff'] == '+59.62'
        assert [r['number'] for r in auth_client.get(f'/bank-statements/{tx.pk}/candidates/?tol=0').json()['rows']] == ['EX-01', 'PO-KING-01']

        dep = kb.transactions.get(deposit=Decimal('3900.00'))
        InvoiceFactory(company=company, invoice_number='IV-3900', invoice_date=date(2026, 8, 1), grand_total=Decimal('3900.00'))
        assert [r['number'] for r in auth_client.get(f'/bank-statements/{dep.pk}/candidates/').json()['rows']] == ['IV-3900']


def test_pdf_button_always_clickable(auth_client, fake_pdf):
    _upload(auth_client, 'aug.pdf')
    body = auth_client.get('/bank-statements/').content.decode()
    assert 'data-bs-target="#pdfModal"' in body and 'export=pdf" class="btn btn-sm btn-outline-danger flex-fill disabled' not in body
