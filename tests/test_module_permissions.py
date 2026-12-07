"""S7: permissão por módulo nas rotas sem permissão própria. Observa por padrão; só barra com a chave ligada."""
import unittest
from types import SimpleNamespace
from unittest import mock

from app.api import deps
from app.core import permission_observer as po
from app.core.exceptions import ForbiddenException


def _req(method="GET", path="/api/v1/tasks"):
    return SimpleNamespace(method=method, url=SimpleNamespace(path=path))


def _user(role="operator", profile_perms=None, login="maria"):
    profile = None
    profile_id = None
    if profile_perms is not None:
        profile = SimpleNamespace(
            active=True, permissions=[SimpleNamespace(module=m, action=a) for m, a in profile_perms]
        )
        profile_id = 7
    return SimpleNamespace(id=1, login=login, role=role, profile=profile, profile_id=profile_id)


class RequiredPermissionTests(unittest.TestCase):
    def test_mapping_by_method_and_path(self):
        rp = po.required_permission
        self.assertEqual(rp("GET", "/api/v1/tasks"), ("tasks", "view"))
        self.assertEqual(rp("POST", "/api/v1/tasks"), ("tasks", "create"))
        self.assertEqual(rp("POST", "/api/v1/tasks/5/stop"), ("tasks", "edit"))
        self.assertEqual(rp("DELETE", "/api/v1/bots/3"), ("bots", "edit"))
        self.assertEqual(rp("GET", "/api/v1/bot-versions/9"), ("bot_versions", "view"))
        self.assertEqual(rp("GET", "/api/v1/task-errors"), ("tasks", "view"))

    def test_routes_outside_the_map_are_not_touched(self):
        self.assertIsNone(po.required_permission("GET", "/api/v1/credentials"))  # já tem permissão própria
        self.assertIsNone(po.required_permission("GET", "/api/v1/auth/me"))
        self.assertIsNone(po.required_permission("GET", "/"))


class GuardTests(unittest.TestCase):
    def setUp(self):
        po.reset()
        self.addCleanup(po.reset)

    def _set_enforce(self, value):
        patcher = mock.patch.object(deps.settings, "enforce_module_permissions", value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_admin_and_users_without_profile_pass_untouched(self):
        self._set_enforce(True)
        for user in (_user("admin", []), _user("operator"), _user("viewer")):
            self.assertIs(deps.module_permission_guard(_req("POST", "/api/v1/bots"), user), user)
        self.assertEqual(po.snapshot()["summary"], [])

    def test_profile_with_permission_passes(self):
        self._set_enforce(True)
        user = _user(profile_perms=[("tasks", "view")])
        self.assertIs(deps.module_permission_guard(_req(), user), user)

    def test_missing_permission_only_logs_when_enforce_is_off(self):
        self._set_enforce(False)
        user = _user(profile_perms=[("tasks", "view")])
        self.assertIs(deps.module_permission_guard(_req("DELETE", "/api/v1/bots/3"), user), user)
        snap = po.snapshot()
        self.assertEqual(snap["summary"][0]["permission"], "bots:edit")
        self.assertEqual(snap["recent"][0]["login"], "maria")

    def test_missing_permission_blocks_when_enforce_is_on(self):
        self._set_enforce(True)
        user = _user(profile_perms=[("tasks", "view")])
        with self.assertRaises(ForbiddenException):
            deps.module_permission_guard(_req("DELETE", "/api/v1/bots/3"), user)

    def test_unmapped_route_never_blocks_even_with_enforce_on(self):
        self._set_enforce(True)
        user = _user(profile_perms=[])
        self.assertIs(deps.module_permission_guard(_req("GET", "/api/v1/auth/me"), user), user)

    def test_internal_error_never_breaks_the_request(self):
        self._set_enforce(True)
        broken = SimpleNamespace(id=1, login="x", role="operator", profile_id=3, profile=SimpleNamespace(active=True, permissions=None))
        broken.profile.permissions = 5  # iterar explode
        self.assertIs(deps.module_permission_guard(_req(), broken), broken)


if __name__ == "__main__":
    unittest.main()
