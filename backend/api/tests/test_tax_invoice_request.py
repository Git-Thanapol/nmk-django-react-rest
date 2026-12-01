import pytest
from django.contrib.auth.models import Group

from api.models import Invoice, SellingChannel, TaxInvoiceRequest, Vendor
from api.utils_tax_request import STAFF_GROUP, rematch_open_requests
from api.views_tax_request import SUBMITS_PER_HOUR
from .factories import InvoiceFactory, UserFactory

URL = '/tax-invoice-request/'


@pytest.fixture
def channel(db):
    return SellingChannel.objects.get(code='SHOPEE_WAVE')


@pytest.fixture
def form_data(channel):
    return {
        'customer_type': 'COMPANY', 'name': 'บริษัท ทดสอบ จำกัด', 'tax_id': '0-1055-12345-67-8',
        'office': 'BRANCH', 'branch_number': '1', 'phone': '081-234-5678', 'email': 'a@example.com',
        'address_no': '99/1 ถ.สุขุมวิท', 'subdistrict': 'คลองเตย', 'district': 'คลองเตย',
        'province': 'กรุงเทพมหานคร', 'postcode': '10110', 'channel': channel.pk, 'order_id': ' 2510ABC ',
    }


@pytest.fixture
def staff_member(db):
    u = UserFactory()
    u.groups.add(Group.objects.get(name=STAFF_GROUP))
    return u


def _submit(client, data):
    client.post(URL, {**data, 'action': 'preview'})
    return client.post(URL, {**data, 'action': 'confirm'})


@pytest.mark.django_db
class TestPublicForm:
    def test_channels_seeded_in_form_order(self):
        names = list(SellingChannel.objects.values_list('name', flat=True)[:3])
        assert names == ['TIKTOK NAMKANG', 'TIKTOK SIM1', 'TIKTOK SIM2']

    def test_form_opens_without_login(self, client):
        resp = client.get(URL)
        assert resp.status_code == 200
        assert 'แบบฟอร์มขอใบกำกับภาษี' in resp.content.decode()

    def test_preview_does_not_save(self, client, form_data):
        resp = client.post(URL, {**form_data, 'action': 'preview'})
        body = resp.content.decode()
        assert 'ยืนยันส่งข้อมูล' in body and 'สาขาที่ 00001' in body
        assert not TaxInvoiceRequest.objects.exists()

    def test_confirm_saves_and_shows_popup(self, client, form_data):
        resp = _submit(client, form_data)
        assert resp.status_code == 302 and resp['Location'].endswith('?done=1')
        req = TaxInvoiceRequest.objects.get()
        assert (req.tax_id, req.phone, req.order_id, req.branch_number) == ('0105512345678', '0812345678', '2510ABC', '00001')
        assert not req.is_head_office and req.status == 'NEW'
        popup = client.get(resp['Location']).content.decode()
        assert 'ใบกำกับภาษี จะได้รับหลังจาก 7-10 วันทำการ' in popup

    def test_edit_returns_filled_form(self, client, form_data):
        resp = client.post(URL, {**form_data, 'action': 'edit'})
        assert 'value="บริษัท ทดสอบ จำกัด"' in resp.content.decode()
        assert not TaxInvoiceRequest.objects.exists()

    def test_validation_errors(self, client, form_data):
        resp = client.post(URL, {**form_data, 'tax_id': '123', 'postcode': '1011', 'branch_number': '', 'action': 'confirm'})
        body = resp.content.decode()
        assert 'ต้องมี 13 หลัก' in body and 'รหัสไปรษณีย์ต้องมี 5 หลัก' in body and 'กรุณากรอกเลขสาขา' in body
        assert not TaxInvoiceRequest.objects.exists()

    def test_person_is_head_office(self, client, form_data):
        _submit(client, {**form_data, 'customer_type': 'PERSON'})
        req = TaxInvoiceRequest.objects.get()
        assert req.is_head_office and req.branch_number == ''

    def test_throttle(self, client, form_data):
        for i in range(SUBMITS_PER_HOUR):
            _submit(client, {**form_data, 'order_id': f'O{i}'})
        _submit(client, {**form_data, 'order_id': 'blocked'})
        assert TaxInvoiceRequest.objects.count() == SUBMITS_PER_HOUR

    def test_resubmit_updates_open_request(self, client, form_data):
        _submit(client, form_data)
        _submit(client, {**form_data, 'name': 'บริษัท แก้ชื่อ จำกัด'})
        req = TaxInvoiceRequest.objects.get()
        assert req.name == 'บริษัท แก้ชื่อ จำกัด' and 'ส่งข้อมูลใหม่' in req.staff_note


