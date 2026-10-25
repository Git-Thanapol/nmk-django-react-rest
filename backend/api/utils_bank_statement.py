"""Bank statement PDFs → transactions (ticket #24).

Reads the text of SCB, SCB business (Historical Statement), KBANK, BBL and TTB statement PDFs.
Each row keeps the bank's own code, channel and description; money in/out is decided from the
running balance, as the old Google Colab/Apps Script tools did.
"""
import base64
import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, time, timedelta
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction as db_transaction
from django.db.models import Max

BANK_SCB, BANK_SCB_CORP, BANK_KBANK, BANK_BBL, BANK_TTB = 'SCB', 'SCB_CORP', 'KBANK', 'BBL', 'TTB'
BANK_NAMES = {
    BANK_SCB: 'ไทยพาณิชย์ (SCB)', BANK_SCB_CORP: 'ไทยพาณิชย์ นิติบุคคล (SCB Business)',
    BANK_KBANK: 'กสิกรไทย (KBANK)', BANK_BBL: 'กรุงเทพ (BBL)', BANK_TTB: 'ทีทีบี (TTB)',
}
# Codes that mean money in when the balance cannot tell
DEPOSIT_CODES = {'X1', 'C1', 'TRF FR OTH BK'}
DEPOSIT_WORDS = ('รับโอน', 'ฝาก', 'รับเงิน', 'เงินโอนเข้า', 'ดอกเบี้ย')
THAI_MONTHS = {
    'ม.ค.': 1, 'ก.พ.': 2, 'มี.ค.': 3, 'เม.ย.': 4, 'พ.ค.': 5, 'มิ.ย.': 6,
    'ก.ค.': 7, 'ส.ค.': 8, 'ก.ย.': 9, 'ต.ค.': 10, 'พ.ย.': 11, 'ธ.ค.': 12,
}
MONEY = r'-?[\d,]+\.\d{2}'


class StatementError(Exception):
    """A file that cannot be read; the message is shown to the user."""


def clean_thai(text):
    """Fix Thai vowels and tone marks that PDF text extraction splits or reorders."""
    if not text:
        return ''
    import unicodedata
    t = unicodedata.normalize('NFC', str(text))
    t = t.replace('\u0e40\u0e40', '\u0e41')
    t = re.sub(r'\u0e4d([\u0e48-\u0e4c])\u0e32', '\\1\u0e33', t)
    t = re.sub(r'([\u0e48-\u0e4c])\u0e4d\u0e32', '\\1\u0e33', t)
    t = t.replace('\u0e4d\u0e32', '\u0e33')
    t = re.sub(r'\u0e33([\u0e48-\u0e4c])', '\\1\u0e33', t)
    t = re.sub(r'([\u0e48-\u0e4c])([\u0e31\u0e34-\u0e37\u0e47])', r'\2\1', t)
    t = re.sub(r'([\u0e48-\u0e4c])([\u0e38-\u0e3a])', r'\2\1', t)
    t = re.sub(r'([\u0e31\u0e34-\u0e3a\u0e47-\u0e4e])\1+', r'\1', t)
    t = re.sub(r'[\u200b-\u200d\ufeff]', '', t)
    return re.sub(r'\s+', ' ', t).strip()


def money(s):
    try:
        return Decimal(str(s).replace(',', '').replace('+', ''))
    except (InvalidOperation, ValueError):
        return None


def _year(y):
    y = int(y)
    if y < 100:  # 2-digit: 26 = 2026, 69 = 2569
        y += 2500 if y > 50 else 2000
    return y - 543 if y >= 2400 else y


def parse_date(s):
    s = s.strip()
    for th, m in THAI_MONTHS.items():
        if th in s:
            d, y = s.replace(th, ' ').split()
            return date(_year(y), m, int(d))
    d, m, y = re.split(r'[-/]', s)
    return date(_year(y), int(m), int(d))


def parse_time(s):
    if not s:
        return None
    parts = [int(p) for p in s.split(':')]
    return time(*parts)


def digits(s):
    return re.sub(r'\D', '', s or '')


# ─── Reading a file ──────────────────────────────────────────────────────────

