"""Escala do banco, passo 7: sinal de vida, renovação de trava e atividade de task não regravam a cada poucos segundos."""
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import mock

from sqlalchemy import event

from app.core.config import get_settings
from app.domain.enums import LockScopeType, RunnerStatus, TaskStatus
from app.models.lock import Lock
from app.models.runner import Runner
from app.models.task import Task
from app.services.lock_service import LockService
from app.services.task_rules import as_aware
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture


class EscritaEspacadaTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("r1")
        self.auto, self.ver = self.f.automation(runners=[self.runner])
        self.task = self.f.task(self.auto, self.ver, TaskStatus.RUNNING, runner=self.runner)
        self.db.commit()
        self.svc = WorkerService(self.db)
        self.statements = []
        engine = self.db.get_bind()

        def capture(conn, cursor, statement, *a):
            self.statements.append(" ".join(statement.split()).upper())

        event.listen(engine, "before_cursor_execute", capture)
        self.addCleanup(event.remove, engine, "before_cursor_execute", capture)

    def _updates(self, table, column):
        return [s for s in self.statements if s.startswith(f"UPDATE {table}") and column in s]

    # --- sinal de vida da máquina ---
    def test_heartbeat_repetido_em_segundos_nao_regrava_a_maquina(self):
        self.runner.last_heartbeat = datetime.now(UTC) - timedelta(hours=1)
        self.db.commit()
        self.statements.clear()
        self.svc._mark_alive(self.runner)
        self.db.commit()
        self.assertEqual(len(self._updates("RUNNERS", "LAST_HEARTBEAT")), 1)
        self.statements.clear()
        self.svc._mark_alive(self.runner)
        self.svc._mark_alive(self.runner)
        self.db.commit()
        self.assertEqual(self._updates("RUNNERS", "LAST_HEARTBEAT"), [])

    def test_depois_do_intervalo_grava_de_novo(self):
        self.runner.last_heartbeat = datetime.now(UTC) - timedelta(seconds=30)
        self.db.commit()
        self.statements.clear()
        before = as_aware(self.runner.last_heartbeat)
        self.svc._mark_alive(self.runner)
        self.db.commit()
        self.assertGreater(as_aware(self.runner.last_heartbeat), before)
        self.assertEqual(len(self._updates("RUNNERS", "LAST_HEARTBEAT")), 1)

    def test_maquina_offline_grava_sempre_e_volta_a_online(self):
        self.runner.status = RunnerStatus.OFFLINE
        self.runner.enabled = True
        self.runner.last_heartbeat = datetime.now(UTC)  # sinal recente, mas a máquina está offline
        self.db.commit()
        self.svc._mark_alive(self.runner)
        self.db.commit()
        self.db.expire_all()
        runner = self.db.get(Runner, self.runner.id)
        self.assertEqual(runner.status, RunnerStatus.ONLINE)

    def test_sem_heartbeat_anterior_grava(self):
        self.runner.last_heartbeat = None
        self.db.commit()
        self.svc._mark_alive(self.runner)
        self.assertIsNotNone(self.runner.last_heartbeat)

    def test_intervalo_zero_grava_sempre_como_antes(self):
        self.runner.last_heartbeat = datetime.now(UTC)
        self.db.commit()
        before = as_aware(self.runner.last_heartbeat)
        with mock.patch.object(get_settings(), "runner_heartbeat_min_write_seconds", 0):
            self.svc._mark_alive(self.runner)
        self.assertGreater(as_aware(self.runner.last_heartbeat), before)

    # --- atividade da task ---
    def test_atividade_da_task_em_segundos_grava_uma_vez(self):
        self.task.last_update_at = datetime.now(UTC) - timedelta(minutes=5)
        self.db.commit()
        self.statements.clear()
        self.svc._touch_task(self.task, renew_lock=False)
        self.svc._touch_task(self.task, renew_lock=False)
        self.svc._touch_task(self.task, renew_lock=False)
        self.db.commit()
        self.assertEqual(len(self._updates("TASKS", "LAST_UPDATE_AT")), 1)

    def test_atividade_antiga_atualiza(self):
        old = datetime.now(UTC) - timedelta(minutes=5)
        self.task.last_update_at = old
        self.db.commit()
        self.svc._touch_task(self.task, renew_lock=False)
        self.assertGreater(as_aware(self.task.last_update_at), old)

    # --- renovação de trava ---
    def _lock(self, expires_at):
        lock = Lock(
            lock_key="k1", scope_type=LockScopeType.AUTOMATION, owner_task_id=self.task.id, runner_id=self.runner.id,
            acquired_at=datetime.now(UTC), expires_at=expires_at, active=True,
        )
        self.db.add(lock)
        self.db.commit()
        return lock

    def test_renovacao_repetida_nao_regrava_a_trava(self):
        service = LockService(self.db)
        lock = self._lock(None)
        service.renew_task_locks(self.task)  # sem prazo gravado: grava
        self.db.commit()
        self.statements.clear()
        service.renew_task_locks(self.task)
        service.renew_task_locks(self.task)
        self.db.commit()
        self.assertEqual(self._updates("LOCKS", "EXPIRES_AT"), [])
        self.assertIsNotNone(lock.expires_at)

    def test_renovacao_depois_do_intervalo_estende_o_prazo(self):
        service = LockService(self.db)
        velho = datetime.now(UTC) + timedelta(hours=1) - timedelta(minutes=10)
        lock = self._lock(velho)
        service.renew_task_locks(self.task)
        self.db.commit()
        self.assertGreater(as_aware(lock.expires_at), as_aware(velho) + timedelta(minutes=9))

    def test_renovacao_devolve_quantas_trava_a_task_tem(self):
        service = LockService(self.db)
        self._lock(None)
        self.assertEqual(service.renew_task_locks(self.task), 1)
        self.assertEqual(service.renew_task_locks(self.task), 1)


if __name__ == "__main__":
    unittest.main()
