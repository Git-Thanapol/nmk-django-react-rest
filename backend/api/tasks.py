import threading
from django.core.files.base import ContentFile
import openpyxl
from io import BytesIO
from datetime import datetime
from openpyxl.styles import Font, PatternFill

# Import your existing logic
from .utils_processors import (process_tiktok_orders, process_shopee_orders, process_lazada_orders,
                               process_amaze_orders)
from .utils_import_core import universal_invoice_import
from .models import ImportLog, Company

def run_import_background(log_id, file_path, company_id, user_id, platform):
    try:
        # 1. Get Log Entry
        log = ImportLog.objects.get(id=log_id)
        log.status = 'PROCESSING'
        log.save()

        # 2. Process File (Reuse your existing logic)
        header_df = None
        items_df = None
        target_platform_name = ''

        if platform == 'tiktok':
            header_df, items_df = process_tiktok_orders(file_path)
            target_platform_name = 'TikTok Shop'
        elif platform == 'shopee':
            header_df, items_df = process_shopee_orders(file_path)
            target_platform_name = 'Shopee'
        elif platform == 'lazada':
            header_df, items_df = process_lazada_orders(file_path)
            target_platform_name = 'Lazada'
        elif platform == 'amaze':
            header_df, items_df = process_amaze_orders(file_path)
            target_platform_name = 'Amaze'

        # 3. Run Universal Import
        result = universal_invoice_import(
            header_df, items_df, company_id, user_id, platform_name=target_platform_name
        )

        # 4. Update Stats
        log.total_records = result.get('imported', 0) + result.get('failed', 0)
        log.success_count = result.get('imported', 0)
        log.failed_count = result.get('failed', 0)

        # 5. Generate Error File if needed
        if result['failed'] > 0:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Import Errors"
            
            # Styles
            header_font = Font(bold=True, color="FFFFFF")
            header_fill = PatternFill(start_color="DC3545", end_color="DC3545", fill_type="solid")
            
            headers = ["Excel Row", "Order ID", "Error Message", "Suggestion"]
            ws.append(headers)
            for cell in ws[1]:
                cell.font = header_font
                cell.fill = header_fill

            for err in result['error_log']:
                if isinstance(err, dict):
                    row_idx = err.get('row_index', '-')
                    order_id = err.get('order_id', '-')
                    reason = err.get('reason', '-')
                else:
                    row_idx, order_id, reason = "-", "Unknown", str(err)
                
                suggestion = ""
                if "numeric field overflow" in reason: suggestion = "Amount too large."
                elif "unique constraint" in reason: suggestion = "Order ID exists."
                
                ws.append([row_idx, order_id, reason, suggestion])

            # Save to Memory buffer
            virtual_workbook = BytesIO()
            wb.save(virtual_workbook)
            
            # Save to Model
            filename = f"error_report_{log_id}.xlsx"
            log.error_file.save(filename, ContentFile(virtual_workbook.getvalue()))
            log.status = 'COMPLETED_WITH_ERRORS'
        else:
            log.status = 'COMPLETED'

    except Exception as e:
        log.status = 'FAILED'
        # You might want to save the exception message to a note field
        print(f"Background Task Failed: {e}")

    finally:
        log.save()
        # New orders may answer customer tax invoice requests that were waiting
        try:
            from .utils_tax_request import rematch_open_requests
            rematch_open_requests()
        except Exception as e:
            print(f"Tax request re-match failed: {e}")
        # Clean up temp file
        import os
        if os.path.exists(file_path):
            os.remove(file_path)

def run_purchase_pdf_import(log_id, files, company_id, user_id):
    """
    Read each uploaded purchase PDF with AI and create PENDING_REVIEW orders.
    files: [(temp_path, original_name), ...]. Results go to ImportLog.details.
    """
    import os
    from django.contrib.auth.models import User
    from django.core.files import File
    from .utils_purchase_pdf import process_pdf

    log = ImportLog.objects.get(id=log_id)
    log.status = 'PROCESSING'
    log.total_records = len(files)
    log.save()

    try:
        company = Company.objects.get(id=company_id)
        user = User.objects.get(id=user_id)
        for path, name in files:
            try:
                with open(path, 'rb') as fh:
                    pdf_bytes = fh.read()
                    fh.seek(0)
                    entry = process_pdf(company, user, pdf_bytes, File(fh, name=name))
            except Exception as e:
                entry = {'status': 'FAILED', 'message': f'เกิดข้อผิดพลาด: {e}'}
            finally:
                if os.path.exists(path):
                    os.remove(path)

            entry['file'] = name
            log.details = log.details + [entry]
            if entry['status'] == 'CREATED':
                log.success_count += 1
            else:
                log.failed_count += 1
            log.save()

        log.status = 'COMPLETED_WITH_ERRORS' if log.failed_count else 'COMPLETED'
    except Exception as e:
        log.status = 'FAILED'
        log.details = log.details + [{'file': '-', 'status': 'FAILED', 'message': str(e)}]
        print(f"Purchase PDF import failed: {e}")
    finally:
        log.save()
        for path, _ in files:
            if os.path.exists(path):
                os.remove(path)
