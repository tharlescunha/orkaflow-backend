from datetime import datetime

from app.schemas.common import OrkaBaseSchema


class DiagnosisCheckRead(OrkaBaseSchema):
    key: str
    label: str
    # ok | info | warn | fail
    status: str
    detail: str


class DiagnosisVerdictRead(OrkaBaseSchema):
    level: str
    title: str
    detail: str


class AutomationDiagnosisRead(OrkaBaseSchema):
    automation_id: int
    automation_name: str
    generated_at: datetime
    verdict: DiagnosisVerdictRead
    checks: list[DiagnosisCheckRead]
