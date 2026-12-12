import unittest

from sqlalchemy import event

from app.models.automation import Automation
from app.models.bot import Bot
from app.models.bot_version import BotVersion
from app.repositories.task_repository import TaskRepository
from app.schemas.worker import WorkerSyncRequest
from app.services.worker_service import WorkerService
from tests.test_concurrency_watchdog import Fixture


class WorkerSyncBatchedTests(unittest.TestCase):
    """O sync do worker deve devolver o mesmo de sempre (regra de versão do `get_latest_bot_version_for_bot`) com
    poucas consultas, não uma leva por robô vinculado."""

    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner()
        self.svc = WorkerService(self.db)

    def tearDown(self):
        self.db.close()

    def _sync(self):
        request = WorkerSyncRequest(uuid=self.runner.uuid, token=self.f.token)
        statements: list[str] = []
        engine = self.db.get_bind()

        def count(_conn, _cursor, statement, *_args):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", count)
        try:
            response = self.svc.sync_runner(request)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return response, statements

    def test_resultado_igual_a_regra_antiga_e_poucas_consultas(self):
        autos = [self.f.automation(runners=[self.runner]) for _ in range(30)]

        # robô 1: versão fixada por Release (uma antiga, não a ativa mais recente)
        auto_pinned, v_active = autos[0]
        bot_pinned = self.db.get(Bot, auto_pinned.bot_id)
        old = BotVersion(bot_id=bot_pinned.id, storage_type="git", version="0.9", is_active=False, created_by=self.f.user.id)
        self.db.add(old)
        self.db.flush()
        bot_pinned.pinned_version_id = old.id

        # robô 2: só versões inativas (cai na última criada)
        auto_inactive_only, v_inactive = autos[1]
        v_inactive.is_active = False
        newest = BotVersion(bot_id=v_inactive.bot_id, storage_type="git", version="2", is_active=False, created_by=self.f.user.id)
        self.db.add(newest)

        # robô 3: duas versões ativas (vale a mais recente)
        auto_two, _ = autos[2]
        recent = BotVersion(bot_id=auto_two.bot_id, storage_type="git", version="3", is_active=True, created_by=self.f.user.id)
        self.db.add(recent)

        # robô 4: fixada em versão de OUTRO robô (inválida: ignora a fixação)
        auto_bad_pin, v_ok = autos[3]
        self.db.get(Bot, auto_bad_pin.bot_id).pinned_version_id = v_active.id

        # robô 5 inativo e automação 6 inativa: não aparecem
        self.db.get(Bot, autos[4][0].bot_id).active = False
        autos[5][0].active = False
        self.db.flush()
        expected_ids = [a.bot_id for a, _ in autos if a.id not in (autos[4][0].id, autos[5][0].id)]

        response, statements = self._sync()

        self.assertEqual([b["bot_id"] for b in response.bots], expected_ids)
        repo = TaskRepository(self.db)
        for item in response.bots:
            wanted = repo.get_latest_bot_version_for_bot(item["bot_id"])
            self.assertEqual(item["bot_version_id"], wanted.id if wanted else None, f"bot {item['bot_id']}")
        by_bot = {b["bot_id"]: b for b in response.bots}
        self.assertEqual(by_bot[bot_pinned.id]["bot_version_id"], old.id)
        self.assertEqual(by_bot[auto_inactive_only.bot_id]["bot_version_id"], newest.id)
        self.assertEqual(by_bot[auto_two.bot_id]["bot_version_id"], recent.id)
        self.assertEqual(by_bot[auto_bad_pin.bot_id]["bot_version_id"], v_ok.id)

        selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
        self.assertLessEqual(len(selects), 14, f"{len(selects)} consultas para 28 robôs")

    def test_dois_vinculos_do_mesmo_robo_aparecem_uma_vez(self):
        auto, _ = self.f.automation(runners=[self.runner])
        twin = Automation(name="gemea", bot_id=auto.bot_id, repository_id=self.f.repo.id)
        self.db.add(twin)
        self.db.flush()
        from app.models.automation_runner import AutomationRunner

        self.db.add(AutomationRunner(automation_id=twin.id, runner_id=self.runner.id))
        self.db.flush()
        response, _ = self._sync()
        self.assertEqual([b["bot_id"] for b in response.bots], [auto.bot_id])

    def test_sem_robos_vinculados(self):
        response, _ = self._sync()
        self.assertEqual(response.bots, [])


if __name__ == "__main__":
    unittest.main()
