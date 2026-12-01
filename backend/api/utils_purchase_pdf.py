"""
Purchase PDF import: Gemini reads a vendor tax invoice PDF (any layout) and
the result becomes a PurchaseOrder in PENDING_REVIEW status.

Pending orders have no PurchaseItems — the extracted lines live in
PurchaseOrder.extracted_data and are shown to staff as hints on the review
form. Items (and therefore stock) are created only when staff confirm.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction

from .models import PurchaseAttachment, PurchaseOrder, Vendor
from .utils_llm import LLMUnavailable, _get_client

log = logging.getLogger(__name__)

_MODEL = "gemini-3-flash-preview"

_EXTRACT_PROMPT = """อ่านใบกำกับภาษี/ใบเสร็จรับเงิน (เอกสารซื้อเข้า) แล้วตอบเป็น JSON object เดียวเท่านั้น:
{"vendor_name": str, "vendor_tax_id": str (13 หลัก ไม่มีขีด), "vendor_branch": str, "vendor_address": str,
 "invoice_number": str, "invoice_date": "YYYY-MM-DD" (ค.ศ.; ถ้าเป็น พ.ศ. ให้ลบ 543),
 "buyer_name": str, "buyer_tax_id": str,
 "items": [{"description": str, "quantity": number, "unit_price": number, "discount": number, "amount": number}],
 "total": number, "discount": number, "pre_vat_amount": number, "vat_amount": number, "net_amount": number}