@pytest.mark.django_db
class TestMatching:
    def test_match_on_submit_fills_customer(self, client, form_data):
        inv = InvoiceFactory(platform_order_id='2510ABC', doc_type='RECEIPT')
        _submit(client, form_data)
        req = TaxInvoiceRequest.objects.get()
        inv.refresh_from_db()
        assert req.status == 'MATCHED' and list(req.invoices.all()) == [inv]
        assert inv.tax_invoice_requested
        assert inv.vendor.tax_id == '0105512345678' and inv.vendor.branch_number == '00001'
        assert inv.vendor.company_id == inv.company_id and 'กรุงเทพมหานคร 10110' in inv.vendor.address

    def test_cancelled_and_quotation_skipped(self, client, form_data):
        InvoiceFactory(platform_order_id='2510ABC', status='CANCELLED')
        InvoiceFactory(platform_order_id='2510ABC', doc_type='QUOTATION')
        _submit(client, form_data)
        assert TaxInvoiceRequest.objects.get().status == 'NEW'

    def test_existing_customer_reused_not_changed(self, client, form_data):
        inv = InvoiceFactory(platform_order_id='2510ABC')
        old = Vendor.objects.create(company=inv.company, name='ชื่อเดิม', tax_id='0105512345678',
                                    branch_number='00001', phone='020000000')
        _submit(client, form_data)
        inv.refresh_from_db()
        old.refresh_from_db()
        assert inv.vendor == old and old.name == 'ชื่อเดิม' and old.phone == '020000000'

    def test_hand_set_customer_kept(self, client, form_data, vendor):
        inv = InvoiceFactory(platform_order_id='2510ABC', company=vendor.company, vendor=vendor)
        _submit(client, form_data)
        inv.refresh_from_db()
        assert inv.vendor == vendor and inv.tax_invoice_requested

    def test_rematch_after_import(self, client, form_data):
        _submit(client, form_data)
        inv = InvoiceFactory(platform_order_id='2510ABC')
        assert rematch_open_requests() == 1
        assert TaxInvoiceRequest.objects.get().status == 'MATCHED'
        inv.refresh_from_db()
        assert inv.vendor is not None

    def test_resubmit_after_match_moves_customer(self, client, form_data):
        inv = InvoiceFactory(platform_order_id='2510ABC')
        _submit(client, form_data)
        _submit(client, {**form_data, 'tax_id': '1234567890123', 'customer_type': 'PERSON'})
        inv.refresh_from_db()
        assert inv.vendor.tax_id == '1234567890123' and inv.vendor.branch_number == ''


