"""Relatório da execução (P7): passos com duração e exportação para Excel.

Os passos vêm dos logs que o Maestro já grava ("Etapa 2 de 4: Disparando automações"), sem tabela nova. O horário de cada
passo é o do log; a duração do passo é até o início do próximo (o último vai até o fim da task). Task sem `maestro.step`
devolve lista vazia. O .xlsx é montado só com a biblioteca padrão (zipfile): nenhuma dependência nova no servidor.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime
from xml.sax.saxutils import escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundException
from app.models.task import Task
from app.models.task_item import TaskItem
from app.models.task_log import TaskLog

STEP_RE = re.compile(r"^Etapa (\d{1,6})(?: de (\d{1,6}))?(?::\s*(.*))?$", re.DOTALL)
REPORT_MAX_ROWS = 5000  # por aba (itens e logs); o limite do Excel é bem maior, isto só protege o servidor
STEP_SCAN_LIMIT = 20000


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    try:
        return round(max((end - start).total_seconds(), 0.0), 1)
    except TypeError:  # datas com e sem fuso misturadas (SQLite em teste)
        return round(max((end.replace(tzinfo=None) - start.replace(tzinfo=None)).total_seconds(), 0.0), 1)


class TaskReportService:
    def __init__(self, db: Session):
        self.db = db

    def _task(self, task_id: int) -> Task:
        task = self.db.get(Task, task_id)
        if task is None:
            raise NotFoundException("Task não encontrada.")
        return task

    def steps(self, task_id: int) -> dict:
        task = self._task(task_id)
        rows = self.db.execute(
            select(TaskLog.created_at, TaskLog.message)
            .where(TaskLog.task_id == task_id)
            .order_by(TaskLog.id.asc())
            .limit(STEP_SCAN_LIMIT)
        ).all()
        found = []
        for created_at, message in rows:
            match = STEP_RE.match((message or "").strip())
            if match:
                found.append((int(match.group(1)), int(match.group(2)) if match.group(2) else None, (match.group(3) or "").strip(), created_at))
        steps = []
        for index, (number, total, text, started) in enumerate(found):
            ended = found[index + 1][3] if index + 1 < len(found) else task.finished_at
            steps.append(
                {
                    "number": number,
                    "total": total,
                    "text": text,
                    "started_at": started,
                    "ended_at": ended,
                    "duration_seconds": _seconds(started, ended),
                }
            )
        return {
            "task_id": task_id,
            "steps": steps,
            "total_seconds": _seconds(task.started_at, task.finished_at),
            "note": "Horários vêm dos logs (chegada no servidor): podem diferir do robô em alguns segundos.",
        }

    # ----- Excel -----
    def build_xlsx(self, task_id: int) -> tuple[bytes, str]:
        from app.services.task_service import TaskService

        task = TaskService(self.db).get_task(task_id)
        steps = self.steps(task_id)["steps"]
        items = self.db.execute(
            select(TaskItem).where(TaskItem.task_id == task_id).order_by(TaskItem.id.asc()).limit(REPORT_MAX_ROWS)
        ).scalars().all()
        logs = self.db.execute(
            select(TaskLog).where(TaskLog.task_id == task_id).order_by(TaskLog.id.asc()).limit(REPORT_MAX_ROWS)
        ).scalars().all()

        g = lambda name: getattr(task, name, None)  # noqa: E731
        summary = [
            ["Campo", "Valor"],
            ["Task", task_id],
            ["Automação", g("automation_name")],
            ["Versão do bot", g("bot_version_label")],
            ["Máquina", g("runner_display_name") or g("runner_name")],
            ["Situação", getattr(g("status"), "value", g("status"))],
            ["Origem", getattr(g("execution_mode"), "value", g("execution_mode"))],
            ["Início", g("started_at")],
            ["Fim", g("finished_at")],
            ["Duração (s)", _seconds(g("started_at"), g("finished_at"))],
            ["Itens processados", g("items_processed")],
            ["Itens com falha", g("items_failed")],
            ["Mensagem final", g("final_message")],
        ]
        sheets = [
            ("Resumo", summary),
            (
                "Passos",
                [["Passo", "De", "Descrição", "Início", "Fim", "Duração (s)"]]
                + [[s["number"], s["total"], s["text"], s["started_at"], s["ended_at"], s["duration_seconds"]] for s in steps],
            ),
            (
                "Itens",
                [["Referência", "Resultado", "Mensagem", "Registrado em"]]
                + [[i.ref, i.status, i.message, i.created_at] for i in items],
            ),
            (
                "Logs",
                [["Quando", "Nível", "Origem", "Mensagem"]]
                + [
                    [
                        entry.created_at,
                        getattr(entry.level, "value", entry.level),
                        getattr(entry.source, "value", entry.source),
                        entry.message,
                    ]
                    for entry in logs
                ],
            ),
        ]
        return build_xlsx(sheets), f"task_{task_id}.xlsx"


# ----------------------------------------------------------------------------- escritor .xlsx mínimo (zipfile)
def _col(index: int) -> str:
    name = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        name = chr(65 + rem) + name
    return name


_CONTROL = re.compile("[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f\\ufffe\\uffff\\ud800-\\udfff]")


def _cell(ref: str, value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return f'<c r="{ref}" t="inlineStr"><is><t>{"Sim" if value else "Não"}</t></is></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"><v>{value}</v></c>'
    if isinstance(value, datetime):
        value = value.strftime("%Y-%m-%d %H:%M:%S")
    text = _CONTROL.sub("", str(value))[:32000]  # limite do Excel por célula: 32767
    # inlineStr é sempre texto: "=SOMA(...)" aparece como texto, nunca vira fórmula.
    return f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>'


def _sheet_xml(rows: list[list]) -> str:
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
    for r, row in enumerate(rows, start=1):
        cells = "".join(_cell(f"{_col(c)}{r}", v) for c, v in enumerate(row))
        out.append(f'<row r="{r}">{cells}</row>')
    out.append("</sheetData></worksheet>")
    return "".join(out)


def build_xlsx(sheets: list[tuple[str, list[list]]]) -> bytes:
    """Monta um .xlsx válido com uma aba por item de `sheets` (nome, linhas)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{overrides}</Types>",
        )
        z.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        sheet_tags = "".join(
            f'<sheet name="{escape(name)[:31]}" sheetId="{i}" r:id="rId{i}"/>' for i, (name, _rows) in enumerate(sheets, start=1)
        )
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f"<sheets>{sheet_tags}</sheets></workbook>",
        )
        rels = "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>',
        )
        for i, (_name, rows) in enumerate(sheets, start=1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(rows))
    return buffer.getvalue()