@dataclass
class Row:
    date: date
    time: time = None
    code: str = ''
    channel: str = ''
    cheque: str = ''
    amount: Decimal = None   # unsigned, unless the bank prints a sign
    signed: bool = False     # amount carries the direction (TTB +/-)
    balance: Decimal = None
    description: str = ''
    extra: list = field(default_factory=list)
    withdrawal: Decimal = None
    deposit: Decimal = None


@dataclass
class Statement:
    bank: str
    account_number: str = ''     # digits only; may be partly masked (x)
    account_name: str = ''
    period_start: date = None
    period_end: date = None
    opening_balance: Decimal = None
    rows: list = field(default_factory=list)
    stated_totals: dict = field(default_factory=dict)   # {'deposit': (count, amount), 'withdrawal': ...}
    warnings: list = field(default_factory=list)


def pdf_pages(data, passwords=()):
    """Text lines per page. Tries each password for a locked file."""
    import pdfplumber
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    last_err = None
    for pw in ['', *[p for p in passwords if p]]:
        try:
            with pdfplumber.open(io.BytesIO(data), password=pw) as pdf:
                return [(page.extract_text() or '').split('\n') for page in pdf.pages], pw
        except PDFPasswordIncorrect as e:
            last_err = e
        except Exception as e:  # pdfminer raises many types for a damaged file
            if 'password' in str(e).lower() or type(e).__name__ == 'PdfminerException' and not str(e):
                last_err = e
                continue
            raise StatementError(f'อ่านไฟล์ PDF ไม่ได้ ({type(e).__name__})') from e
    raise StatementError('ไฟล์ล็อกรหัสผ่าน และรหัสที่บันทึกไว้เปิดไม่ได้ กรุณาใส่รหัสของไฟล์นี้') from last_err


def detect_bank(text):
    if 'Historical Statement' in text and ('SCB' in text or 'ไทยพาณิชย์' in text):
        return BANK_SCB_CORP
    if re.search(r'K BIZ|K PLUS|K-Cyber|KBank|กสิกร|DD\.048', text) and re.search(r'^\d{2}-\d{2}-\d{2}\s', text, re.M):
        return BANK_KBANK
    if re.search(r'ttb|TMBThanachart|ทหารไทยธนชาต|ทีทีบี', text, re.I):
        return BANK_TTB
    if re.search(r'Bangkok Bank|ธนาคารกรุงเทพ|BBL', text):
        return BANK_BBL
    if re.search(r'SCB|ไทยพาณิชย์|Siam Commercial', text, re.I):
        return BANK_SCB
    return ''


ACCOUNT_RE = re.compile(r'(?:เลขที่บัญชี(?:เงินฝาก)?|Account\s*(?:No\.?|Number))\s*:?\s*([\dXx][\dXx\- ]{8,16}[\dXx])')
NAME_RE = re.compile(r'ชื่อบัญชี\s*:?\s*(.+?)(?:\s+(?:เลขที่|Account|$))')
PERIOD_RE = re.compile(r'(\d{2}/\d{2}/\d{4})\s*-\s*(\d{2}/\d{2}/\d{4})')
FOOTER_RE = re.compile(r'ยอดยกไป|Carried Forward|จำนวนเงินนำเข้า|จำนวนเงินที่หัก|Total (?:Credit|Debit)|รวมถอนเงิน|รวมฝากเงิน'
                       r'|หน้าที่|PAGE|เอกสารนี้|สอบถาม|ออกโดย|Contact Center|authorized person|^\)?[\w.\-]+\($|^FDPBK$'
                       r'|รายการ \(Items?\)')
HEADER_RE = re.compile(r'วันที่มีผล|Date/Time|^วันที่\s|^วัน/เวลา|Cheque No|Description$')


def _header_info(st, text):
    m = ACCOUNT_RE.search(text)
    if m:
        st.account_number = re.sub(r'[^\dXx]', '', m.group(1)).lower()
    m = NAME_RE.search(text)
    if m:
        st.account_name = clean_thai(m.group(1))
    m = PERIOD_RE.search(text)
    if m:
        st.period_start, st.period_end = parse_date(m.group(1)), parse_date(m.group(2))
    else:
        s = re.search(r'เริ่ม\s*\(Start\)\s*:?\s*(\d{2}/\d{2}/\d{4})', text)
        e = re.search(r'สิ้นสุด\s*\(End\)\s*:?\s*(\d{2}/\d{2}/\d{4})', text)
        if s and e:
            st.period_start, st.period_end = parse_date(s.group(1)), parse_date(e.group(1))


