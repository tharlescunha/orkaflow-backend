"""Top 10 do revisor (09/12/2026): ES1 batimento no banco, ES2 concessão, ES3 schema."""
import unittest
from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from app.models.ops_state import BackgroundHeartbeat, BackgroundLease
from app.services import background_state_service as bs

from tests.test_concurrency_watchdog import Fixture


class BackgroundStateTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db

    def test_batimento_velho_vira_stale_e_recente_ok(self):
        now = datetime.now(UTC)
        self.db.add(BackgroundHeartbeat(service="watchdog", host="linux", interval_seconds=10, last_attempt_at=now - timedelta(seconds=5)))
        self.db.add(BackgroundHeartbeat(service="dispatcher", host="linux", interval_seconds=5, last_attempt_at=now - timedelta(minutes=10)))
        self.db.commit()
        out = bs.read_heartbeats(self.db)
        self.assertEqual("ok", out["watchdog"]["status"])
        self.assertEqual("stale", out["dispatcher"]["status"])

    def test_sem_tabela_devolve_vazio_sem_levantar(self):
        self.db.execute(text("DROP TABLE background_heartbeats"))
        self.assertEqual({}, bs.read_heartbeats(self.db))

    def test_concessao_so_um_detem_e_assume_quando_expira(self):
        self.assertTrue(bs.acquire_lease(self.db, "background", 60, holder="A"))
        self.assertTrue(bs.acquire_lease(self.db, "background", 60, holder="A"))  # renovação
        self.assertFalse(bs.acquire_lease(self.db, "background", 60, holder="B"))
        row = self.db.query(BackgroundLease).one()
        row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        self.db.commit()
        self.assertTrue(bs.acquire_lease(self.db, "background", 60, holder="B"))
        self.assertFalse(bs.acquire_lease(self.db, "background", 60, holder="A"))

    def test_liberar_deixa_o_outro_assumir_na_hora(self):
        bs.acquire_lease(self.db, "background", 60, holder="A")
        bs.release_lease(self.db, "background", holder="A")
        self.assertTrue(bs.acquire_lease(self.db, "background", 60, holder="B"))

    def test_concessao_sem_tabela_falha_aberta(self):
        self.db.execute(text("DROP TABLE background_leases"))
        self.assertTrue(bs.acquire_lease(self.db, "background", 60, holder="A"))

    def test_schema_atrasado_e_desconhecido(self):
        self.db.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
        self.db.execute(text("INSERT INTO alembic_version VALUES ('antiga')"))
        self.db.commit()
        info = bs.schema_status(self.db, force=True)
        self.assertEqual("behind", info["status"])
        self.assertEqual(bs.alembic_head(), info["head"])
        self.db.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": info["head"]})
        self.db.commit()
        self.assertEqual("ok", bs.schema_status(self.db, force=True)["status"])
        self.db.execute(text("DROP TABLE alembic_version"))
        self.db.commit()
        self.assertEqual("unknown", bs.schema_status(self.db, force=True)["status"])

    def test_cadeia_de_migracoes_tem_um_head_so(self):
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(bs.PROJECT_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(bs.PROJECT_ROOT / "alembic"))
        self.assertEqual(1, len(ScriptDirectory.from_config(cfg).get_heads()))


if __name__ == "__main__":
    unittest.main()


from unittest import mock  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.domain.enums import ErrorCategory, RunnerStatus  # noqa: E402
from app.models.task_error import TaskError  # noqa: E402
from app.services.retry_service import _backoff_seconds, schedule_retry_if_applicable  # noqa: E402

from tests.test_retry import RetryBase  # noqa: E402


