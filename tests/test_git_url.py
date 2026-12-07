"""A1 (revisão de 08/12/2026): endereço de Git nunca vira opção da linha de comando do servidor."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.core.git_url import unsafe_git_url_reason
from app.services.git_repo_service import GitRepoError, GitRepoService, inspect_source
from app.services.worker_release_service import WorkerReleaseService


class GitUrlTests(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {}, clear=False)
        self._env.start()
        os.environ.pop("ORKAFLOW_ALLOW_LOCAL_GIT", None)

    def tearDown(self):
        self._env.stop()

    def test_recusa_opcoes_transportes_e_locais(self):
        for ruim in ("--upload-pack=calc", "-c core.sshCommand=x", "ext::sh -c id", "fd::3", "file:///etc", "/srv/repo",
                     "C:\repo", "https://a/b c", "", "   ", "https://a/b\nc"):
            self.assertIsNotNone(unsafe_git_url_reason(ruim), repr(ruim))

    def test_aceita_enderecos_normais(self):
        for bom in ("https://dev.azure.com/alzgraos/PPI/_git/RPA_X", "https://u:tok@dev.azure.com/o/p/_git/r",
                    "http://git.interno/r.git", "ssh://git@host/r.git", "git@github.com:org/repo.git"):
            self.assertIsNone(unsafe_git_url_reason(bom), bom)

    def test_local_so_com_a_chave_de_desenvolvimento(self):
        os.environ["ORKAFLOW_ALLOW_LOCAL_GIT"] = "1"
        self.assertIsNone(unsafe_git_url_reason("/srv/repo"))
        self.assertIsNotNone(unsafe_git_url_reason("--upload-pack=x"))  # opção continua recusada

    def test_inspect_source_com_injecao_nao_executa_nada(self):
        marcador = Path(tempfile.mkdtemp()) / "EXECUTOU"
        comando = f"touch {marcador.as_posix()}"
        for ruim in (f"--upload-pack={comando}", f"--upload-pack={comando} x"):
            with self.assertRaises(GitRepoError):
                inspect_source(ruim)
            with self.assertRaises(GitRepoError):
                GitRepoService(1, ruim)
        self.assertFalse(marcador.exists())

    def test_clone_usa_duplo_hifen(self):
        os.environ["ORKAFLOW_ALLOW_LOCAL_GIT"] = "1"
        chamadas = []
        svc = GitRepoService(None, "https://dev.azure.com/o/p/_git/r", cache_key="t")
        with mock.patch.object(GitRepoService, "_git", side_effect=lambda *a, **k: chamadas.append(a) or ""), \
             mock.patch.object(Path, "exists", return_value=False):
            try:
                svc._ensure_cache()
            except Exception:  # noqa: BLE001
                pass
        clone = [c for c in chamadas if c and c[0] == "clone"][0]
        self.assertEqual("--", clone[clone.index("https://dev.azure.com/o/p/_git/r") - 1])

    def test_ls_remote_do_worker_recusa_opcao(self):
        with mock.patch("app.services.worker_release_service.subprocess.run") as run:
            sha, erro = WorkerReleaseService._ls_remote("--upload-pack=calc")
            run.assert_not_called()
        self.assertIsNone(sha)
        self.assertIn("começar com '-'", erro)


if __name__ == "__main__":
    unittest.main()