KBANK_ROW = re.compile(rf'^(\d{{2}}-\d{{2}}-\d{{2,4}})\s+(\d{{2}}:\d{{2}})\s+(.*?)\s+({MONEY})\s+({MONEY})\s*(.*)$')
KBANK_CHANNELS = [r'K BIZ', r'K PLUS', r'K-Cyber', r'PromptPay', r'ATM', r'EDC/K SHOP', r'Internet/Mobile\s+\S+',
                  r'โอนเข้า/หักบัญชีอัตโนมัติ', r'เคาน์เตอร์\S*', r'Counter']
SCB_CORP_ROW = re.compile(rf'^(\d{{2}}/\d{{2}}/\d{{4}})\s+(\d{{2}}:\d{{2}})\s+(\S+)\s+(\S+)\s+(?:(\d+)\s+)?({MONEY})\s+({MONEY})\s*(.*)$')
SCB_ROW = re.compile(rf'^(\d{{2}}/\d{{2}}/\d{{2,4}})\s+(\d{{2}}:\d{{2}})\s+(\S+)\s+(\S+)\s+({MONEY})\s+({MONEY})\s*(.*)$')
BBL_ROW = re.compile(rf'^(\d{{2}}/\d{{2}}/\d{{2,4}})\s+(.*?)\s+({MONEY})\s+({MONEY})\s*(.*)$')
TTB_ROW = re.compile(rf'^(\d{{1,2}}\s+\S+\s+\d{{2,4}})\s+(\d{{2}}:\d{{2}})\s+(.*?)\s+(\S+)\s+([+-]{MONEY.lstrip("-?")})\s+({MONEY})\s*(.*)$')
BF_RE = re.compile(rf'ยอดยกมา|Balance Forward|BALANCE BROUGHT FORWARD|\bB/F\b', re.I)


def _match_row(bank, line):
    if bank == BANK_KBANK:
        m = KBANK_ROW.match(line)
        if not m:
            return None
        d, t, code, amt, bal, rest = m.groups()
        channel, desc = '', rest
        for p in KBANK_CHANNELS:
            cm = re.match(rf'^({p})\s*(.*)$', rest)
            if cm:
                channel, desc = cm.group(1), cm.group(2)
                break
        return Row(parse_date(d), parse_time(t), code, channel, '', money(amt), False, money(bal), desc)
    if bank == BANK_SCB_CORP:
        m = SCB_CORP_ROW.match(line)
        if not m:
            return None
        d, t, code, channel, cheque, amt, bal, desc = m.groups()
        return Row(parse_date(d), parse_time(t), code, channel, cheque or '', money(amt), False, money(bal), desc)
    if bank == BANK_SCB:
        m = SCB_ROW.match(line)
        if not m:
            return None
        d, t, code, channel, amt, bal, desc = m.groups()
        return Row(parse_date(d), parse_time(t), code, channel, '', money(amt), False, money(bal), desc)
    if bank == BANK_BBL:
        m = BBL_ROW.match(line)
        if not m:
            return None
        d, code, amt, bal, channel = m.groups()
        return Row(parse_date(d), None, code, channel, '', money(amt), False, money(bal), '')
    if bank == BANK_TTB:
        m = TTB_ROW.match(line)
        if not m:
            return None
        d, t, code, channel, amt, bal, desc = m.groups()
        return Row(parse_date(d), parse_time(t), code, channel, '', money(amt), True, money(bal), desc)
    return None


def _stated_totals(st, text):
    flat = re.sub(r'\s+', ' ', text)
    if st.bank == BANK_KBANK:
        for key, word in (('withdrawal', 'รวมถอนเงิน'), ('deposit', 'รวมฝากเงิน')):
            m = re.search(rf'{word}\s+(\d+)\s+รายการ\s+({MONEY})', flat)
            if m:
                st.stated_totals[key] = (int(m.group(1)), money(m.group(2)))
    elif st.bank == BANK_SCB_CORP:
        for key, word in (('deposit', 'จำนวนเงินนำเข้าบัญชีทั้งหมด'), ('withdrawal', 'จำนวนเงินที่หักบัญชีทั้งหมด')):
            m = re.search(rf'{word}\s+(\d+)\s+รายการ\s*\(Items?\)\s+({MONEY})', flat)
            if m:
                st.stated_totals[key] = (int(m.group(1)), money(m.group(2)))


