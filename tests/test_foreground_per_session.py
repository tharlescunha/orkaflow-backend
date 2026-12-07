"""M5: foreground paralelo por sessão do Windows. Desligado, nada muda: 1 foreground por máquina."""
import unittest
from unittest import mock

from app.core.config import settings
from app.domain.enums import TaskStatus
from app.services import capacity_service as cap
from app.services.capacity_service import CapacityService, foreground_group_key
from app.services.dispatch_service import DispatchService

from tests.test_concurrency_watchdog import Fixture


class PerSessionTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.r1 = self.f.runner("r1", host="SRV1")
        self.r2 = self.f.runner("r2", host="srv1")
        self.r1.os_user, self.r2.os_user = "AROEIRA\rpa.um", "AROEIRA\rpa.dois"
        self.f.db.flush()
        self.auto, self.ver = self.f.automation("foreground", runners=[self.r1, self.r2])
        self.f.task(self.auto, self.ver, TaskStatus.RUNNING, runner=self.r1)

    def _flag(self, value):
        patcher = mock.patch.object(settings, "foreground_per_session", value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_flag_off_keeps_one_foreground_per_machine_even_with_different_users(self):
        self._flag(False)
        self.assertFalse(CapacityService(self.f.db).has_capacity(self.r2, "foreground"))
        groups = DispatchService._build_host_groups([self.r1, self.r2])
        self.assertEqual(sorted(groups[self.r1.id]), sorted([self.r1.id, self.r2.id]))

    def test_flag_on_different_users_on_the_same_host_run_in_parallel(self):
        self._flag(True)
        self.assertTrue(CapacityService(self.f.db).has_capacity(self.r2, "foreground"))
        self.assertFalse(CapacityService(self.f.db).has_capacity(self.r1, "foreground"))  # a própria sessão segue ocupada
        groups = DispatchService._build_host_groups([self.r1, self.r2])
        self.assertEqual(groups[self.r1.id], [self.r1.id])
        self.assertEqual(groups[self.r2.id], [self.r2.id])

    def test_flag_on_same_user_still_excludes(self):
        self._flag(True)
        self.r2.os_user = self.r1.os_user.upper()
        self.f.db.flush()
        self.assertFalse(CapacityService(self.f.db).has_capacity(self.r2, "foreground"))

    def test_flag_on_unknown_user_falls_back_to_the_machine(self):
        self._flag(True)
        self.r2.os_user = None
        self.f.db.flush()
        self.assertEqual(foreground_group_key(self.r2), "srv1")
        # o outro runner tem usuário e o r2 não: chaves diferentes, mas o r2 sem usuário continua agrupado só por host
        self.assertNotEqual(foreground_group_key(self.r1), foreground_group_key(self.r2))

    def test_runner_without_host_is_alone(self):
        self.assertIsNone(foreground_group_key(self.f.runner("sem", host=None)))


if __name__ == "__main__":
    unittest.main()
