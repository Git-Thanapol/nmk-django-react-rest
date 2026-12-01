from decimal import Decimal
from io import BytesIO

import openpyxl
import pytest
from django.contrib.auth.models import Group

from api.models import PurchaseItem, VatOrderBuy, VatOrderBuyItem, VatOrderSale, VatOrderSaleItem
from api.utils_tax_request import STAFF_GROUP
from .factories import ProductFactory, PurchaseOrderFactory, UserFactory


@pytest.fixture
def staff_client(client, db):
    u = UserFactory()
    u.groups.add(Group.objects.get(name=STAFF_GROUP))
    client.force_login(u)
    return client


@pytest.fixture
def vat_data(db):
    kit = VatOrderBuy.objects.create(document_no='B1', supplier_name='P Aun/kit')
    plain = VatOrderBuy.objects.create(document_no='B2', supplier_name='Wave')
    for sn, name, doc in [('S1', 'iPhone 17', kit), ('S2', 'iPhone 17', kit), ('S3', 'iPad', kit), ('S4', 'iPhone 17', plain)]:
        VatOrderBuyItem.objects.create(vat_order=doc, serial_no=sn, product_name=name, purchase_price=Decimal('100'))
    sale = VatOrderSale.objects.create(document_no='X1')
    for sn in ('S1', 'S3'):
        VatOrderSaleItem.objects.create(vat_order=sale, serial_no=sn, product_name='x')


def _rows(resp):
    ws = openpyxl.load_workbook(BytesIO(resp.content)).active
    return [r for r in ws.iter_rows(min_row=5, values_only=True)]


@pytest.mark.django_db
class TestPurchases:
    def test_list_shows_sold_and_attachments(self, staff_client, company):
        po = PurchaseOrderFactory(company=company, po_number='PO-77')
        it = PurchaseItem.objects.create(purchase_order=po, product=ProductFactory(company=company, name='Galaxy'),
                                         quantity=5, unit_cost=Decimal('10'))
        PurchaseItem.objects.filter(pk=it.pk).update(remaining_quantity=2)
        body = staff_client.get('/staff/purchases/?q=Galaxy').content.decode()
        assert 'PO-77' in body and '3 / 5' in body
        assert 'name="csrfmiddlewaretoken"' not in body  # nothing to submit

    def test_excel_rows_per_item(self, staff_client, company):
        po = PurchaseOrderFactory(company=company, po_number='PO-78')
        PurchaseItem.objects.create(purchase_order=po, product=ProductFactory(company=company), quantity=4, unit_cost=Decimal('5'))
        rows = _rows(staff_client.get('/staff/purchases/?export=xlsx'))
        row = [r for r in rows if r[1] == 'PO-78'][0]
        assert row[8:11] == (4, 0, 4)

    def test_pdf(self, staff_client, company):
        PurchaseOrderFactory(company=company)
        resp = staff_client.get('/staff/purchases/?export=pdf')
        assert resp.content.startswith(b'%PDF')


@pytest.mark.django_db
class TestVat:
    def test_buy_summary_vat_only_by_default(self, staff_client, vat_data):
        body = staff_client.get('/staff/vat-buy-summary/').content.decode()
        assert 'P Aun/kit' in body and '>Wave<' not in body
        assert 'ขายแล้ว' in body and 'ยังไม่ขาย' in body

    def test_buy_summary_excel(self, staff_client, vat_data):
        rows = _rows(staff_client.get('/staff/vat-buy-summary/?vat_status=all&export=xlsx'))
        assert {r[4]: r[9] for r in rows} == {'S1': 'ขายแล้ว', 'S2': 'ยังไม่ขาย', 'S3': 'ขายแล้ว', 'S4': 'ยังไม่ขาย'}

    def test_stock_by_model(self, staff_client, vat_data):
        resp = staff_client.get('/staff/vat-stock/')
        rows = {m['name']: (m['bought'], m['sold'], len(m['remaining'])) for m in resp.context['rows']}
        assert rows == {'iPhone 17': (2, 1, 1), 'iPad': (1, 1, 0)}
        has = staff_client.get('/staff/vat-stock/?stock=has').context['rows']
        assert [m['name'] for m in has] == ['iPhone 17']
        none = staff_client.get('/staff/vat-stock/?stock=none').context['rows']
        assert [m['name'] for m in none] == ['iPad']


@pytest.mark.django_db
def test_staff_cannot_use_accounting_vat_pages(staff_client):
    for url in ('/vat-tracking/', '/vat-buy-summary/', '/api/vat/report/', '/purchases/'):
        assert staff_client.get(url)['Location'].endswith('/staff/'), url


@pytest.mark.django_db
class TestStaffLogin:
    @pytest.fixture
    def member(self):
        u = UserFactory()
        u.set_password('pw12345!')
        u.save()
        u.groups.add(Group.objects.get(name=STAFF_GROUP))
        return u

    def test_portal_sends_logged_out_users_to_staff_login(self, client):
        assert client.get('/staff/purchases/')['Location'] == '/staff/login/?next=/staff/purchases/'
        body = client.get('/staff/login/').content.decode()
        assert 'NMK Staff' in body and 'เข้าสู่ระบบสำหรับพนักงานแอดมิน' in body

    def test_login_lands_on_staff_home_or_next(self, client, member):
        resp = client.post('/staff/login/', {'username': member.username, 'password': 'pw12345!'})
        assert resp['Location'].endswith('/staff/')
        client.logout()
        resp = client.post('/staff/login/', {'username': member.username, 'password': 'pw12345!', 'next': '/staff/vat-stock/'})
        assert resp['Location'] == '/staff/vat-stock/'

    def test_bad_password_and_unsafe_next(self, client, member):
        body = client.post('/staff/login/', {'username': member.username, 'password': 'nope'}).content.decode()
        assert 'ไม่ถูกต้อง' in body
        resp = client.post('/staff/login/', {'username': member.username, 'password': 'pw12345!', 'next': 'https://evil.example/'})
        assert resp['Location'].endswith('/staff/')

    def test_logout_returns_to_staff_login(self, client, member):
        client.force_login(member)
        assert client.get('/staff/logout/')['Location'].endswith('/staff/login/')
        assert client.get('/staff/')['Location'].startswith('/staff/login/')
