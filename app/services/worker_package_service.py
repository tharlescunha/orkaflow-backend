"""Pacote (.zip) do worker entregue pelo Regente (dez/2026).

Em redes que bloqueiam o GitHub (e com o token do DevOps expirando em cada máquina), a máquina passa a pedir o código
ao Regente, que ela já alcança. O Regente busca no Git (como já faz para o commit publicado), monta um .zip do commit
verificado no painel (``worker_latest_commit``) e entrega a quem se autentica como runner.

- Desligado por padrão (chave ``worker_package_enabled``): com ela desligada nada muda.
- Só o commit publicado é entregue; nenhum commit arbitrário.
- O .zip não leva a pasta .git. O ``sha256`` vai junto para a máquina conferir.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import zipfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundException, OrkaFlowException
from app.models.system_setting import SystemSetting
from app.services.git_environment_service import GitEnvironmentService
from app.services.git_repo_service import GitRepoError, GitRepoService
from app.services.system_heartbeat_service import heartbeat_dir
from app.services.worker_release_service import KEY_LATEST_COMMIT, KEY_REPO_URL

KEY_ENABLED = "worker_package_enabled"
PACKAGE_MARKER = ".regente-package.json"
MAX_PACKAGE_BYTES = 5 * 1024 * 1024  # o worker tem cerca de 250 KB; acima disso algo está errado
_SHA = re.compile(r"^[0-9a-f]{40}$")
_build_lock = threading.Lock()


class PackageUnavailable(OrkaFlowException):
    """503: não deu para montar o pacote agora (Git fora do ar, token vencido...). A máquina segue na versão atual."""

    def __init__(self, detail: str):
        super().__init__(status_code=503, detail=detail)


def packages_dir() -> Path:
    return heartbeat_dir().parent / "worker-packages"


class WorkerPackageService:
    def __init__(self, db: Session):
        self.db = db

    # ------------------------------------------------------------------ configuração
    def _get(self, key: str) -> str | None:
        row = self.db.scalar(select(SystemSetting).where(SystemSetting.key == key))
        return row.value if row else None

    def is_enabled(self) -> bool:
        return (self._get(KEY_ENABLED) or "").strip().lower() == "true"

    def set_enabled(self, enabled: bool) -> None:
        row = self.db.scalar(select(SystemSetting).where(SystemSetting.key == KEY_ENABLED))
        value = "true" if enabled else "false"
        if row is None:
            self.db.add(SystemSetting(key=KEY_ENABLED, value=value))
        else:
            row.value = value
        self.db.commit()

    # ------------------------------------------------------------------ pacote
    def published_commit(self) -> str:
        """Commit completo (40 caracteres) que o painel verificou. 404 se a função está desligada ou não há commit."""
        if not self.is_enabled():
            raise NotFoundException("Entrega do pacote do worker desligada.")
        commit = (self._get(KEY_LATEST_COMMIT) or "").strip().lower()
        if not _SHA.match(commit):
            raise NotFoundException("Nenhum commit publicado foi verificado ainda. Use Verificar em Configurações > Works.")
        return commit

    def info(self) -> dict:
        commit = self.published_commit()
        path = self.ensure_package(commit)
        return {"commit": commit, "sha256": _sha256(path), "size_bytes": path.stat().st_size}

    def package_path(self) -> tuple[str, Path]:
        commit = self.published_commit()
        return commit, self.ensure_package(commit)

    def ensure_package(self, commit: str) -> Path:
        """Devolve o .zip do commit; monta se ainda não existe (uma montagem por vez)."""
        target = packages_dir() / f"{commit}.zip"
        if _is_good(target):
            return target
        with _build_lock:
            if _is_good(target):  # outra requisição montou enquanto esperava
                return target
            self._build(commit, target)
        return target

    def _build(self, commit: str, target: Path) -> None:
        url = (self._get(KEY_REPO_URL) or "").strip()
        if not url:
            raise PackageUnavailable("O link do repositório do worker não está configurado.")
        try:
            resolved = GitEnvironmentService(self.db).resolve_url(url) or url
            repo = GitRepoService(None, resolved, cache_key="worker-package")
            repo._ensure_cache()  # noqa: SLF001 - reaproveita o clone em cache e o token do ambiente de Git
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".zip.tmp")
            tmp.unlink(missing_ok=True)
            repo._git("archive", "--format=zip", "-o", str(tmp), commit, cwd=repo.repo_dir)  # noqa: SLF001
            count = repo._git("rev-list", "--count", commit, cwd=repo.repo_dir).strip()  # noqa: SLF001
        except GitRepoError as exc:
            raise PackageUnavailable(f"Não consegui montar o pacote do worker: {exc.detail}") from exc

        try:
            # Marcador para a máquina (que não terá Git para perguntar): commit e número de commits (versão no painel).
            with zipfile.ZipFile(tmp, "a", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(PACKAGE_MARKER, json.dumps({"commit": commit, "commits": int(count) if count.isdigit() else None}))
            if not _is_good(tmp):
                raise PackageUnavailable("O pacote do worker montado é inválido ou grande demais.")
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_good(path: Path) -> bool:
    """Existe, não é grande demais e é um .zip legível sem a pasta .git."""
    try:
        if not path.is_file() or path.stat().st_size == 0 or path.stat().st_size > MAX_PACKAGE_BYTES:
            return False
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
    except (OSError, zipfile.BadZipFile):
        return False
    # Sem o marcador é um pacote de antes desta versão: conta como inválido e é remontado.
    return PACKAGE_MARKER in names and not any(n == ".git" or n.startswith(".git/") for n in names)
