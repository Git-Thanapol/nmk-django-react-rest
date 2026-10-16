from django import template
from pybaht import bahttext

register = template.Library()

@register.filter(name='bahttext')
def to_bahttext(value):
    """
    Converts a number to Thai Baht text.
    Usage: {{ 100.50|bahttext }} -> หนึ่งร้อยบาทห้าสิบสตางค์
    """
    try:
        # bahttext library expects a float or decimal
        return bahttext(float(value))
    except (ValueError, TypeError):
        return value

# English line printed under each Thai label on sales/credit note PDFs (ticket #12)
DOC_LABELS_EN = {
    # Document titles
    'ใบเสนอราคา': 'QUOTATION',
    'ใบแจ้งหนี้': 'INVOICE',
    'ใบส่งของ': 'DELIVERY ORDER',
    'ใบรับเงินมัดจำ / ใบกำกับภาษี': 'DEPOSIT RECEIPT / TAX INVOICE',
    'ใบเสร็จรับเงิน / ใบกำกับภาษี': 'RECEIPT / TAX INVOICE',
    'ใบเสร็จรับเงิน / ใบกำกับภาษีอย่างย่อ': 'RECEIPT / ABBREVIATED TAX INVOICE',
    'ใบลดหนี้ / ใบกำกับภาษี': 'CREDIT NOTE / TAX INVOICE',
    # Customer / vendor box
    'รหัสลูกค้า': 'Customer Code', 'นามลูกค้า': 'Customer Name', 'ที่อยู่': 'Address',
    'เลขผู้เสียภาษี': 'Tax ID', 'สาขา': 'Branch', 'หมายเหตุ': 'Remark',
    # Document box
    'วันที่': 'Date', 'เลขที่ใบกำกับภาษี': 'Tax Invoice No.', 'เลขที่ใบเสนอราคา': 'Quotation No.',
    'เลขที่ใบแจ้งหนี้': 'Invoice No.', 'เลขที่ใบส่งของ': 'Delivery Order No.', 'เลขที่ใบรับคืน': 'Return No.',
    'เลขที่ใบลดหนี้': 'Credit Note No.', 'พนักงานขาย': 'Salesperson', 'ผู้เสนอราคา': 'Quoted by',
    'เงื่อนไขการชำระเงิน': 'Payment Terms', 'วันที่ครบกำหนด': 'Due Date', 'อ้างอิง': 'Reference',
    'ตามใบกำกับเลขที่': 'Ref. Tax Invoice No.', 'ตามใบกำกับลงวันที่': 'Ref. Tax Invoice Date',
    # Item table
    'ลำดับ': 'No.', 'รหัสสินค้า': 'Code', 'รายการ': 'Description', 'จำนวน': 'Qty.',
    'หน่วยละ': 'Unit Price', 'ส่วนลด': 'Discount', 'จำนวนเงิน': 'Amount',
    # Totals
    'รวมเป็นเงิน': 'Sub Total', 'ยอดเงินสุทธิ': 'Net Total',
    'ยอดรวมตามใบกำกับเดิม': 'Original Invoice Value', 'ยอดรวมตามใบกำกับที่ถูกต้อง': 'Correct Value',
    'คงเหลือที่เป็นผลต่าง': 'Difference',
    # Remarks and payment
    'ถ้าข้อมูลไม่ถูกต้อง โปรดแจ้งภายใน 7 วัน หลังได้รับบิล มิฉะนั้นจะถือว่าสมบูรณ์':
        'Please notify us of any error within 7 days of receipt, otherwise this bill is deemed correct.',
    'ชำระโดย': 'Paid by', 'เงินสด': 'Cash', 'เงินโอน': 'Transfer', 'คูปองและอื่นๆ': 'Coupon / Others',
    # Signatures
    'ผู้สั่งซื้อสินค้า': 'Ordered by', 'ผู้ตรวจสอบ': 'Checked by', 'ผู้อนุมัติ': 'Approved by',
    'ผู้รับสินค้า': 'Received by', 'ผู้ส่งสินค้า': 'Delivered by', 'ผู้รับเงิน': 'Collected by',
    'ผู้ส่งคืนสินค้า': 'Returned by', 'ผู้รับคืนสินค้า': 'Return Received by',
}


@register.filter(name='en')
def to_english(label):
    """English for a Thai document label: {{ 'วันที่'|en }} -> Date. Unknown labels give ''."""
    label = str(label)
    if label.startswith('ภาษีมูลค่าเพิ่ม'):
        return 'VAT' + label[len('ภาษีมูลค่าเพิ่ม'):]
    return DOC_LABELS_EN.get(label, '')
