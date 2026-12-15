"""Pacote (.zip) do worker entregue pelo Regente: desligado por padrão, só o commit verificado, sem .git, com sha256."""
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from app.api.v1 import worker_package
from app.schemas.worker_parameter import WorkerParameterRequest
from app.services import worker_package_service as wps
from app.services.worker_package_service import PackageUnavailable, WorkerPackageService
from app.services.worker_release_service import KEY_LATEST_COMMIT, KEY_REPO_URL, WorkerReleaseService

from tests.test_concurrency_watchdog import Fixture

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env={**os.environ, **GIT_ENV}).stdout.strip()


class WorkerPackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)

        # "DevOps" de mentira: um repositório local com o worker.
        self.origin = root / "origem"
        (self.origin / "app").mkdir(parents=True)
        _git(self.origin, "init", "-q", "-b", "main")
        (self.origin / "app" / "main.py").write_text("print('worker v1')\n")
        (self.origin / "requirements.txt").write_text("requests\n")
        _git(self.origin, "add", ".")
        _git(self.origin, "commit", "-q", "-m", "v1")
        self.commit = _git(self.origin, "rev-parse", "HEAD")

        # Pasta de trabalho do Regente (cache do git e pacotes) isolada em temporário.
        env = mock.patch.dict(os.environ, {"ORKAFLOW_RUNTIME_DIR": str(root / "runtime")})
        env.start()
        self.addCleanup(env.stop)
        # O servidor só aceita links de uma lista; no teste o link é um caminho local.
        guard = mock.patch("app.services.git_repo_service.unsafe_git_url_reason", return_value=None)
        guard.start()
        self.addCleanup(guard.stop)

        self.f = Fixture()
        self.db = self.f.db
        self.runner = self.f.runner("SRV-PKG")
        self.db.commit()
        self.svc = WorkerPackageService(self.db)
        self.release = WorkerReleaseService(self.db)

    def _publish(self, commit=None):
        self.release._set(KEY_REPO_URL, str(self.origin))
        self.release._set(KEY_LATEST_COMMIT, commit or self.commit)
        self.db.commit()

    def _req(self, token=None):
        return WorkerParameterRequest(uuid=self.runner.uuid, token=token or self.f.token)

    # ---------------------------------------------------------------- desligado e sem commit
    def test_desligado_por_padrao_e_responde_404(self):
        self._publish()
        for rota in (worker_package.package_info, worker_package.package_download):
            with self.assertRaises(HTTPException) as ctx:
                rota(self._req(), self.db)
            self.assertEqual(ctx.exception.status_code, 404)

    def test_ligado_sem_commit_verificado_responde_404(self):
        self.svc.set_enabled(True)
        with self.assertRaises(HTTPException) as ctx:
            worker_package.package_info(self._req(), self.db)
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertIn("Verificar", ctx.exception.detail)

    def test_runner_invalido_nao_baixa(self):
        self.svc.set_enabled(True)
        self._publish()
        with self.assertRaises(HTTPException) as ctx:
            worker_package.package_info(self._req(token="token-errado"), self.db)
        self.assertIn(ctx.exception.status_code, (401, 403))

    # ---------------------------------------------------------------- pacote
    def test_monta_zip_do_commit_publicado_sem_git_e_com_hash_certo(self):
        self.svc.set_enabled(True)
        self._publish()
        info = worker_package.package_info(self._req(), self.db)
        self.assertEqual(info["commit"], self.commit)
        resposta = worker_package.package_download(self._req(), self.db)
        arquivo = Path(resposta.path)
        self.assertEqual(hashlib.sha256(arquivo.read_bytes()).hexdigest(), info["sha256"])
        self.assertEqual(resposta.headers["x-package-sha256"], info["sha256"])
        self.assertEqual(arquivo.stat().st_size, info["size_bytes"])
        with zipfile.ZipFile(arquivo) as zf:
            nomes = zf.namelist()
            self.assertIn("app/main.py", nomes)
            self.assertIn("requirements.txt", nomes)
            self.assertFalse(any(n == ".git" or n.startswith(".git/") for n in nomes))
            marcador = json.loads(zf.read(".regente-package.json"))
            self.assertEqual(marcador, {"commit": self.commit, "commits": 1})
            self.assertEqual(zf.read("app/main.py").replace(b"\r\n", b"\n"), b"print('worker v1')\n")

    def test_so_entrega_o_commit_verificado_mesmo_com_commit_novo_no_git(self):
        self.svc.set_enabled(True)
        self._publish()
        (self.origin / "app" / "main.py").write_text("print('worker v2')\n")
        _git(self.origin, "commit", "-q", "-am", "v2")
        info = worker_package.package_info(self._req(), self.db)
        self.assertEqual(info["commit"], self.commit)  # o painel ainda aponta para o v1
        with zipfile.ZipFile(Path(worker_package.package_download(self._req(), self.db).path)) as zf:
            self.assertIn(b"v1", zf.read("app/main.py"))

        novo = _git(self.origin, "rev-parse", "HEAD")
        self._publish(novo)  # administrador verifica de novo
        with zipfile.ZipFile(Path(worker_package.package_download(self._req(), self.db).path)) as zf:
            self.assertIn(b"v2", zf.read("app/main.py"))

    def test_segunda_chamada_usa_o_arquivo_pronto_sem_git(self):
        self.svc.set_enabled(True)
        self._publish()
        self.svc.info()
        with mock.patch.object(wps.GitRepoService, "_git", side_effect=AssertionError("não devia chamar o git")):
            self.assertEqual(self.svc.info()["commit"], self.commit)

    def test_arquivo_apagado_e_remontado(self):
        self.svc.set_enabled(True)
        self._publish()
        _, caminho = self.svc.package_path()
        caminho.unlink()
        _, de_novo = self.svc.package_path()
        self.assertTrue(de_novo.exists())

    def test_duas_chamadas_ao_mesmo_tempo_montam_uma_vez(self):
        self.svc.set_enabled(True)
        self._publish()
        chamadas = []
        original = WorkerPackageService._build

        def contado(self_, commit, target):
            chamadas.append(commit)
            return original(self_, commit, target)

        # As threads não podem compartilhar a conexão do SQLite: o link vem fixo e o resolvedor devolve o mesmo link.
        with mock.patch.object(WorkerPackageService, "_build", contado), \
             mock.patch.object(WorkerPackageService, "_get", return_value=str(self.origin)), \
             mock.patch.object(wps.GitEnvironmentService, "resolve_url", side_effect=lambda url: url):
            threads = [threading.Thread(target=lambda: WorkerPackageService(self.db).ensure_package(self.commit)) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(chamadas), 1)

    # ---------------------------------------------------------------- falhas
    def test_git_fora_do_ar_vira_503_e_nao_derruba(self):
        self.svc.set_enabled(True)
        self._publish()
        self.release._set(KEY_REPO_URL, str(self.origin / "nao-existe"))
        self.db.commit()
        with self.assertRaises(PackageUnavailable) as ctx:
            self.svc.info()
        self.assertEqual(ctx.exception.status_code, 503)

    def test_commit_que_nao_existe_no_repositorio_vira_503(self):
        self.svc.set_enabled(True)
        self._publish("a" * 40)
        with self.assertRaises(PackageUnavailable):
            self.svc.info()

    def test_zip_com_git_dentro_ou_grande_demais_e_recusado(self):
        raiz = Path(self.tmp.name)
        com_git = raiz / "a.zip"
        with zipfile.ZipFile(com_git, "w") as zf:
            zf.writestr(".git/config", "x")
            zf.writestr(".regente-package.json", "{}")
        self.assertFalse(wps._is_good(com_git))
        grande = raiz / "b.zip"
        with zipfile.ZipFile(grande, "w") as zf:
            zf.writestr("x.bin", "x")
            zf.writestr(".regente-package.json", "{}")
        with mock.patch.object(wps, "MAX_PACKAGE_BYTES", 10):
            self.assertFalse(wps._is_good(grande))
        self.assertFalse(wps._is_good(raiz / "nao-existe.zip"))
        sem_marcador = raiz / "c.zip"
        with zipfile.ZipFile(sem_marcador, "w") as zf:
            zf.writestr("app/main.py", "x")
        self.assertFalse(wps._is_good(sem_marcador))

    def test_liga_e_desliga(self):
        self.assertFalse(self.svc.is_enabled())
        self.svc.set_enabled(True)
        self.assertTrue(self.svc.is_enabled())
        self.svc.set_enabled(False)
        self.assertFalse(self.svc.is_enabled())


if __name__ == "__main__":
    unittest.main()
