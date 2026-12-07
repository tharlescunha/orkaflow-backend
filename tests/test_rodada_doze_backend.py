"""Itens do revisor adicionados em 08/12/2026: A5 (segredos), A3 (hosts Git e bots:publish), F1 (alertas de fila/agendamento)
e F2 (vencimento de credencial)."""
import os
import unittest
from datetime import UTC, date, datetime, timedelta
from unittest import mock

from app.core import permission_observer as po
from app.core.config import settings
from app.core.exceptions import ValidationException
from app.core.git_url import unsafe_git_url_reason
from app.core.security import MASKED_PREVIEW, build_masked_preview
from app.domain.enums import TaskStatus
from app.models.credential import Credential
from app.models.credential_expiration import CredentialExpiration
from app.models.event_rule import EventRule, EventRun
from app.models.task_parameter import TaskParameter
from app.schemas.credential import CredentialItemRead
from app.schemas.task import TaskParameterRead
from app.services import event_service, ops_alert_service
from app.services.credential_service import CredentialExpirationService
from app.services.git_environment_service import GitEnvironmentService
from app.services.ops_alert_service import OpsAlertService
from app.services.task_service import TaskService

from tests.test_concurrency_watchdog import Fixture


class SecretMaskingTests(unittest.TestCase):
    def test_previa_nao_mostra_pedaco_da_senha(self):
        self.assertEqual(MASKED_PREVIEW, build_masked_preview("SenhaSAP1234"))
        self.assertEqual(MASKED_PREVIEW, build_masked_preview(""))

    def test_leitura_ignora_previa_antiga_com_ultimos_caracteres(self):
        item = CredentialItemRead.model_validate(
            {"id": 1, "credential_id": 1, "key_name": "senha", "value_type": "secret", "masked_preview": "••••••••1234",
             "created_at": datetime.now(UTC)}
        )
        self.assertEqual(MASKED_PREVIEW, item.masked_preview)

    def test_parametro_secreto_so_e_mascarado_com_a_chave_ligada(self):
        row = {"id": 1, "task_id": 1, "parameter_name": "SENHA", "parameter_value": "abc", "is_secret": True}
        self.assertEqual("abc", TaskParameterRead(**row).parameter_value)  # padrão: como sempre
        with mock.patch.object(settings, "mask_secret_task_parameters", True):
            self.assertEqual(MASKED_PREVIEW, TaskParameterRead(**row).parameter_value)
            comum = dict(row, is_secret=False)
            self.assertEqual("abc", TaskParameterRead(**comum).parameter_value)

    def test_rodar_de_novo_recupera_o_valor_secreto_da_task_original(self):
        fx = Fixture()
        runner = fx.runner()
        auto, version = fx.automation(runners=(runner,))
        original = fx.task(auto, version, status=TaskStatus.FINISHED)
        fx.db.add(TaskParameter(task_id=original.id, parameter_name="SENHA", parameter_value="real", is_secret=True))
        fx.db.commit()
        from app.schemas.task import TaskParameterCreate

        provided = {
            "SENHA": TaskParameterCreate(parameter_name="SENHA", parameter_value=MASKED_PREVIEW, is_secret=True),
            "OUTRA": TaskParameterCreate(parameter_name="OUTRA", parameter_value=MASKED_PREVIEW, is_secret=True),
        }
        TaskService(fx.db)._restore_masked_parameters(provided, original.id, auto.id)
        self.assertEqual("real", provided["SENHA"].parameter_value)
        self.assertIsNone(provided["OUTRA"].parameter_value)  # nunca grava a máscara como se fosse a senha


