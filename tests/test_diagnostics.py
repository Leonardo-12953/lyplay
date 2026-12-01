"""Testes da instrumentacao leve (sem servidor, sem dados reais)."""
from __future__ import annotations

import threading
import unittest

import diagnostics


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        diagnostics.reset_metrics()

    def test_cache_stats_conta_entradas_e_estima_bytes(self):
        data = {b"chave": b"x" * 100, "lista": ["abc", "def"]}
        stats = diagnostics.cache_stats(data)
        self.assertEqual(stats["entries"], 2)
        self.assertGreaterEqual(stats["estimated_bytes"], 106)

    def test_cache_registrado_aparece_no_snapshot(self):
        cache = {"a": b"12345"}
        diagnostics.register_cache("teste.cache", cache)
        snapshot = diagnostics.snapshot()
        self.assertEqual(snapshot["caches"]["teste.cache"]["entries"], 1)
        self.assertGreaterEqual(
            snapshot["caches"]["teste.cache"]["estimated_bytes"], 5)

    def test_cache_stats_reaproveita_contadores_do_bytebudgetcache(self):
        from bytecache import ByteBudgetCache

        cache = ByteBudgetCache(10000)
        cache.set("a", b"12345")
        stats = diagnostics.cache_stats(cache)
        self.assertEqual(stats["entries"], 1)
        self.assertEqual(stats["estimated_bytes"],
                         cache.stats()["estimated_bytes"])
        self.assertEqual(stats["max_bytes"], cache.max_bytes)

    def test_gauge_e_snapshot_sem_conteudo_sensivel(self):
        segredo = "nao-deve-aparecer-no-snapshot"
        cache = {"chave": segredo}
        diagnostics.register_cache("teste.sensivel", cache)
        diagnostics.register_gauge("teste.contagem", lambda: len(cache))
        snapshot = diagnostics.snapshot()
        self.assertEqual(snapshot["gauges"]["teste.contagem"], 1)
        self.assertNotIn(segredo, repr(snapshot))
        self.assertNotIn("chave", repr(snapshot))

    def test_snapshot_le_threads_e_fds(self):
        snapshot = diagnostics.snapshot()
        self.assertIsInstance(snapshot["threads"], int)
        self.assertGreaterEqual(snapshot["threads"], 1)
        # /proc/self/fd existe no Linux; em outro SO o campo pode ser None.
        if snapshot["fds"] is not None:
            self.assertGreaterEqual(snapshot["fds"], 1)

    def test_metricas_de_lock(self):
        diagnostics.record_lock(0.001, 0.002)
        locks = diagnostics.snapshot()["locks"]
        self.assertEqual(locks["count"], 1)
        self.assertGreater(locks["wait_max_s"], 0)
        self.assertGreater(locks["hold_max_s"], 0)

    def test_tracker_scrypt_mede_concorrencia(self):
        barrier = threading.Barrier(2, timeout=2)
        errors = []

        def worker():
            try:
                with diagnostics.track_scrypt():
                    barrier.wait()
            except Exception as exc:  # pragma: no cover - diagnostico do teste
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        scrypt = diagnostics.snapshot()["scrypt"]
        self.assertEqual(scrypt["count"], 2)
        self.assertGreaterEqual(scrypt["max_active"], 2)
        self.assertEqual(scrypt["active"], 0)


if __name__ == "__main__":
    unittest.main()