def parse_statement(pages):
    """Text lines per page → Statement with money in/out filled."""
    text = '\n'.join('\n'.join(p) for p in pages)
    bank = detect_bank(text)
    if not bank:
        raise StatementError('ไม่รู้จักรูปแบบ statement ของไฟล์นี้ (รองรับ SCB, KBANK, BBL, TTB)')
    st = Statement(bank=bank)
    _header_info(st, text)
    _stated_totals(st, text)

    glued = re.compile(r'(\.\d{2})([^\s\d,])')
    for lines in pages:
        in_table = False
        orphans = []   # text lines between rows: wrapped descriptions

        def flush(next_row=None):
            # SCB prints a wrapped description around a row whose own description is empty
            if next_row is not None and not next_row.description:
                target = next_row
            else:
                target = st.rows[-1] if st.rows else None
            if orphans and target is not None:
                target.extra.extend(orphans)
            orphans.clear()

        for raw in lines:
            line = glued.sub(r'\1 \2', raw.strip())
            if not line:
                continue
            if BF_RE.search(line) and not _match_row(bank, line):
                bal = re.findall(MONEY, line)
                if bal and st.opening_balance is None and not st.rows:
                    st.opening_balance = money(bal[-1])
                in_table = True
                continue
            row = _match_row(bank, line)
            if row:
                flush(row)
                st.rows.append(row)
                in_table = True
                continue
            if FOOTER_RE.search(line):
                flush()
                in_table = False
                continue
            if HEADER_RE.search(line):
                continue
            if in_table:
                orphans.append(line)
        flush()

    for r in st.rows:
        r.description = clean_thai(' '.join([r.description, *r.extra]))
        r.code, r.channel = clean_thai(r.code), clean_thai(r.channel)
    _directions(st)
    return st


def _directions(st):
    prev = st.opening_balance
    for r in st.rows:
        amt = r.amount
        if r.signed:
            r.deposit, r.withdrawal = (amt, None) if amt > 0 else (None, -amt)
        else:
            amt = abs(amt)
            if prev is not None and abs(prev + amt - r.balance) < Decimal('0.01'):
                r.deposit = amt
            elif prev is not None and abs(prev - amt - r.balance) < Decimal('0.01'):
                r.withdrawal = amt
            elif r.code in DEPOSIT_CODES or any(w in r.code for w in DEPOSIT_WORDS):
                r.deposit = amt
            else:
                r.withdrawal = amt
        prev = r.balance

    for key, attr in (('deposit', 'deposit'), ('withdrawal', 'withdrawal')):
        if key in st.stated_totals:
            n, total = st.stated_totals[key]
            got = [getattr(r, attr) for r in st.rows if getattr(r, attr) is not None]
            if len(got) != n or sum(got, Decimal('0')) != total:
                label = 'เงินเข้า' if key == 'deposit' else 'เงินออก'
                st.warnings.append(f'{label} อ่านได้ {len(got)} รายการ {sum(got, Decimal(0)):,.2f} '
                                   f'แต่ในไฟล์ระบุ {n} รายการ {total:,.2f}')


# ─── Passwords ───────────────────────────────────────────────────────────────