class GitHostAllowlistTests(unittest.TestCase):
    def _with(self, value):
        patcher = mock.patch.dict(os.environ, {"GIT_ALLOWED_HOSTS": value})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_sem_lista_nada_muda(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GIT_ALLOWED_HOSTS", None)
            self.assertIsNone(unsafe_git_url_reason("https://qualquer.com/org/repo.git"))

    def test_lista_por_host_e_por_organizacao(self):
        self._with("dev.azure.com/alzgraos, github.com/alz-org")
        ok = [
            "https://dev.azure.com/alzgraos/PPI/_git/bot",
            "https://usuario:token@dev.azure.com/alzgraos/PPI/_git/bot",
            "https://github.com/alz-org/bot.git",
            "git@github.com:alz-org/bot.git",
        ]
        for url in ok:
            self.assertIsNone(unsafe_git_url_reason(url), url)
        bad = [
            "https://dev.azure.com/outra-org/x/_git/bot",
            "https://dev.azure.com/alzgraos-evil/x/_git/bot",
            "https://github.com/tharlescunha/worker-url.git",
            "https://evil.example.com/alzgraos/x.git",
            "https://dev.azure.com@evil.example.com/alzgraos/x.git",
        ]
        for url in bad:
            self.assertIn("lista de servidores", unsafe_git_url_reason(url) or "", url)

    def test_link_com_token_tambem_precisa_estar_na_lista_ao_salvar_o_bot(self):
        self._with("dev.azure.com/alzgraos")
        svc = GitEnvironmentService(Fixture().db)
        with self.assertRaises(ValidationException):
            svc.ensure_usable_for_bot("https://u:tok@evil.example.com/x/y.git")
        svc.ensure_usable_for_bot("https://u:tok@dev.azure.com/alzgraos/PPI/_git/bot")


class PublishPermissionTests(unittest.TestCase):
    def test_mudar_bot_e_versoes_exige_publish(self):
        rp = po.required_permission
        self.assertEqual(("bots", "publish"), rp("PUT", "/api/v1/bots/3"))
        self.assertEqual(("bots", "publish"), rp("POST", "/api/v1/bot-versions"))
        self.assertEqual(("bots", "publish"), rp("POST", "/api/v1/bot-versions/9/release"))
        self.assertEqual(("bots", "edit"), rp("DELETE", "/api/v1/bots/3"))  # como antes
        self.assertEqual(("bot_versions", "view"), rp("GET", "/api/v1/bot-versions/9"))
        self.assertEqual(("bots", "create"), rp("POST", "/api/v1/bots"))


def _rule(db, trigger, scope="all"):
    rule = EventRule(name="Aviso", trigger_type=trigger, scope_type=scope, url="http://x", body_template="{{erro}}", active=True)
    db.add(rule)
    db.commit()
    return rule


class OpsAlertTests(unittest.TestCase):
    def setUp(self):
        ops_alert_service.reset_memory()
        self.fx = Fixture()
        self.db = self.fx.db
        self.runner = self.fx.runner()
        self.auto, self.version = self.fx.automation(runners=(self.runner,))
        self.svc = OpsAlertService(self.db)

    def _runs(self, trigger):
        return self.db.query(EventRun).filter(EventRun.trigger_type == trigger).all()

    def test_sem_regra_cadastrada_nada_e_criado(self):
        t = self.fx.task(self.auto, self.version, status=TaskStatus.WAITING)
        t.created_at = datetime.now(UTC) - timedelta(hours=2)
        self.db.commit()
        self.assertEqual(0, self.svc.check_queue_waits())

    def test_task_parada_na_fila_avisa_uma_vez_so(self):
        _rule(self.db, "task_queue_wait")
        t = self.fx.task(self.auto, self.version, status=TaskStatus.WAITING)
        t.created_at = datetime.now(UTC) - timedelta(minutes=45)
        nova = self.fx.task(self.auto, self.version, status=TaskStatus.WAITING)
        nova.created_at = datetime.now(UTC) - timedelta(minutes=2)
        self.db.commit()
        self.assertEqual(1, self.svc.check_queue_waits())
        self.assertEqual(0, self.svc.check_queue_waits())
        runs = self._runs("task_queue_wait")
        self.assertEqual(1, len(runs))
        self.assertIn(f"#{t.id}", runs[0].variables_json)

    def test_limite_zero_desliga_o_alerta_de_fila(self):
        _rule(self.db, "task_queue_wait")
        t = self.fx.task(self.auto, self.version, status=TaskStatus.WAITING)
        t.created_at = datetime.now(UTC) - timedelta(hours=3)
        self.db.commit()
        with mock.patch.object(settings, "alert_task_queue_minutes", 0):
            self.assertEqual(0, self.svc.check_queue_waits())

    def test_alerta_do_sistema_so_aceita_escopo_qualquer(self):
        with self.assertRaises(ValidationException):
            event_service._validate_rule_data(self.db, {"trigger_type": "schedule_overdue", "scope_type": "automation", "scope_ids": [self.auto.id]})
        event_service._validate_rule_data(self.db, {"trigger_type": "schedule_overdue", "scope_type": "all"})

    def test_agendamento_atrasado_na_primeira_volta_so_registra(self):
        _rule(self.db, "schedule_overdue")
        item = {"automation_id": 1, "automation_name": "Rob", "automation_label": None, "is_overdue": True,
                "health_status": "warning", "schedule": {"id": 1}, "last_execution_at": datetime.now(UTC) - timedelta(days=2)}
        outro = dict(item, automation_id=2, automation_name="Outro")
        with mock.patch("app.services.automation_health_service.AutomationHealthService.list", return_value={"items": [item]}):
            self.assertEqual(0, self.svc.check_overdue_schedules())  # já estava atrasado quando o serviço subiu
            self.assertEqual(0, self.svc.check_overdue_schedules())
        with mock.patch("app.services.automation_health_service.AutomationHealthService.list", return_value={"items": [item, outro]}):
            self.assertEqual(1, self.svc.check_overdue_schedules())  # atrasou agora
            self.assertEqual(0, self.svc.check_overdue_schedules())
        with mock.patch("app.services.automation_health_service.AutomationHealthService.list", return_value={"items": []}):
            self.svc.check_overdue_schedules()  # voltou ao normal
        self.assertEqual(1, len(self._runs("schedule_overdue")))


class CredentialExpirationTests(unittest.TestCase):
    def setUp(self):
        ops_alert_service.reset_memory()
        self.fx = Fixture()
        self.db = self.fx.db
        self.cred = Credential(label="SAP produção", repository_id=self.fx.repo.id, active=True)
        self.db.add(self.cred)
        self.db.commit()
        self.api = CredentialExpirationService(self.db)
        self.svc = OpsAlertService(self.db)
        _rule(self.db, "credential_expiring")

    def _runs(self):
        return self.db.query(EventRun).filter(EventRun.trigger_type == "credential_expiring").all()

    def test_cadastrar_e_listar_com_dias_restantes(self):
        today = datetime.now(UTC).date()
        out = self.api.set(self.cred.id, today + timedelta(days=30), 7)
        self.assertEqual(("ok", 30), (out["status"], out["days_left"]))
        self.assertEqual(1, len(self.api.list()))
        self.api.clear(self.cred.id)
        self.assertEqual([], self.api.list())

    def test_avisa_na_janela_e_depois_no_vencimento_sem_repetir(self):
        today = date(2026, 12, 8)
        self.api.set(self.cred.id, date(2026, 12, 12), 7)
        self.assertEqual(0, self.svc.check_credential_expirations(today=date(2026, 11, 1)))  # longe ainda
        self.assertEqual(1, self.svc.check_credential_expirations(today=today))
        self.assertEqual(0, self.svc.check_credential_expirations(today=today + timedelta(days=1)))  # não repete
        self.assertEqual(1, self.svc.check_credential_expirations(today=date(2026, 12, 13)))  # venceu
        self.assertEqual(0, self.svc.check_credential_expirations(today=date(2026, 12, 14)))
        textos = [r.variables_json for r in self._runs()]
        self.assertEqual(2, len(textos))
        self.assertTrue(any("venceu" in t for t in textos) and any("vence em" in t for t in textos))

    def test_trocar_a_data_recomeca_o_aviso(self):
        self.api.set(self.cred.id, date(2026, 12, 10), 7)
        self.assertEqual(1, self.svc.check_credential_expirations(today=date(2026, 12, 8)))
        self.api.set(self.cred.id, date(2027, 3, 10), 7)  # senha trocada, vence em 90 dias
        self.assertEqual(0, self.svc.check_credential_expirations(today=date(2026, 12, 9)))
        self.assertEqual(1, self.svc.check_credential_expirations(today=date(2027, 3, 5)))

    def test_credencial_inativa_nao_avisa(self):
        self.api.set(self.cred.id, date(2026, 12, 10), 7)
        self.cred.active = False
        self.db.commit()
        self.assertEqual(0, self.svc.check_credential_expirations(today=date(2026, 12, 8)))
        self.assertEqual(1, self.db.query(CredentialExpiration).count())


if __name__ == "__main__":
    unittest.main()