- unit_price คือราคาต่อหน่วยตามที่พิมพ์ในเอกสาร (ก่อนหักส่วนลด)
- ตัวเลขเป็น number ไม่มีคอมม่า ถ้าไม่พบให้ใส่ null"""

_CENT = Decimal('0.01')


class ExtractionError(Exception):
    """PDF could not be read into a usable purchase document."""


def _dec(val) -> Decimal:
    if val is None or val == '':
        return Decimal('0')
    try:
        return Decimal(str(val).replace(',', '').strip())
    except (InvalidOperation, ValueError):
        return Decimal('0')


def _parse_date(val) -> date | None:
    if not val:
        return None
    try:
        d = datetime.strptime(str(val).strip()[:10], '%Y-%m-%d').date()
    except ValueError:
        return None
    return d.replace(year=d.year - 543) if d.year > 2400 else d


def extract_pdf(pdf_bytes: bytes) -> dict:
    """Send the PDF to Gemini and return the raw extracted dict. Raises LLMUnavailable/ExtractionError."""
    from google.genai import types

    client = _get_client()
    try:
        response = client.models.generate_content(
            model=_MODEL,
            config=types.GenerateContentConfig(response_mime_type='application/json'),
            contents=[types.Part.from_bytes(data=pdf_bytes, mime_type='application/pdf'), _EXTRACT_PROMPT],
        )
        data = json.loads(response.text)
    except json.JSONDecodeError as exc:
        raise ExtractionError('AI ตอบกลับไม่ใช่ JSON') from exc
    except Exception as exc:
        log.warning('Gemini purchase PDF extraction error: %s', exc)
        raise LLMUnavailable(str(exc)) from exc

    # Gemini sometimes wraps the object in a list
    if isinstance(data, list):
        data = data[0] if data else {}
    if not isinstance(data, dict):
        raise ExtractionError('AI ตอบกลับรูปแบบไม่ถูกต้อง')
    return data


def normalize(data: dict) -> dict:
    """
    Turn raw extraction into PurchaseOrder header values.

    VAT mode is decided from the numbers, not from the model's opinion:
    gross − discount lands on net_amount when prices include VAT,
    and on pre_vat_amount when they don't.
    """
    invoice_number = str(data.get('invoice_number') or '').strip()
    if not invoice_number:
        raise ExtractionError('ไม่พบเลขที่ใบกำกับในเอกสาร')

    items = []
    for it in data.get('items') or []:
        qty = _dec(it.get('quantity'))
        items.append({
            'description': str(it.get('description') or '').strip(),
            'quantity': int(qty) if qty > 0 else 1,
            'unit_price': str(_dec(it.get('unit_price')).quantize(_CENT)),
        })

    gross = sum((Decimal(i['unit_price']) * i['quantity'] for i in items), Decimal('0'))
    discount = _dec(data.get('discount'))
    net = _dec(data.get('net_amount'))
    pre_vat = _dec(data.get('pre_vat_amount'))
    vat = _dec(data.get('vat_amount'))
    after_discount = gross - discount

    if net and pre_vat:
        tax_include = abs(after_discount - net) <= abs(after_discount - pre_vat)
    else:
        tax_include = True
    base = net if tax_include else pre_vat
    if base:
        # Absorb rounding so header totals match the document exactly
        discount = max(gross - base, Decimal('0'))

    return {
        'invoice_number': invoice_number[:100],
        'invoice_date': _parse_date(data.get('invoice_date')),
        'vendor_name': str(data.get('vendor_name') or '').strip()[:200],
        'vendor_tax_id': re.sub(r'\D', '', str(data.get('vendor_tax_id') or ''))[:20],
        'vendor_address': str(data.get('vendor_address') or '').strip(),
        'vendor_branch': parse_branch(data.get('vendor_branch')),
        'items': items,
        'subtotal': gross.quantize(_CENT),
        'discount_amount': discount.quantize(_CENT),
        'tax_include': tax_include,
        'tax_amount': vat.quantize(_CENT),
        'total_amount': (net or after_discount).quantize(_CENT),
    }


def parse_branch(value) -> str:
    """'สาขาที่ 00055' -> '00055'; head office / missing -> ''."""
    digits = re.sub(r'\D', '', str(value or ''))
    if not digits or int(digits) == 0:
        return ''
    return digits[-5:].zfill(5)


def find_or_create_vendor(company, name: str, tax_id: str, branch: str = '') -> Vendor:
    """Match by tax ID + branch first, then by name; create when not found."""
    if tax_id:
        same = Vendor.objects.filter(tax_id=tax_id, branch_number=branch)
        vendor = same.filter(company=company).first() or same.filter(company__isnull=True).first()
        if vendor:
            return vendor
    name = name or f'ผู้ขาย {tax_id}'.strip()
    vendor = Vendor.objects.filter(company=company, name=name).first()
    if vendor:
        return vendor
    return Vendor.objects.create(company=company, name=name, tax_id=tax_id or None, branch_number=branch)


def find_duplicate(company, vendor_tax_id: str, vendor_name: str, invoice_number: str):
    qs = PurchaseOrder.objects.filter(company=company, vendor_invoice_number=invoice_number).exclude(status='CANCELLED')
    if vendor_tax_id:
        qs = qs.filter(vendor__tax_id=vendor_tax_id)
    elif vendor_name:
        qs = qs.filter(vendor__name=vendor_name)
    return qs.first()


def create_pending_order(company, user, header: dict, pdf_file) -> PurchaseOrder:
    """Create the PENDING_REVIEW order and attach the source PDF."""
    with transaction.atomic():
        vendor = find_or_create_vendor(company, header['vendor_name'], header['vendor_tax_id'],
                                       header.get('vendor_branch', ''))
        po = PurchaseOrder(
            company=company,
            vendor=vendor,
            created_by=user,
            po_number=header['invoice_number'],
            vendor_invoice_number=header['invoice_number'],
            status='PENDING_REVIEW',
            tax_include=header['tax_include'],
            subtotal=header['subtotal'],
            discount_amount=header['discount_amount'],
            tax_amount=header['tax_amount'],
            total_amount=header['total_amount'],
            extracted_data={'items': header['items']},
        )
        if header['invoice_date']:
            po.order_date = header['invoice_date']
        po.save()
        PurchaseAttachment.objects.create(purchase_order=po, file=pdf_file)
    return po


def process_pdf(company, user, pdf_bytes: bytes, pdf_file) -> dict:
    """Process one PDF. Returns a log entry dict: {status, message, po_id?}."""
    try:
        header = normalize(extract_pdf(pdf_bytes))
    except (ExtractionError, LLMUnavailable) as exc:
        return {'status': 'FAILED', 'message': f'อ่านไฟล์ไม่สำเร็จ: {exc}'}

    dup = find_duplicate(company, header['vendor_tax_id'], header['vendor_name'], header['invoice_number'])
    if dup:
        return {
            'status': 'DUPLICATE',
            'message': f"ใบซ้ำ: {header['invoice_number']} ({dup.vendor.name}) มีในระบบแล้ว — ไม่ได้สร้างรายการ",
            'po_id': dup.id,
        }

    po = create_pending_order(company, user, header, pdf_file)
    return {
        'status': 'CREATED',
        'message': f"สร้างรายการรอตรวจสอบ {po.po_number} ({po.vendor.name}) {len(header['items'])} รายการ",
        'po_id': po.id,
    }