def _fernet():
    from cryptography.fernet import Fernet
    key = hashlib.sha256(('bank-pdf-password:' + settings.SECRET_KEY).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt_password(pw):
    return _fernet().encrypt(pw.encode()).decode() if pw else ''


def decrypt_password(token):
    if not token:
        return ''
    try:
        return _fernet().decrypt(token.encode()).decode()
    except Exception:
        return ''


# ─── Import ──────────────────────────────────────────────────────────────────

def expand_uploads(files):
    """(name, bytes) for each PDF; ZIP files are opened and their PDFs taken."""
    out = []
    for f in files:
        data = f.read()
        if f.name.lower().endswith('.zip'):
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as zf:
                    for info in zf.infolist():
                        if not info.is_dir() and info.filename.lower().endswith('.pdf') and info.file_size < 30_000_000:
                            out.append((info.filename.rsplit('/', 1)[-1], zf.read(info), info.filename))
            except zipfile.BadZipFile:
                out.append((f.name, None, 'ไฟล์ ZIP เสีย'))
        else:
            out.append((f.name, data, ''))
    return out


def find_account(st, accounts):
    """Saved account for this statement: full number first, then the visible digits of a masked number."""
    num = st.account_number
    if not num:
        return None
    if 'x' not in num:
        return next((a for a in accounts if a.account_number == num), None)
    pattern = re.compile('^' + num.replace('x', r'\d') + '$')
    hits = [a for a in accounts if pattern.match(a.account_number)]
    return hits[0] if len(hits) == 1 else None


def import_statement(name, data, uploaded_by, account=None, password=''):
    """Read one PDF and save its new rows. Returns a result dict for the upload page."""
    from .models import BankAccount, BankStatementFile, BankTransaction

    result = {'name': name, 'ok': False, 'account': None, 'rows': 0, 'new': 0, 'dup': 0, 'warnings': []}
    sha = hashlib.sha256(data).hexdigest()
    seen = BankStatementFile.objects.filter(sha256=sha).select_related('account').first()
    if seen and (account is None or seen.account_id == account.pk):
        result.update(ok=True, account=seen.account, rows=seen.row_count, dup=seen.row_count, file=seen,
                      period=(seen.period_start, seen.period_end), already=True)
        return result
    accounts = list(BankAccount.objects.all())
    passwords = [password] + ([decrypt_password(account.pdf_password)] if account else []) + \
        [decrypt_password(a.pdf_password) for a in accounts if a.pdf_password]
    try:
        pages, used_pw = pdf_pages(data, passwords)
        st = parse_statement(pages)
    except StatementError as e:
        result['error'] = str(e)
        return result
    if not st.rows:
        result['error'] = 'ไม่พบรายการเดินบัญชีในไฟล์นี้'
        return result

    acc = account or find_account(st, accounts)
    if acc is None:
        if not st.account_number or 'x' in st.account_number:
            result['error'] = 'หาเลขบัญชีในไฟล์ไม่เจอ กรุณาเลือกบัญชีแล้วอัปโหลดไฟล์นี้อีกครั้ง'
            return result
        acc = BankAccount.objects.create(
            bank=st.bank, account_number=st.account_number,
            name=f"{st.bank.split('_')[0]} {st.account_name or st.account_number}"[:120],
            owner_name=st.account_name[:200])
        result['created'] = True
    elif account and st.account_number and 'x' not in st.account_number and acc.account_number != st.account_number:
        result['error'] = f'เลขบัญชีในไฟล์ ({st.account_number}) ไม่ตรงกับบัญชีที่เลือก ({acc.account_number})'
        return result
    if used_pw and used_pw == password and not acc.pdf_password:
        acc.pdf_password = encrypt_password(password)
        acc.save(update_fields=['pdf_password'])
    result['account'] = acc
    if acc.bank != st.bank and {acc.bank, st.bank} != {BANK_SCB, BANK_SCB_CORP}:
        result['warnings'].append(f'รูปแบบไฟล์เป็น {BANK_NAMES[st.bank]} แต่บัญชีตั้งไว้เป็น {BANK_NAMES[acc.bank]}')

    with db_transaction.atomic():
        sf, _ = BankStatementFile.objects.get_or_create(
            account=acc, sha256=sha,
            defaults={'original_name': name[:255], 'period_start': st.period_start, 'period_end': st.period_end,
                      'opening_balance': st.opening_balance, 'uploaded_by': uploaded_by, 'size': len(data)})
        if not sf.file:
            from django.core.files.base import ContentFile
            sf.file.save(f'{sha[:16]}.pdf', ContentFile(data), save=False)
        existing = set(BankTransaction.objects.filter(
            account=acc, date__range=[min(r.date for r in st.rows), max(r.date for r in st.rows)]
        ).values_list('date', 'time', 'withdrawal', 'deposit', 'balance'))
        base_seq = (BankTransaction.objects.filter(account=acc).aggregate(m=Max('seq'))['m'] or 0) + 1
        new = []
        for i, r in enumerate(st.rows):
            key = (r.date, r.time, r.withdrawal, r.deposit, r.balance)
            if key in existing:
                result['dup'] += 1
                continue
            existing.add(key)
            new.append(BankTransaction(
                account=acc, source=sf, date=r.date, time=r.time, code=r.code[:60], channel=r.channel[:80],
                cheque_no=r.cheque[:30], withdrawal=r.withdrawal, deposit=r.deposit, balance=r.balance,
                description=r.description, seq=base_seq + i))
        BankTransaction.objects.bulk_create(new)
        result['notes'] = apply_pending_notes(acc, new)
        sf.row_count, sf.new_rows = len(st.rows), len(new)
        sf.warnings = '\n'.join(st.warnings + result['warnings'])
        sf.save()
    result.update(ok=True, rows=len(st.rows), new=len(new), period=(st.period_start, st.period_end),
                  bank=st.bank, warnings=st.warnings + result['warnings'], file=sf)
    return result


# ─── Checks and reports ─────────────────────────────────────────────────────

def ordered(qs):
    return qs.order_by('date', 'time', 'seq')


def balance_gaps(account):
    """Places where a row's balance does not follow from the one before: a missing statement."""
    gaps, prev = [], None
    for tx in ordered(account.transactions.all()).only('date', 'time', 'withdrawal', 'deposit', 'balance'):
        if prev is not None:
            expect = prev.balance + (tx.deposit or 0) - (tx.withdrawal or 0)
            if abs(expect - tx.balance) >= Decimal('0.01'):
                gaps.append({'after': prev, 'before': tx, 'diff': tx.balance - expect})
        prev = tx
    return gaps


def opening_balance(account, start):
    """Balance at the start of the day, from the last row before it (or the statement's B/F)."""
    last = ordered(account.transactions.filter(date__lt=start)).last()
    if last:
        return last.balance
    first = ordered(account.transactions.filter(date__gte=start)).first()
    if first:
        return first.balance - (first.deposit or 0) + (first.withdrawal or 0)
    return None


# ─── Notes from the old Google Sheet ─────────────────────────────────────────

def _note_key(account_number, d, t, amount, balance):
    return (account_number, d, t, amount, balance)


def read_notes_file(data):
    """Rows of the old master sheet (Account_Source, Date, Time, Code, Channel, Amount, Balance, Description, Note)
    → [(key, note)] for rows that carry a note. Raises StatementError on a file that is not that sheet."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:
        raise StatementError('อ่านไฟล์ Excel ไม่ได้ ต้องเป็นไฟล์ .xlsx ที่ดาวน์โหลดจาก Google Sheet') from e
    rows = list(wb.active.iter_rows(values_only=True))
    if not rows:
        raise StatementError('ไฟล์ว่าง')
    header = [str(h or '').strip() for h in rows[0]]
    try:
        cols = {k: header.index(k) for k in ('Date', 'Amount', 'Balance', 'Note')}
    except ValueError:
        raise StatementError('ไม่พบคอลัมน์ Date / Amount / Balance / Note ในแถวแรก')
    acc_col = header.index('Account_Source') if 'Account_Source' in header else None
    time_col = header.index('Time') if 'Time' in header else None

    out = []
    for r in rows[1:]:
        if r is None or len(r) <= cols['Note']:
            continue
        note = clean_thai(r[cols['Note']] or '')
        amount, balance = money(r[cols['Amount']] or ''), money(r[cols['Balance']] or '')
        if not note or amount is None or balance is None:
            continue
        try:
            d = parse_date(str(r[cols['Date']]).strip()) if not isinstance(r[cols['Date']], date) else r[cols['Date']]
        except (ValueError, TypeError):
            continue
        t_raw = r[time_col] if time_col is not None else ''
        t = t_raw if isinstance(t_raw, time) else (parse_time(str(t_raw).strip()) if t_raw and str(t_raw).strip() else None)
        acc = digits(str(r[acc_col]).split('_')[0]) if acc_col is not None and r[acc_col] else ''
        out.append((_note_key(acc, d, t, abs(amount), balance), note[:500]))
    return out


def import_notes(data, overwrite=False):
    """Put old-sheet notes on the matching rows; keep the rest until their statements arrive."""
    from .models import BankPendingNote, BankTransaction

    notes = read_notes_file(data)
    stats = {'notes': len(notes), 'applied': 0, 'kept': 0, 'pending': 0}
    if not notes:
        return stats
    by_acc = {}
    for key, note in notes:
        by_acc.setdefault(key[0], {})[key] = note

    with db_transaction.atomic():
        for acc_no, keyed in by_acc.items():
            dates = [k[1] for k in keyed]
            qs = BankTransaction.objects.filter(account__account_number=acc_no, date__range=[min(dates), max(dates)])
            if not acc_no:  # sheet without Account_Source: any account
                qs = BankTransaction.objects.filter(date__range=[min(dates), max(dates)])
            for tx in qs.select_related('account'):
                key = _note_key(acc_no, tx.date, tx.time, tx.withdrawal if tx.withdrawal is not None else tx.deposit, tx.balance)
                note = keyed.pop(key, None)
                if note is None:
                    continue
                if tx.note and not overwrite:
                    stats['kept'] += 1
                    continue
                tx.note = note
                tx.save(update_fields=['note'])
                stats['applied'] += 1
            for key, note in keyed.items():
                if not key[0]:
                    continue
                BankPendingNote.objects.update_or_create(
                    account_number=key[0], date=key[1], time=key[2], amount=key[3], balance=key[4],
                    defaults={'note': note})
                stats['pending'] += 1
    return stats


def apply_pending_notes(account, rows):
    """Called after a statement import: notes waiting for these rows go on them."""
    from .models import BankPendingNote

    if not rows:
        return 0
    pending = {p.key: p for p in BankPendingNote.objects.filter(
        account_number=account.account_number, date__range=[min(r.date for r in rows), max(r.date for r in rows)])}
    if not pending:
        return 0
    done = []
    for tx in rows:
        p = pending.get(_note_key(account.account_number, tx.date, tx.time,
                                  tx.withdrawal if tx.withdrawal is not None else tx.deposit, tx.balance))
        if p and not tx.note:
            tx.note = p.note
            tx.save(update_fields=['note'])
            done.append(p.pk)
    BankPendingNote.objects.filter(pk__in=done).delete()
    return len(done)


# ─── Documents that match a statement row ────────────────────────────────────

def document_candidates(tx, tolerance_pct=Decimal('5'), days=60):
    """Purchase orders / expenses (money out) or sales invoices (money in) whose total is close to the row.
    Sorted by how close the amount is, then by date distance."""
    from .models import Invoice, PurchaseOrder, Transaction

    amount = tx.withdrawal if tx.withdrawal is not None else tx.deposit
    if not amount:
        return []
    tol = (amount * tolerance_pct / 100).quantize(Decimal('0.01'))
    lo, hi = amount - tol, amount + tol
    d0, d1 = tx.date - timedelta(days=days), tx.date + timedelta(days=days)
    own_company = tx.account.company_id
    out = []

    def add(kind, label, obj, number, d, party, total, url):
        out.append({
            'kind': kind, 'label': label, 'number': number, 'date': d, 'party': party, 'total': total,
            'diff': total - amount, 'days': abs((d - tx.date).days), 'url': url,
            'company': str(obj.company) if getattr(obj, 'company', None) else '',
            'own': obj.company_id == own_company if own_company else False,
        })

    if tx.withdrawal is not None:
        pos = (PurchaseOrder.objects.filter(total_amount__range=(lo, hi), order_date__range=(d0, d1))
               .exclude(status='CANCELLED').select_related('vendor', 'company'))
        for po in pos:
            add('PO', 'ใบสั่งซื้อ', po, po.po_number, po.order_date, po.vendor.name, po.total_amount,
                f'/purchases/edit/{po.pk}/')
        exps = (Transaction.objects.filter(type='EXPENSE', total_amount__range=(lo, hi), transaction_date__range=(d0, d1))
                .select_related('vendor', 'company'))
        for e in exps:
            add('EXP', 'รายจ่าย', e, e.transaction_number, e.transaction_date,
                e.vendor.name if e.vendor else (e.description or '')[:60], e.total_amount, f'/transactions/edit/{e.pk}/')
    else:
        invs = (Invoice.objects.filter(grand_total__range=(lo, hi), invoice_date__range=(d0, d1))
                .exclude(status__in=Invoice.STOCK_RELEASED_STATUSES).select_related('vendor', 'company'))
        for inv in invs:
            add('INV', 'ใบขาย', inv, inv.invoice_number, inv.invoice_date,
                inv.vendor.name if inv.vendor else '', inv.grand_total, f'/invoices/edit/{inv.pk}/')
    out.sort(key=lambda c: (abs(c['diff']), not c['own'], c['days']))
    return out
