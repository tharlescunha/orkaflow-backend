"""Registro de máquina exige login de administrador (antes qualquer host da rede registrava o nome de uma máquina
existente e recebia um token novo no lugar dela)."""
import unittest

from fastapi.routing import APIRoute

from app.api.deps import get_current_user, require_admin
from app.main import app


class WorkerRegistrationAuthTests(unittest.TestCase):
    def _route(self):
        for route in app.routes:
            if isinstance(route, APIRoute) and route.path.endswith("/worker/registration/") and "POST" in route.methods:
                return route
        self.fail("rota de registro não encontrada")

    def _calls(self, dependant):
        found = []
        for dep in dependant.dependencies:
            found.append(dep.call)
            found.extend(self._calls(dep))
        return found

    def test_registration_requires_admin_login(self):
        calls = self._calls(self._route().dependant)
        self.assertIn(require_admin, calls)
        self.assertIn(get_current_user, calls)

    def test_worker_routes_that_use_the_runner_token_stay_without_bearer(self):
        """O heartbeat e a busca de task continuam autenticando por uuid+token do runner, não por login."""
        for route in app.routes:
            if isinstance(route, APIRoute) and route.path.endswith("/worker/heartbeat/") and "POST" in route.methods:
                self.assertNotIn(get_current_user, self._calls(route.dependant))
                return
        self.fail("rota de heartbeat não encontrada")


if __name__ == "__main__":
    unittest.main()
