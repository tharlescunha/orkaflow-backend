"""Utilização da máquina: o número das últimas 24 h bate com a conta do Dashboard; o de "desde o cadastro" continua."""
import unittest
from datetime import UTC, datetime, timedelta

from app.domain.enums import TaskStatus
from app.services.dashboard_service import DashboardService
from app.services.runner_service import RunnerService

from tests.test_concurrency_watchdog import Fixture


class RunnerUtilization24hTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.db = self.f.db
        now = datetime.now(UTC)
        self.r = self.f.runner("SRV-UTIL")
        self.r.created_at = now - timedelta(days=10)
        auto, version = self.f.automation(runners=[self.r])
        # Uma hora de execução dentro das últimas 24 h e uma hora há 5 dias.
        self.f.task(
            auto, version, TaskStatus.FINISHED, runner=self.r,
            created_at=now - timedelta(hours=3), started_at=now - timedelta(hours=2), finished_at=now - timedelta(hours=1),
        )
        self.f.task(
            auto, version, TaskStatus.FINISHED, runner=self.r,
            created_at=now - timedelta(days=5), started_at=now - timedelta(days=5), finished_at=now - timedelta(days=5) + timedelta(hours=1),
        )
        self.db.commit()

    def test_overview_traz_24h_e_desde_o_cadastro(self):
        util = RunnerService(self.db).get_overview(self.r.id).utilization
        self.assertEqual(util.execution_seconds, 7200)
        self.assertEqual(util.execution_seconds_24h, 3600)
        self.assertAlmostEqual(util.utilization_percent_24h, 3600 / 86400 * 100, places=1)
        # Desde o cadastro: duas horas em dez dias.
        self.assertAlmostEqual(util.utilization_percent, 7200 / (10 * 86400) * 100, places=1)

    def test_numero_da_maquina_bate_com_o_dashboard(self):
        dash = DashboardService(self.db).get_runners_metrics(period="1d")
        item = next(i for i in dash.items if i.runner_id == self.r.id)
        util = RunnerService(self.db).get_overview(self.r.id).utilization
        self.assertAlmostEqual(item.utilization_percent, util.utilization_percent_24h, places=1)


if __name__ == "__main__":
    unittest.main()