class SmartRetryTests(RetryBase):
    def _error(self, task, category):
        self.db.add(TaskError(task_id=task.id, error_type="X", message="m", error_category=category))
        self.db.flush()

    def test_padrao_nao_muda_nada(self):
        task = self._failed()
        self._error(task, ErrorCategory.BUSINESS)
        new = schedule_retry_if_applicable(self.db, task)  # SMART_RETRY desligado: retenta como sempre
        self.assertIsNotNone(new)
        self.assertIsNone(new.runner_id)

    def test_erro_de_negocio_nao_retenta_com_a_chave_ligada(self):
        task = self._failed()
        self._error(task, ErrorCategory.BUSINESS)
        with mock.patch.object(settings, "smart_retry", True):
            self.assertIsNone(schedule_retry_if_applicable(self.db, task))
        self.assertTrue(any("negócio/validação" in m for m in self._logs(task)))

    def test_erro_tecnico_retenta_com_atraso_progressivo_em_outra_maquina(self):
        outra = self.f.runner("r2", host="HOST2")
        self.db.add(__import__("app.models.automation_runner", fromlist=["AutomationRunner"]).AutomationRunner(
            automation_id=self.auto.id, runner_id=outra.id))
        outra.status = RunnerStatus.ONLINE
        self.db.flush()
        task = self._failed()
        self._error(task, ErrorCategory.TECHNICAL)
        with mock.patch.object(settings, "smart_retry", True):
            new = schedule_retry_if_applicable(self.db, task)
        self.assertIsNone(new.runner_id)  # com atraso não fixa máquina (ela poderia ficar indisponível até lá)
        self.assertGreater(new.requested_start_at.replace(tzinfo=UTC), datetime.now(UTC) + timedelta(seconds=250))

    def test_backoff_dobra_com_teto(self):
        self.assertEqual(300, _backoff_seconds(300, 0))
        self.assertEqual(1200, _backoff_seconds(300, 2))
        self.assertEqual(1800, _backoff_seconds(300, 9))
        self.assertEqual(30, _backoff_seconds(0, 0))


from app.models.auto_protection import AutoProtection  # noqa: E402
from app.services.auto_protection_service import AutoProtectionService, breaker_blocked_reason  # noqa: E402
from app.domain.enums import TaskStatus  # noqa: E402


class ProtectionTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.r = self.fx.runner()
        self.auto, self.ver = self.fx.automation(runners=[self.r])

    def _fail(self, auto=None, ver=None, category=ErrorCategory.TECHNICAL, status=TaskStatus.ERROR):
        t = self.fx.task(auto or self.auto, ver or self.ver, status, runner=self.r, finished_at=datetime.now(UTC))
        self.db.add(TaskError(task_id=t.id, error_type="X", message="m", error_category=category))
        self.db.flush()
        return t

    def test_desligado_por_padrao_nao_faz_nada(self):
        for _ in range(5):
            self._fail()
        svc = AutoProtectionService(self.db)
        self.assertEqual(0, svc.evaluate_breakers())
        self.assertEqual(0, svc.evaluate_quarantines())
        self.assertIsNone(breaker_blocked_reason(self.db, self.auto.id))

    def test_disjuntor_abre_meia_abre_e_fecha(self):
        with mock.patch.object(settings, "automation_breaker_failures", 3):
            for _ in range(3):
                self._fail()
            svc = AutoProtectionService(self.db)
            self.assertEqual(1, svc.evaluate_breakers())
            self.db.commit()
            self.assertIn("Disjuntor aberto", breaker_blocked_reason(self.db, self.auto.id))
            later = datetime.now(UTC) + timedelta(minutes=61)
            svc.evaluate_breakers(later)
            self.assertEqual("half", self.db.query(AutoProtection).one().state)
            self.assertIsNone(breaker_blocked_reason(self.db, self.auto.id))
            ok = self.fx.task(self.auto, self.ver, TaskStatus.FINISHED, runner=self.r, finished_at=later + timedelta(minutes=1))
            svc.evaluate_breakers(later + timedelta(minutes=2))
            self.assertEqual(0, self.db.query(AutoProtection).count())
            self.assertIsNotNone(ok)

    def test_erro_de_negocio_nao_abre_disjuntor(self):
        with mock.patch.object(settings, "automation_breaker_failures", 3):
            for _ in range(3):
                self._fail(category=ErrorCategory.BUSINESS)
            self.assertEqual(0, AutoProtectionService(self.db).evaluate_breakers())

    def test_quarentena_exige_duas_automacoes(self):
        with mock.patch.object(settings, "runner_quarantine_failures", 3):
            for _ in range(3):
                self._fail()
            svc = AutoProtectionService(self.db)
            self.assertEqual(0, svc.evaluate_quarantines())  # uma automação só
            a2, v2 = self.fx.automation(runners=[self.r])
            self._fail(a2, v2)
            self.assertEqual(1, svc.evaluate_quarantines())
            self.db.refresh(self.r)
            self.assertTrue(self.r.config.maintenance_mode)
            svc.release("quarantine", self.r.id)
            self.db.refresh(self.r.config)
            self.assertFalse(self.r.config.maintenance_mode)


