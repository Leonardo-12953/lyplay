"""Testes do ByteBudgetCache: bytes, LRU, TTL, concorrencia e contadores."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor

import bytecache


class ByteBudgetCacheTests(unittest.TestCase):
    def make_cache(self, max_bytes, **kwargs):
        kwargs.setdefault("max_entry_bytes", max_bytes)
        return bytecache.ByteBudgetCache(max_bytes, **kwargs)

    def test_insercao_e_recuperacao(self):
        cache = self.make_cache(10000)
        self.assertTrue(cache.set("chave", b"valor", ttl=60))
        self.assertEqual(cache.get("chave"), b"valor")
        self.assertIn("chave", cache)
        self.assertEqual(len(cache), 1)
        self.assertIsNone(cache.get("ausente"))

    def test_eviccao_por_limite_de_bytes(self):
        unit = bytecache.entry_size("k0", b"x" * 100)
        cache = self.make_cache(unit * 3)
        for i in range(4):
            self.assertTrue(cache.set("k%d" % i, b"x" * 100))
        stats = cache.stats()
        self.assertLessEqual(stats["estimated_bytes"], cache.max_bytes)
        self.assertLessEqual(stats["entries"], 3)
        self.assertNotIn("k0", cache)
        self.assertIn("k3", cache)

    def test_politica_lru_mantem_o_mais_recente(self):
        unit = bytecache.entry_size("k0", b"x" * 100)
        cache = self.make_cache(unit * 3)
        for i in range(3):
            cache.set("k%d" % i, b"x" * 100)
        self.assertEqual(cache.get("k0"), b"x" * 100)  # k0 passa a ser o mais novo
        cache.set("k3", b"x" * 100)
        self.assertIn("k0", cache)
        self.assertNotIn("k1", cache)
        self.assertIn("k2", cache)
        self.assertIn("k3", cache)

    def test_ttl_expira_e_remove_a_entrada(self):
        agora = [100.0]
        cache = self.make_cache(
            10000, clock=lambda: agora[0])
        cache.set("curta", b"valor", ttl=10)
        agora[0] += 9
        self.assertEqual(cache.get("curta"), b"valor")
        agora[0] += 1
        self.assertIsNone(cache.get("curta"))
        self.assertEqual(cache.stats()["entries"], 0)
        self.assertEqual(cache.stats()["estimated_bytes"], 0)

    def test_lookup_preserva_vencida_para_fallback(self):
        agora = [0.0]
        cache = self.make_cache(10000, clock=lambda: agora[0])
        cache.set("chave", b"antigo", ttl=5)
        agora[0] = 10
        found, fresh, value = cache.lookup("chave")
        self.assertTrue(found)
        self.assertFalse(fresh)
        self.assertEqual(value, b"antigo")
        self.assertIsNone(cache.get("chave"))  # get remove a vencida

    def test_entradas_vencidas_liberam_espaco_antes_do_lru(self):
        agora = [0.0]
        unit = bytecache.entry_size("k0", b"x" * 100)
        cache = self.make_cache(unit * 2, clock=lambda: agora[0])
        cache.set("k0", b"x" * 100, ttl=1)
        cache.set("k1", b"x" * 100, ttl=60)
        agora[0] = 5
        cache.set("k2", b"x" * 100, ttl=60)
        self.assertNotIn("k0", cache)  # vencida foi liberada primeiro
        self.assertIn("k1", cache)     # entrada viva preservada
        self.assertIn("k2", cache)

    def test_entrada_maior_que_o_limite_e_rejeitada(self):
        cache = self.make_cache(1000, max_entry_bytes=200)
        self.assertFalse(cache.set("grande", b"x" * 500))
        self.assertEqual(cache.stats()["entries"], 0)
        self.assertEqual(cache.stats()["estimated_bytes"], 0)
        self.assertIsNone(cache.get("grande"))

    def test_rejeicao_de_substituicao_preserva_o_valor_anterior(self):
        cache = self.make_cache(1000, max_entry_bytes=200)
        cache.set("chave", b"pequeno")
        self.assertFalse(cache.set("chave", b"x" * 500))
        self.assertEqual(cache.get("chave"), b"pequeno")
        self.assertEqual(cache.stats()["entries"], 1)

    def test_substituicao_mantem_um_unico_item(self):
        cache = self.make_cache(10000)
        cache.set("chave", b"a" * 100)
        cache.set("chave", b"b" * 300)
        stats = cache.stats()
        self.assertEqual(stats["entries"], 1)
        self.assertEqual(stats["estimated_bytes"],
                         bytecache.entry_size("chave", b"b" * 300))
        self.assertEqual(cache.get("chave"), b"b" * 300)

    def test_clear_zera_contadores(self):
        cache = self.make_cache(10000)
        cache.set("a", b"1")
        cache.set("b", b"2")
        self.assertGreater(cache.stats()["estimated_bytes"], 0)
        cache.clear()
        self.assertEqual(cache.stats(), {
            "entries": 0,
            "estimated_bytes": 0,
            "max_bytes": cache.max_bytes,
            "max_entry_bytes": cache.max_entry_bytes,
        })
        self.assertEqual(len(cache), 0)

    def test_contabilizacao_aproximada_e_coerente(self):
        cache = self.make_cache(100000)
        itens = [("a", b"x" * 10), ("b", {"lista": [1, 2, 3]})]
        esperado = 0
        for chave, valor in itens:
            cache.set(chave, valor)
            esperado += bytecache.entry_size(chave, valor)
        self.assertEqual(cache.stats()["entries"], 2)
        self.assertEqual(cache.stats()["estimated_bytes"], esperado)

    def test_deteccao_de_tamanho_de_estruturas(self):
        pequeno = bytecache.estimate_size({"a": "b"})
        grande = bytecache.estimate_size({"a": "b" * 1000})
        self.assertGreater(grande, pequeno)
        self.assertEqual(bytecache.estimate_size(b"abc"), 3)

    def test_concorrencia_mantem_orcamento_e_contadores(self):
        unit = bytecache.entry_size("chave00", b"x" * 64)
        cache = self.make_cache(unit * 20)

        def gravar(i):
            return cache.set("chave%02d" % i, b"x" * 64)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(gravar, range(100)))

        stats = cache.stats()
        self.assertLessEqual(stats["estimated_bytes"], cache.max_bytes)
        self.assertLessEqual(stats["entries"], 20)
        self.assertGreaterEqual(stats["estimated_bytes"], 0)
        # Leituras concorrentes nao corrompem os contadores.
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda i: cache.get("chave%02d" % i), range(100)))
        self.assertLessEqual(cache.stats()["estimated_bytes"], cache.max_bytes)

    def test_repr_nao_expoe_conteudo(self):
        cache = self.make_cache(10000)
        cache.set("segredo", "token-privado")
        texto = repr(cache)
        self.assertNotIn("segredo", texto)
        self.assertNotIn("token-privado", texto)

    def test_env_bytes_valida_entrada(self):
        nome = "LYPLAY_TESTE_BYTES"
        antigo = os.environ.get(nome)
        try:
            os.environ[nome] = "4096"
            self.assertEqual(bytecache.env_bytes(nome, 1000), 4096)
            os.environ[nome] = "abc"
            self.assertEqual(bytecache.env_bytes(nome, 1000), 1000)
            os.environ[nome] = "-5"
            self.assertEqual(bytecache.env_bytes(nome, 1000), 1000)
            os.environ.pop(nome)
            self.assertEqual(bytecache.env_bytes(nome, 1000), 1000)
        finally:
            if antigo is None:
                os.environ.pop(nome, None)
            else:
                os.environ[nome] = antigo


if __name__ == "__main__":
    unittest.main()
