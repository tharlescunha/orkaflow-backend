"""D4: espera longa opcional na busca de task (desligada por padrão, com teto de esperas simultâneas)."""
import threading
import unittest

from app.schemas.worker import WorkerTaskNextRequest
from app.services import long_poll


class Relogio:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class LongPollTest(unittest.TestCase):
    def setUp(self):
        self.r = Relogio()

    def _run(self, fetch, wait, max_s=20, waiters=10):
        return long_poll.next_with_wait(fetch, wait, max_s, waiters, sleep=self.r.sleep, now=self.r.now)

    def test_achou_na_primeira_nao_espera(self):
        self.assertTrue(self._run(lambda: {"found": True}, 10)["found"])
        self.assertEqual(0, self.r.t)

    def test_sem_wait_ou_desligado_responde_na_hora(self):
        chamadas = []
        fetch = lambda: chamadas.append(1) or {"found": False}
        self._run(fetch, 0)
        self._run(fetch, 10, max_s=0)
        self.assertEqual(2, len(chamadas))
        self.assertEqual(0, self.r.t)

    def test_espera_ate_achar(self):
        n = {"i": 0}

        def fetch():
            n["i"] += 1
            return {"found": n["i"] >= 3}

        self.assertTrue(self._run(fetch, 10)["found"])
        self.assertEqual(4.0, self.r.t)
        self.assertEqual(0, long_poll.waiting_now())

    def test_tempo_limitado_pelo_servidor(self):
        res = self._run(lambda: {"found": False}, 60, max_s=5)
        self.assertFalse(res["found"])
        self.assertEqual(5.0, self.r.t)
        self.assertEqual(0, long_poll.waiting_now())

    def test_teto_de_esperas_simultaneas(self):
        self.assertTrue(long_poll._acquire(1))
        try:
            chamadas = []
            self._run(lambda: chamadas.append(1) or {"found": False}, 10, waiters=1)
            self.assertEqual(1, len(chamadas))
            self.assertEqual(0, self.r.t)
        finally:
            long_poll._release()

    def test_vaga_liberada_se_a_consulta_falhar(self):
        n = {"i": 0}

        def fetch():
            n["i"] += 1
            if n["i"] == 2:
                raise RuntimeError("banco fora")
            return {"found": False}

        with self.assertRaises(RuntimeError):
            self._run(fetch, 10)
        self.assertEqual(0, long_poll.waiting_now())

    def test_contador_seguro_com_threads(self):
        def uma():
            if long_poll._acquire(100):
                long_poll._release()

        ts = [threading.Thread(target=uma) for _ in range(30)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(0, long_poll.waiting_now())

    def test_schema_aceita_ausencia_e_limita(self):
        base = {"uuid": "u", "token": "t", "execution_mode": "background"}
        self.assertEqual(0, WorkerTaskNextRequest(**base).wait_seconds)
        self.assertEqual(15, WorkerTaskNextRequest(**base, wait_seconds=15).wait_seconds)
        with self.assertRaises(ValueError):
            WorkerTaskNextRequest(**base, wait_seconds=61)


if __name__ == "__main__":
    unittest.main()