from starlette.requests import Request  # noqa: E402

from app.api.deps import token_scope_guard  # noqa: E402
from app.core.exceptions import ForbiddenException, ValidationException  # noqa: E402
from app.services import api_token_service as tokens  # noqa: E402


def _req(method, path, scope):
    r = Request({"type": "http", "method": method, "path": path, "headers": [], "query_string": b""})
    if scope is not None:
        r.state.token_scope = scope
    return r


class TokenScopeTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.user = self.fx.user

    def test_token_antigo_e_login_seguem_completos(self):
        token, raw = tokens.create_token(self.db, self.user, "velho", 30)
        self.assertEqual("full", tokens.scope_for_raw(self.db, raw))
        self.assertEqual("full", tokens.to_read(token, tokens.scope_of_token(self.db, token.id))["scope"])
        self.assertIs(self.user, token_scope_guard(_req("DELETE", "/api/v1/users/1", None), self.user))
        self.assertIs(self.user, token_scope_guard(_req("DELETE", "/api/v1/users/1", "full"), self.user))

    def test_escopo_read_so_consulta(self):
        _, raw = tokens.create_token(self.db, self.user, "ia", 30, "read")
        self.assertEqual("read", tokens.scope_for_raw(self.db, raw))
        self.assertIs(self.user, token_scope_guard(_req("GET", "/api/v1/tasks", "read"), self.user))
        with self.assertRaises(ForbiddenException):
            token_scope_guard(_req("POST", "/api/v1/tasks", "read"), self.user)

    def test_escopo_operate_nao_alcanca_administracao_nem_segredo(self):
        self.assertIs(self.user, token_scope_guard(_req("POST", "/api/v1/tasks", "operate"), self.user))
        for method, path in (("GET", "/api/v1/users"), ("POST", "/api/v1/api-tokens/"), ("PUT", "/api/v1/settings/x"),
                             ("POST", "/api/v1/credentials/1/items/2/reveal")):
            with self.assertRaises(ForbiddenException, msg=path):
                token_scope_guard(_req(method, path, "operate"), self.user)

    def test_escopo_invalido_e_teto_de_validade(self):
        with self.assertRaises(ValidationException):
            tokens.create_token(self.db, self.user, "x", 30, "root")
        with mock.patch.object(settings, "api_token_max_days", 90):
            tok, _ = tokens.create_token(self.db, self.user, "sem validade", None)
            self.assertIsNotNone(tok.expires_at)
            tok2, _ = tokens.create_token(self.db, self.user, "longo", 3000)
            self.assertLess(tokens.as_aware(tok2.expires_at), datetime.now(UTC) + timedelta(days=91))

    def test_sem_tabela_de_escopo_falha_aberta_como_full(self):
        _, raw = tokens.create_token(self.db, self.user, "ia", 30)
        self.db.execute(text("DROP TABLE api_token_scopes"))
        self.assertEqual("full", tokens.scope_for_raw(self.db, raw))


from types import SimpleNamespace  # noqa: E402

from sqlalchemy.exc import OperationalError  # noqa: E402

from app.api.v1 import ops  # noqa: E402
from app.core.db_retry import retry_on_deadlock  # noqa: E402
from app.services import runner_health_service as rh  # noqa: E402


class OpsTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.db = self.fx.db
        self.r = self.fx.runner()
        self.auto, self.ver = self.fx.automation(runners=[self.r])

    def test_assinatura_ignora_numeros_e_caminhos(self):
        a = ops.error_signature("TimeoutError", "Esperou 30 segundos em /srv/app/data/aaa.png")
        b = ops.error_signature("TimeoutError", "Esperou 45 segundos em /srv/app/data/bbb.png")
        self.assertEqual(a, b)
        self.assertNotEqual(a, ops.error_signature("OtherError", "Esperou 30 segundos"))

    def test_erros_agrupados_contam_e_ordenam(self):
        for n in range(3):
            t = self.fx.task(self.auto, self.ver, TaskStatus.ERROR, runner=self.r)
            self.db.add(TaskError(task_id=t.id, error_type="TimeoutError", message=f"Esperou {n} segundos"))
        t = self.fx.task(self.auto, self.ver, TaskStatus.ERROR, runner=self.r)
        self.db.add(TaskError(task_id=t.id, error_type="KeyError", message="x"))
        self.db.flush()
        out = ops.grouped_errors(days=7, limit=10, db=self.db)
        self.assertEqual(2, len(out["groups"]))
        top = out["groups"][0]
        self.assertEqual(3, top["count"])
        self.assertEqual(3, top["tasks"])
        self.assertEqual([self.auto.label or self.auto.name], top["automations"])

    def test_saude_da_maquina_grava_so_quando_muda(self):
        p = SimpleNamespace(disk_free_gb=3.04, disk_total_gb=100.0, optional_flags="smart_retry,long_poll", worker_started_at="2026-12-09T10:00:00")
        rh.record(self.db, self.r.id, p)
        first = rh.read_all(self.db)[0]
        self.assertTrue(first["disk_low"])
        self.assertEqual(["smart_retry", "long_poll"], first["optional_flags"])
        rh.record(self.db, self.r.id, p)  # igual e recente: não regrava
        self.assertEqual(first["reported_at"], rh.read_all(self.db)[0]["reported_at"])
        rh.record(self.db, self.r.id, SimpleNamespace(disk_free_gb=50.0, disk_total_gb=100.0))
        self.assertFalse(rh.read_all(self.db)[0]["disk_low"])
        rh.record(self.db, self.r.id, SimpleNamespace())  # worker antigo: ignorado
        self.assertEqual(1, len(rh.read_all(self.db)))

    def test_saude_informa_troca_de_token_pendente(self):
        from app.services.token_rotation_service import TokenRotationService

        rh.record(self.db, self.r.id, SimpleNamespace(disk_free_gb=50.0, disk_total_gb=100.0))
        self.assertFalse(rh.read_all(self.db)[0]["token_rotation_pending"])
        TokenRotationService(self.db).request(self.r.id)
        self.assertTrue(rh.read_all(self.db)[0]["token_rotation_pending"])

    def test_saude_sem_tabela_nao_levanta(self):
        self.db.execute(text("DROP TABLE runner_health_infos"))
        rh.record(self.db, self.r.id, SimpleNamespace(disk_free_gb=1.0))
        self.assertEqual([], rh.read_all(self.db))

    def test_ops_status_e_protecoes(self):
        out = ops.ops_status(db=self.db)
        self.assertIn("background", out)
        self.assertEqual([], out["protections"]["open"])
        with self.assertRaises(ValidationException):
            ops.release_protection("xyz", 1, db=self.db, current_user=self.fx.user)
        self.assertEqual({"ok": True, "released": False}, ops.release_protection("breaker", 99, db=self.db, current_user=self.fx.user))

    def test_repete_so_em_deadlock(self):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise OperationalError("x", {}, Exception("Transaction was deadlocked ... 1205 deadlock victim"))
            return "ok"

        self.assertEqual("ok", retry_on_deadlock(flaky, pause=0))
        calls.clear()

        def other():
            calls.append(1)
            raise OperationalError("x", {}, Exception("login failed"))

        with self.assertRaises(OperationalError):
            retry_on_deadlock(other, pause=0)
        self.assertEqual(1, len(calls))


