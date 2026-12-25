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
                patch.object(export, "Apartment") as apartments, patch.object(export, "Task") as model:
            apartments.query.filter_by.return_value.first.return_value = None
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

    def test_matrix_keeps_unassigned_premises_and_groups_by_point(self):
        from app.models import Apartment, WorkPoint, Task
        a = Apartment(id=1, apartment_number="188", premise_type="apartment")
        b = Apartment(id=2, apartment_number="191", premise_type="apartment")
        point = WorkPoint(point_number="10", short_name="Вентиляция")
        tasks = [Task(apartment_id=1, apartment=a, work_point=point, description=text, status=STATUS_NOT_STARTED)
                 for text in ("Нет тяги", "Шум")]
        book = Workbook()
        book.active.title = "Таблица"
        export._build_project_matrix(book, tasks, [a, b], "Neo")
        sheet = book.active
        self.assertEqual(sheet.max_row, 6)
        col = next(c.column for c in sheet[3] if "Вентиляция" in str(c.value))
        self.assertEqual(sheet.cell(5, col).value, "Нет тяги\nШум")
        self.assertIsNone(sheet.cell(6, col).value)

    def test_contractor_scopes(self):
        from app.models import Contractor, WorkPoint, Apartment
        a = Apartment(id=1, project_id=3, apartment_number="188", premise_type="apartment")
        b = Apartment(id=2, project_id=3, apartment_number="191", premise_type="apartment")
        p = WorkPoint(id=5, point_number="20")
        q = WorkPoint(id=6, point_number="10")
        firm = Contractor(project_id=3, name="=test", apartments=[a,b], work_points=[p,q],
                          point_apartments_json='{"5":[1],"6":[2]}')
        tasks = [SimpleNamespace(project_id=3, work_point_id=5, apartment_id=i) for i in (1,2)]
        book = load_workbook(export.contractor_directory_workbook([firm], tasks, 3))
        self.assertEqual(book.active["A2"].data_type, "s")
        self.assertEqual(book.active["I2"].value, 1)
        self.assertEqual(book["По помещениям"].max_row, 3)
        self.assertEqual(book["По пунктам"]["D2"].value, 1)

class ParkingJournalTest(unittest.TestCase):
    def test_legacy_parking_never_becomes_second_flat(self):
        from app.models import Apartment, Task, WorkPoint
        from app.services.transfer_import import _transfer_sheet_premise_type
        for title in ("Машино-место", "Машино место", "Машино–места", "Машиноместа"):
            self.assertEqual(_transfer_sheet_premise_type(title), "parking")
        flat = Apartment(id=1, project_id=3, premise_type="apartment", apartment_number="1",
                         owner_name="Первый\nВторой")
        legacy = Apartment(id=2, project_id=3, premise_type="apartment", apartment_number="1",
                           source_row_id="3|apartment|машино-место|row-7|1")
        space = Apartment(id=3, project_id=3, premise_type="parking", apartment_number="П1")
        task = Task(apartment_id=2, apartment=legacy, work_point=WorkPoint(point_number="10"),
                    status=STATUS_NOT_STARTED, description="Разметка")
        book = Workbook()
        export._build_project_matrix(book, [task], [flat, legacy, space], "Test")
        rows = list(book.active.values)[4:]
        self.assertEqual([r[0] for r in rows], ["Кв 1", "П1"])
        self.assertEqual(rows[0][2], "Первый\nВторой")
        self.assertNotIn("Разметка", rows[0])
        self.assertIn("Разметка", rows[1])
        self.assertEqual(export._excel_premise_label(legacy), "П1")

    def test_ranges_keep_gaps_and_separate_parking(self):
        from app.models import Apartment, Contractor, WorkPoint
        rows = [Apartment(id=i, project_id=3, premise_type="apartment", apartment_number=str(i))
                for i in [*range(1, 51), 53]]
        rows.extend([Apartment(id=54, project_id=3, premise_type="parking", apartment_number="П1"),
                     Apartment(id=55, project_id=3, premise_type="apartment", apartment_number="1",
                               source_row_id="3|apartment|машино-место|row-7|1")])
        firm = Contractor(project_id=3, name="Test", apartments=rows, work_points=[WorkPoint(id=1, point_number="10")])
        book = load_workbook(export.contractor_directory_workbook([firm], [], 3))
        self.assertEqual(book["По пунктам"]["F2"].value, "Квартиры — с 1 по 50, 53\nМашино-места — 1")
        self.assertEqual(book["По пунктам"]["D2"].value, 52)
        self.assertEqual(book["По помещениям"].max_row, 53)
        self.assertEqual(book.active["H2"].value, 52)

    def test_split_contacts_and_effective_deadline(self):
        from datetime import date
        from app.models import Apartment
        attrs = dict(project_id=2, premise_type="apartment", apartment_number="341")
        day = date(2026, 10, 23)
        contact = Apartment(id=1, **attrs, phone="+7000; +7000", inspection_date=day,
                            deadline_date=day, is_app_mode=True)
        main = Apartment(id=2, **attrs, construction_number="5-2-4")
        for expected in [date(2026, 12, 22), date(2026, 12, 19)]:
            book = Workbook()
            export._build_project_matrix(book, [], [main, contact], "Test")
            row, = list(book.active.values)[4:]
            self.assertEqual(row[3], "+7000")
            self.assertEqual(row[5:8], (day, day, expected))
            contact.app_deadline_date = date(2026, 12, 19)

    def test_signed_app_date_roundtrip(self):
        from datetime import date
        from io import BytesIO
        from app.models import Apartment
        signed = date(2026, 12, 2)
        rows = [Apartment(id=i, apartment_number=str(i), premise_type="apartment",
                          inspection_date=signed, avr_signed_date=signed,
                          is_app_mode=i != 2, deadline_date=signed if i != 3 else None,
                          remark_deadline_date=date(2027, 1, 31)) for i in range(1, 4)]
        book = Workbook()
        export._build_project_matrix(book, [], rows, "Test")
        stream = BytesIO()
        book.save(stream)
        sheet = load_workbook(stream).active
        self.assertEqual(sheet["G5"].value.date(), signed)
        for cell in sheet["F5:I5"][0]:
            self.assertTrue(cell.is_date)
            self.assertEqual(cell.number_format, "dd.mm.yy")
        self.assertIsNone(sheet["G6"].value)
        self.assertIsNone(sheet["G7"].value)

    def test_listva_duplicate_assignments(self):
        from app.models import Apartment, Contractor, WorkPoint
        rows = [Apartment(id=i, project_id=3, premise_type="apartment", apartment_number=str(356+i//2),
                          construction_number=None if i%2 else f"5-4-{i//2+1}") for i in range(8)]
        firm = Contractor(project_id=3, name="Test", apartments=rows, work_points=[WorkPoint(id=1, point_number="15")])
        tasks = [SimpleNamespace(project_id=3, work_point_id=1, apartment_id=i) for i in (0,1,1)]
        book = load_workbook(export.contractor_directory_workbook([firm], tasks, 3))
        self.assertEqual(book["По пунктам"]["F2"].value, "Квартиры — с 356 по 359")
        self.assertEqual(book["По пунктам"]["D2"].value, 4)
        self.assertEqual(book["По помещениям"].max_row, 5)
        self.assertEqual(book["По помещениям"]["J2"].value, 3)
        self.assertEqual(book["По помещениям"]["C2"].value, "5-4-1")
