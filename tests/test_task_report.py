"""P7: passos da execução (vindos dos logs do Maestro) e relatório em Excel gerado só com a biblioteca padrão."""
import io
import unittest
import zipfile
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

from app.core.exceptions import NotFoundException
from app.domain.enums import TaskLogLevel, TaskLogSource, TaskStatus
from app.models.task_item import TaskItem
from app.models.task_log import TaskLog
from app.services.task_report_service import TaskReportService, _col, build_xlsx

from tests.test_concurrency_watchdog import Fixture

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
T0 = datetime(2026, 12, 7, 14, 0, 0, tzinfo=UTC)


class StepsTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        auto, version = self.fx.automation()
        self.task = self.fx.task(
            auto, version, status=TaskStatus.FINISHED, started_at=T0, finished_at=T0 + timedelta(seconds=40)
        )
        self.svc = TaskReportService(self.db)

    def _log(self, message, seconds):
        self.db.add(
            TaskLog(
                task_id=self.task.id, level=TaskLogLevel.INFO, message=message, source=TaskLogSource.WORKER,
                created_at=T0 + timedelta(seconds=seconds),
            )
        )
        self.db.flush()

    def test_steps_come_from_logs_with_duration_until_the_next_one_and_task_end(self):
        self._log("Execução iniciada", 1)
        self._log("Etapa 1 de 3: Varrendo a fila no banco", 5)
        self._log("qualquer linha do robô", 8)
        self._log("Etapa 2 de 3: Disparando automações", 15)
        self._log("Etapa 3", 30)
        self.db.commit()
        data = self.svc.steps(self.task.id)
        steps = data["steps"]
        self.assertEqual([s["number"] for s in steps], [1, 2, 3])
        self.assertEqual([s["text"] for s in steps], ["Varrendo a fila no banco", "Disparando automações", ""])
        self.assertEqual([s["total"] for s in steps], [3, 3, None])
        self.assertEqual([s["duration_seconds"] for s in steps], [10.0, 15.0, 10.0])
        self.assertEqual(data["total_seconds"], 40.0)

    def test_task_without_steps_gives_an_empty_list(self):
        self._log("só texto comum", 3)
        self.db.commit()
        self.assertEqual(self.svc.steps(self.task.id)["steps"], [])

    def test_unknown_task_is_404(self):
        with self.assertRaises(NotFoundException):
            self.svc.steps(999999)
        with self.assertRaises(NotFoundException):
            self.svc.build_xlsx(999999)


class XlsxTests(unittest.TestCase):
    def _sheets(self, data: bytes):
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertIsNone(z.testzip())
        wb = ElementTree.fromstring(z.read("xl/workbook.xml"))
        names = [s.get("name") for s in wb.find("m:sheets", NS)]
        rows = {}
        for i, name in enumerate(names, start=1):
            sheet = ElementTree.fromstring(z.read(f"xl/worksheets/sheet{i}.xml"))
            rows[name] = [
                ["".join(t.text or "" for t in c.iter("{%s}t" % NS["m"])) or (c.findtext("m:v", namespaces=NS) or "") for c in row]
                for row in sheet.find("m:sheetData", NS)
            ]
        return names, rows

    def test_column_letters(self):
        self.assertEqual([_col(i) for i in (0, 25, 26, 27, 701, 702)], ["A", "Z", "AA", "AB", "ZZ", "AAA"])

    def test_workbook_is_valid_and_text_never_becomes_a_formula(self):
        data = build_xlsx([
            ("Resumo", [["Campo", "Valor"], ["x", "=SOMA(A1:A2)"], ["y", 3.5], ["z", None], ["w", "a<b & \"c\"\x07"]]),
            ("Segunda", [["só"]]),
        ])
        names, rows = self._sheets(data)
        self.assertEqual(names, ["Resumo", "Segunda"])
        self.assertEqual(rows["Resumo"][1], ["x", "=SOMA(A1:A2)"])
        self.assertEqual(rows["Resumo"][2], ["y", "3.5"])
        self.assertEqual(rows["Resumo"][4][1], 'a<b & "c"')  # caractere de controle removido
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertNotIn("<f>", z.read("xl/worksheets/sheet1.xml").decode())

    def test_task_report_has_four_sheets_with_items_and_logs(self):
        fx = Fixture()
        auto, version = fx.automation()
        task = fx.task(auto, version, status=TaskStatus.FINISHED, started_at=T0, finished_at=T0 + timedelta(seconds=9))
        fx.db.add(TaskItem(task_id=task.id, ref="PED-1", status="business_error", message="Cliente bloqueado"))
        fx.db.add(TaskLog(task_id=task.id, level=TaskLogLevel.INFO, message="Etapa 1 de 1: Único", source=TaskLogSource.WORKER, created_at=T0))
        fx.db.commit()
        content, filename = TaskReportService(fx.db).build_xlsx(task.id)
        self.assertEqual(filename, f"task_{task.id}.xlsx")
        names, rows = self._sheets(content)
        self.assertEqual(names, ["Resumo", "Passos", "Itens", "Logs"])
        self.assertEqual(rows["Passos"][1][2], "Único")
        self.assertEqual(rows["Itens"][1][:3], ["PED-1", "business_error", "Cliente bloqueado"])
        self.assertEqual(len(rows["Logs"]), 2)


if __name__ == "__main__":
    unittest.main()
