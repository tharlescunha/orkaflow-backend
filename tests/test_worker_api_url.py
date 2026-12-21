"""Troca do endereço da API pelo heartbeat: desligada por padrão, só para as máquinas listadas, URL validada."""
import unittest
from types import SimpleNamespace

from app.core.exceptions import ValidationException
from app.services.worker_api_url_service import WorkerApiUrlService, normalize_url
from app.services.worker_service import WorkerService

from tests.test_concurrency_watchdog import Fixture

NOVA = "https://orkaflow-regente-br.azurewebsites.net"


class ApiUrlTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.svc = WorkerApiUrlService(self.db)
        self.worker = WorkerService(self.db)

    def _heartbeat(self):
        payload = SimpleNamespace(uuid=self.runner.uuid, token=self.fx.token, ip=None, running_tasks=0, os_user=None,
                                  worker_commit=None, worker_version=None, update_ack=None)
        return self.worker.heartbeat(payload)

    def test_off_by_default(self):
        self.assertIsNone(self._heartbeat().api_base_url)
        self.assertEqual(self.svc.current(), {"url": None, "runner_ids": []})

    def test_only_listed_machines_receive_it(self):
        self.svc.set(NOVA + "/", [self.runner.id + 1000])
        self.assertIsNone(self._heartbeat().api_base_url)
        self.svc.set(NOVA + "/", [self.runner.id])
        self.assertEqual(self._heartbeat().api_base_url, NOVA)

    def test_empty_url_turns_it_off(self):
        self.svc.set(NOVA, [self.runner.id])
        self.svc.set("", [self.runner.id])
        self.assertIsNone(self._heartbeat().api_base_url)

    def test_unreadable_value_counts_as_off(self):
        self.svc.set(NOVA, [self.runner.id])
        self.svc._row().value = "{nao e json"
        self.db.commit()
        self.assertIsNone(self._heartbeat().api_base_url)

    def test_url_validation(self):
        self.assertEqual(normalize_url(" https://x.azurewebsites.net/ "), "https://x.azurewebsites.net")
        self.assertEqual(normalize_url("http://localhost:8000"), "http://localhost:8000")
        for bad in ("http://x.azurewebsites.net", "ftp://x", "https://u:p@x.net", "https://x.net/?a=1", "x.net", "https://"):  # ppi:permitir (URL inventada de teste)
            with self.assertRaises(ValidationException, msg=bad):
                normalize_url(bad)


if __name__ == "__main__":
    unittest.main()