@pytest.mark.django_db
class TestPortals:
    def test_staff_login_goes_to_portal(self, client, staff_member):
        staff_member.set_password('pw12345!')
        staff_member.save()
        resp = client.post('/login/', {'username': staff_member.username, 'password': 'pw12345!'})
        assert resp['Location'].endswith('/staff/')

    def test_staff_blocked_from_accounting(self, client, staff_member):
        client.force_login(staff_member)
        for url in ('/invoices/', '/dashboard/', '/invoices/tax-requests/', '/purchases/'):
            resp = client.get(url)
            assert resp.status_code == 302 and resp['Location'].endswith('/staff/'), url

    def test_staff_can_list_but_not_change(self, client, staff_member, form_data):
        _submit(client, form_data)
        req = TaxInvoiceRequest.objects.get()
        client.force_login(staff_member)
        assert client.get('/staff/').status_code == 200
        body = client.get('/staff/tax-requests/?q=2510').content.decode()
        assert '2510ABC' in body and 'Match อีกครั้ง' not in body
        detail = client.get(f'/staff/tax-requests/{req.pk}/').content.decode()
        assert 'name="staff_note"' not in detail
        assert client.post(f'/staff/tax-requests/{req.pk}/', {'status': 'ISSUED'}).status_code == 403
        req.refresh_from_db()
        assert req.status == 'NEW'

    def test_accounting_can_update(self, auth_client, user, form_data, client):
        _submit(client, form_data)
        req = TaxInvoiceRequest.objects.get()
        auth_client.post(f'/invoices/tax-requests/{req.pk}/', {'status': 'ISSUED', 'staff_note': 'ส่งอีเมลแล้ว'})
        req.refresh_from_db()
        assert req.status == 'ISSUED' and req.updated_by == user

    def test_staff_downloads(self, client, staff_member, form_data):
        _submit(client, form_data)
        client.force_login(staff_member)
        resp = client.get('/staff/tax-requests/?status=NEW&export=xlsx')
        assert resp['Content-Type'].startswith('application/vnd.openxmlformats')
        resp = client.get('/staff/tax-requests/?export=pdf')
        assert resp['Content-Type'] == 'application/pdf' and resp.content.startswith(b'%PDF')

    def test_staff_downloads_matched_tax_invoice_pdf(self, client, staff_member, form_data):
        inv = InvoiceFactory(platform_order_id='2510ABC', doc_type='RECEIPT', status='UNPRINTED')
        other = InvoiceFactory(platform_order_id='OTHER')
        _submit(client, form_data)
        req = TaxInvoiceRequest.objects.get()
        client.force_login(staff_member)
        pdf_url = f'/staff/tax-requests/{req.pk}/invoice/{inv.pk}/pdf/'
        body = client.get(f'/staff/tax-requests/{req.pk}/').content.decode()
        assert pdf_url in body and '/edit' not in body
        assert pdf_url in client.get('/staff/tax-requests/').content.decode()

        resp = client.get(pdf_url)
        assert resp['Content-Type'] == 'application/pdf' and resp.content.startswith(b'%PDF')
        # Staff only view: the document is not marked printed
        inv.refresh_from_db()
        assert not inv.is_printed and inv.status == 'UNPRINTED'
        # Only documents matched to this request
        assert client.get(f'/staff/tax-requests/{req.pk}/invoice/{other.pk}/pdf/').status_code == 404

    def test_accounting_list(self, auth_client, form_data, client):
        _submit(client, form_data)
        resp = auth_client.get('/invoices/tax-requests/')
        assert resp.status_code == 200 and '2510ABC' in resp.content.decode()

    def test_portal_requires_login(self, client):
        assert client.get('/staff/').status_code == 302


@pytest.mark.django_db
def test_login_returns_to_next(client, staff_member):
    assert client.get('/staff/')['Location'] == '/staff/login/?next=/staff/'
    staff_member.set_password('pw12345!')
    staff_member.save()
    resp = client.post('/login/', {'username': staff_member.username, 'password': 'pw12345!',
                                   'next': '/staff/tax-requests/'})
    assert resp['Location'] == '/staff/tax-requests/'
    resp = client.post('/login/', {'username': staff_member.username, 'password': 'pw12345!',
                                   'next': 'https://evil.example/'})
    assert resp['Location'].endswith('/staff/')


@pytest.mark.django_db
class TestPostcodeLookup:
    def test_no_login_needed_and_lists_every_place(self, client):
        r = client.get(URL + 'postcode/', {'code': '10110'})
        assert r.status_code == 200
        names = {x['subdistrict'] for x in r.json()['results']}
        assert {'คลองเตย', 'คลองตัน'} <= names
        assert all(x['province'] == 'กรุงเทพมหานคร' for x in r.json()['results'])

    @pytest.mark.parametrize('code', ['99999', '1011', 'abcde', ''])
    def test_unknown_or_bad_code_is_empty(self, client, code):
        assert client.get(URL + 'postcode/', {'code': code}).json() == {'results': []}

    def test_admin_staff_may_use_it(self, client, staff_member):
        client.force_login(staff_member)
        r = client.get(URL + 'postcode/', {'code': '50000'})
        assert r.status_code == 200 and r.json()['results']

    def test_form_has_autofill(self, client):
        html = client.get(URL).content.decode()
        assert 'pc-picks' in html and 'postcode/' in html
