import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from flask import Flask
from openpyxl import Workbook, load_workbook
from app.services import excel_export as export
from app.models import (STATUS_DONE, STATUS_NOT_STARTED, STATUS_GUARANTEE,
                        STATUS_CONCESSION, STATUS_FINISHERS)


class JournalTest(unittest.TestCase):
    def test_blank_journal_mixed_statuses(self):
        app = Flask(__name__)
        with tempfile.TemporaryDirectory() as folder, app.app_context(), \
                patch.object(export, "Task") as model:
            app.config["EXPORT_FOLDER"] = folder
            source = Path(folder) / "source.xlsx"
            book = Workbook()
            ws = book.active
            ws.append(["№ кв. проект", "стр. №", "Собственник", "Вентиляция"])
            ws.append([188, "1-2-3"])
            book.save(source)
            tasks = [SimpleNamespace(
                source_sheet_name=None, apartment_id=5,
                apartment=SimpleNamespace(apartment_number="188", premise_type="apartment"),
                work_point=SimpleNamespace(point_number="10"),
                description=str(i), status=status, is_done=status != STATUS_NOT_STARTED,
            ) for i, status in enumerate([STATUS_DONE, STATUS_NOT_STARTED, STATUS_GUARANTEE,
                                         STATUS_CONCESSION, STATUS_FINISHERS])]
            model.query.filter.return_value.filter.return_value.order_by.return_value.all.return_value = tasks
            with patch.object(export, "resolve_source_excel_with_strikes_path", return_value=source):
                result = export.export_source_excel_with_strikes(project_id=3)
            cell = load_workbook(result, rich_text=True).active["D2"]
            self.assertEqual(str(cell.value), "- 0\n1\n2 (гарантия)\n3 (отступное)\n4 (чистовики)")
            self.assertEqual([bool(part.font.strike) for part in cell.value if hasattr(part, "font")],
                             [True, False, False, False, False])