class ReleaseNotUndoneTests(ProtectionTests):
    def test_liberar_disjuntor_nao_reabre_no_ciclo_seguinte(self):
        with mock.patch.object(settings, "automation_breaker_failures", 3):
            for _ in range(3):
                self._fail()
            svc = AutoProtectionService(self.db)
            svc.evaluate_breakers()
            self.db.commit()
            svc.release("breaker", self.auto.id)
            self.assertIsNone(breaker_blocked_reason(self.db, self.auto.id))
            svc.evaluate_breakers(datetime.now(UTC) + timedelta(seconds=60))  # as falhas antigas não contam mais
            self.assertIsNone(breaker_blocked_reason(self.db, self.auto.id))
            row = self.db.query(AutoProtection).one()
            self.assertEqual("half", row.state)

    def test_liberar_quarentena_so_volta_com_falhas_novas(self):
        with mock.patch.object(settings, "runner_quarantine_failures", 2):
            a2, v2 = self.fx.automation(runners=[self.r])
            self._fail()
            self._fail(a2, v2)
            svc = AutoProtectionService(self.db)
            self.assertEqual(1, svc.evaluate_quarantines())
            self.db.commit()
            svc.release("quarantine", self.r.id)
            self.db.refresh(self.r.config)
            self.assertFalse(self.r.config.maintenance_mode)
            self.assertEqual(0, svc.evaluate_quarantines(datetime.now(UTC) + timedelta(seconds=30)))
            self.db.refresh(self.r.config)
            self.assertFalse(self.r.config.maintenance_mode)  # as falhas velhas não recolocam em manutenção
            later = datetime.now(UTC) + timedelta(minutes=1)
            for auto, ver in ((self.auto, self.ver), (a2, v2)):
                t = self.fx.task(auto, ver, TaskStatus.ERROR, runner=self.r, finished_at=later)
                self.db.add(TaskError(task_id=t.id, error_type="X", message="m", error_category=ErrorCategory.TECHNICAL))
            self.db.flush()
            self.assertEqual(1, svc.evaluate_quarantines(later + timedelta(seconds=5)))
            self.db.refresh(self.r.config)
            self.assertTrue(self.r.config.maintenance_mode)

    def test_escopo_bloqueia_parametros_de_task_e_credenciais(self):
        for path in ("/api/v1/tasks/5/parameters", "/api/v1/credentials/", "/api/v1/profiles/", "/api/v1/worker/registration/",
                     "/api/v1/runners/1/token-rotation"):
            with self.assertRaises(ForbiddenException, msg=path):
                token_scope_guard(_req("GET", path, "operate"), self.fx.user)
        self.assertIs(self.fx.user, token_scope_guard(_req("GET", "/api/v1/tasks/5", "operate"), self.fx.user))

    def test_erro_passageiro_na_consulta_do_escopo_nao_promove_o_token(self):
        _, raw = tokens.create_token(self.fx.db, self.fx.user, "ia", 30, "read")
        with mock.patch.object(self.fx.db, "scalar", side_effect=RuntimeError("deadlock 1205")):
            self.assertEqual("read", tokens.scope_for_raw(self.fx.db, raw))


class OpsBeforeMigrationTests(unittest.TestCase):
    def test_status_e_protecoes_sem_tabela_nao_dao_500(self):
        fx = Fixture()
        fx.db.execute(text("DROP TABLE auto_protections"))
        self.assertEqual([], AutoProtectionService(fx.db).list())
        self.assertEqual([], ops.ops_status(db=fx.db)["protections"]["open"])

    def test_ops_entra_no_mapa_de_permissoes_como_tasks(self):
        from app.core import permission_observer

        self.assertEqual(("tasks", "view"), permission_observer.required_permission("GET", "/api/v1/ops/errors/grouped"))
