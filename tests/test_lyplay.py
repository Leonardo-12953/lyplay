"""Testes de seguranca e persistencia do LYPlay (sem acesso a sites externos).

Uso: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import http.client
import io
import ipaddress
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

TMP = tempfile.mkdtemp(prefix="lyplay-test-")
os.environ["LYPLAY_DATA_DIR"] = TMP
os.environ["LYPLAY_COOKIE_SECURE"] = "0"   # WSGI local: sem Secure
os.environ["LYPLAY_SCRYPT_N"] = "8192"     # scrypt mais rapido nos testes

import auth  # noqa: E402
import bytecache  # noqa: E402
import diagnostics  # noqa: E402
import netguard  # noqa: E402
import server  # noqa: E402
import wsgi  # noqa: E402

DATA = Path(TMP)
ADMIN_PASS = "senha-admin-de-teste"
GUEST_PASS = "senha-convidade-teste"
LINK1 = "https://site.teste/pt/detail/drama/serie-1/1"
LINK2 = "https://site.teste/pt/detail/drama/serie-2/1"
LINK3 = "https://site.teste/pt/detail/movie/filme-1"


class _QuietHandler(server.Handler):
    """Handler de teste: usa a mesma logica, mas sem poluir a saida."""

    def log_message(self, fmt, *args):
        pass


class Client:
    """Cliente WSGI minimo, com jar de cookies e CSRF automatico."""

    def __init__(self, host="localhost"):
        self.host = host
        self.cookies: dict[str, str] = {}
        self.csrf = ""

    def request(self, method, path, body=None, extra_headers=None, origin=True):
        payload = b"" if body is None else json.dumps(body).encode()
        headers = {}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if origin:
            headers["Origin"] = f"http://{self.host}"
        if method != "GET" and self.csrf:
            headers["X-CSRF-Token"] = self.csrf
        for key, value in (extra_headers or {}).items():
            headers[key.replace("_", "-").upper()] = value
        path = path or "/"
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": path.split("?", 1)[0],
            "QUERY_STRING": path.split("?", 1)[1] if "?" in path else "",
            "SERVER_NAME": self.host,
            "SERVER_PORT": "80",
            "wsgi.url_scheme": "http",
            "wsgi.input": io.BytesIO(payload),
            "CONTENT_LENGTH": str(len(payload)),
            "CONTENT_TYPE": "application/json",
            "HTTP_HOST": self.host,
        }
        for key, value in headers.items():
            environ["HTTP_" + key.upper().replace("-", "_")] = value

        captured = {}

        def start(status, response_headers, exc_info=None):
            captured["status"] = status
            captured["headers"] = response_headers

        chunks = wsgi.application(environ, start)
        for key, value in captured.get("headers", []):
            if key.lower() != "set-cookie":
                continue
            pair = value.split(";", 1)[0]
            if "=" not in pair:
                continue
            name, val = pair.split("=", 1)
            if val:
                self.cookies[name] = val
                if name == auth.CSRF_COOKIE:
                    self.csrf = val
            else:
                self.cookies.pop(name, None)
                if name == auth.CSRF_COOKIE:
                    self.csrf = ""
        raw = b"".join(chunks)
        self.last_raw = raw
        self.last_headers = captured.get("headers", [])
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            parsed = None
        return int(captured["status"].split()[0]), captured.get("headers", []), parsed

    def fetch_csrf(self):
        status, _, data = self.request("POST", "/api/auth/csrf", {})
        assert status == 200 and data and data.get("csrf")
        self.csrf = data["csrf"]
        return data["csrf"]

    def login(self, username, password):
        self.fetch_csrf()
        return self.request("POST", "/api/login", {
            "username": username, "password": password})


class LYPlayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(shutil.rmtree, TMP, True)

    def setUp(self):
        for name in ("links.txt", "users.json", "sessions.json", "state.json",
                     ".lyplay.lock", "library-cache.json"):
            (DATA / name).unlink(missing_ok=True)
        auth.create_user("leonardo", "Leonardo", ADMIN_PASS, "admin")
        if (DATA / "state").exists():
            shutil.rmtree(DATA / "state")
        auth._rate_hits.clear()
        server._cache.clear()
        server._media_cache.clear()
        server._rewritten.clear()
        server._image_cache.clear()
        server._link_mtime = 0
        server._links_cache = []
        server._library_refreshing = False
        server._library_last_refresh_attempt = 0.0
        self._real_expand_library = server.expand_library
        netguard._learned_hosts.clear()
        netguard._dns_cache.clear()
        # expand_library() normalmente faz requisicoes aos sites: nos testes
        # queremos apenas verificar autorizacao e persistencia.
        patcher = patch.object(server, "expand_library", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)
        (DATA / "links.txt").write_text(LINK1 + "\n", encoding="utf-8")
        server.sync_source_hosts()

    # ---------------- auxiliares ----------------

    def admin(self):
        c = Client()
        status, _, _ = c.login("leonardo", ADMIN_PASS)
        self.assertEqual(status, 200)
        return c

    def guest(self):
        auth.create_user("convidado", "Convidado", GUEST_PASS, "guest")
        c = Client()
        status, _, _ = c.login("convidado", GUEST_PASS)
        self.assertEqual(status, 200)
        return c

    # ---------------- testes ----------------

    def test_api_sem_sessao_devolve_401(self):
        c = Client()
        for method, path in (("GET", "/api/auth/me"), ("GET", "/api/state"),
                             ("GET", "/api/library"), ("POST", "/api/state"),
                             ("POST", "/api/links/append"), ("POST", "/api/reload")):
            with self.subTest(method=method, path=path):
                status, _, data = c.request(method, path, {} if method == "POST" else None)
                self.assertEqual(status, 401)
                self.assertIn("Entre", data["error"])

    def test_login_csrf_sessao_e_cookies(self):
        c = Client()
        token = c.fetch_csrf()
        self.assertEqual(len(token), 64)
        status, headers, data = c.login("leonardo", ADMIN_PASS)
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["role"], "admin")
        self.assertNotIn("password", data["user"])
        set_cookies = [v for k, v in headers if k.lower() == "set-cookie"]
        session_cookie = next(v for v in set_cookies if v.startswith(auth.SESSION_COOKIE))
        self.assertIn("HttpOnly", session_cookie)
        self.assertIn("SameSite=Strict", session_cookie)
        self.assertIn("Path=/", session_cookie)
        status, _, data = c.request("GET", "/api/auth/me")
        self.assertEqual(status, 200)
        self.assertEqual(data["user"]["id"], "leonardo")

    def test_csrf_obrigatorio_nos_posts(self):
        c = Client()
        c.fetch_csrf()
        status, _, _ = c.request("POST", "/api/login", {
            "username": "leonardo", "password": ADMIN_PASS},
            extra_headers={"X-CSRF-Token": ""})
        self.assertEqual(status, 403)
        c.fetch_csrf()
        status, _, _ = c.request("POST", "/api/login", {
            "username": "leonardo", "password": ADMIN_PASS})
        self.assertEqual(status, 200)
        # Com sessao, o token precisa casar com o da sessao (nao qualquer cookie).
        c.cookies[auth.CSRF_COOKIE] = "0" * 64
        status, _, _ = c.request("POST", "/api/state", {"favorites": []})
        self.assertEqual(status, 403)

    def test_origem_exigida_no_login(self):
        c = Client()
        c.fetch_csrf()
        status, _, _ = c.request("POST", "/api/login", {
            "username": "leonardo", "password": ADMIN_PASS},
            extra_headers={"Origin": "https://atacante.example"})
        self.assertEqual(status, 403)

    def test_admin_bloqueia_convidado(self):
        g = self.guest()
        for method, path, body in (
            ("GET", "/api/links", None),
            ("GET", "/api/admin/users", None),
            ("GET", "/api/admin/status", None),
            ("POST", "/api/links", {"text": LINK2}),
            ("POST", "/api/admin/users", {
                "id": "novo", "name": "Novo", "password": GUEST_PASS, "role": "guest"}),
        ):
            with self.subTest(method=method, path=path):
                status, _, data = g.request(method, path, body)
                self.assertEqual(status, 403)
                self.assertTrue(data["error"])

    def test_identidade_so_da_sessao(self):
        g = self.guest()
        status, _, _ = g.request("POST", "/api/state?user=leonardo", {
            "favorites": ["so-do-convidado"]},
            extra_headers={"X-LYPlay-User": "leonardo"})
        self.assertEqual(status, 200)
        self.assertEqual(server.read_state("convidado")["favorites"], ["so-do-convidado"])
        self.assertEqual(server.read_state("leonardo")["favorites"], [])
        status, _, data = g.request("GET", "/api/state?user=leonardo")
        self.assertEqual(status, 200)
        self.assertEqual(data["favorites"], ["so-do-convidado"])

    def test_append_e_replace_e_dedupe(self):
        g = self.guest()
        status, _, data = g.request("POST", "/api/links/append", {"links": [LINK2, LINK2]})
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 2)
        self.assertNotIn("links", data)  # convidado nao recebe URLs brutas
        self.assertIn("site.teste", data["hosts"])
        status, _, data = self.admin().request("POST", "/api/links/append", {"links": [LINK2]})
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["links"].count(LINK2), 1)
        status, _, data = self.admin().request("POST", "/api/links", {"text": LINK1 + "\n" + LINK3})
        self.assertEqual(status, 200)
        self.assertEqual(data["links"], [LINK1, LINK3])

    def test_catalogo_nao_devolve_url_bruta(self):
        g = self.guest()
        item = {"id": "x", "title": "Titulo", "host": "site.teste",
                "sourceUrl": LINK1}
        with patch.object(server, "expand_library", return_value=[item]):
            status, _, data = g.request("GET", "/api/library")
        self.assertEqual(status, 200)
        self.assertNotIn("sourceUrl", data["items"][0])
        self.assertEqual(data["items"][0]["host"], "site.teste")

    def test_biblioteca_cache_em_disco_e_invalidado_pelos_links(self):
        g = self.guest()
        item1 = {"id": "1", "title": "Primeiro", "host": "site.teste",
                 "sourceUrl": LINK1, "seasons": [], "variants": []}
        item2 = {"id": "2", "title": "Segundo", "host": "site.teste",
                 "sourceUrl": LINK2, "seasons": [], "variants": []}
        with patch.object(server, "expand_library", return_value=[item1]):
            status, _, data = g.request("GET", "/api/library")
        self.assertEqual((status, data["items"][0]["title"]), (200, "Primeiro"))
        self.assertTrue((DATA / "library-cache.json").exists())
        # Mesmo links.txt: serve do disco sem re-expandir.
        with patch.object(server, "expand_library", return_value=[item2]) as mock_expand:
            status, _, data = g.request("GET", "/api/library")
        self.assertEqual(data["items"][0]["title"], "Primeiro")
        mock_expand.assert_not_called()
        # Links mudaram: fingerprint diferente forca remontagem.
        (DATA / "links.txt").write_text(LINK2 + "\n", encoding="utf-8")
        server._link_mtime = 0
        with patch.object(server, "expand_library", return_value=[item2]):
            status, _, data = g.request("GET", "/api/library")
        self.assertEqual(data["items"][0]["title"], "Segundo")

    def test_expand_library_paralela_preserva_ordem_e_fallback(self):
        def fake_meta(url):
            if url == LINK2:
                raise urllib.error.URLError(TimeoutError("timed out"))
            time.sleep(0.05)
            return {"id": "1", "param": "serie-1", "host": "site.teste",
                    "category": "series", "title": "Primeiro", "sourceUrl": url,
                    "seasons": [], "variants": []}

        with patch.object(server, "expand_library", wraps=self._real_expand_library), \
             patch.object(server, "read_links", return_value=[LINK1, LINK2]), \
             patch.object(server, "meta_from_page", side_effect=fake_meta):
            items = server.expand_library()
        self.assertEqual([i["id"] for i in items], ["1", "serie"])
        self.assertTrue(items[1].get("unavailable"))

    def test_meta_from_page_filtra_variantes_para_ptbr(self):
        page = {"props": {"pageProps": {
            "id": "9", "websiteParam": "serie-en", "name": "Titulo Teste",
            "category": "1", "coverVerticalUrl": "", "tagNameList": [],
            "dubbingList": [
                {"websiteParam": "serie-pt", "dubLang": "pt",
                 "category": "1", "name": "Titulo PT"},
                {"websiteParam": "serie-en", "dubLang": "en",
                 "category": "1", "name": "Titulo EN"},
                {"websiteParam": "serie-es", "dubLang": "es",
                 "category": "1", "name": "Titulo ES"},
            ],
            "episodeVo": [{"seriesNo": 1, "subtitlingList": [
                {"languageAbbr": "pt", "language": "Portugues",
                 "subtitlingUrl": "https://site.teste/pt.vtt"},
                {"languageAbbr": "en", "language": "English",
                 "subtitlingUrl": "https://site.teste/en.vtt"},
            ]}],
            "seasons": [],
        }}}
        html = ('<script id="__NEXT_DATA__" type="application/json">'
                + json.dumps(page) + '</script>').encode()
        with patch.object(server, "get_source", return_value=(html, {})):
            meta = server.meta_from_page(LINK1)
        self.assertEqual(meta["langs"], ["pt"])
        self.assertEqual([v["param"] for v in meta["variants"]], ["serie-pt"])
        self.assertEqual(meta["variants"][0]["lang"], "pt")

    def test_build_episode_mapeia_1080p_com_prioridade(self):
        def entry(code, name):
            return {"mediaUrl": f"https://site.teste/{name}.m3u8", "currentDefinition": code}

        page = {"props": {"pageProps": {
            "mediaInfoList": [
                entry("GROOT_FD", "360"),
                entry("GROOT_SD", "720"),
                entry("GROOT_FHD", "1080"),
                entry("GROOT_LD", "540"),
            ],
            "episodeVo": [{"seriesNo": 1, "subtitlingList": []}],
        }}}
        html = ('<script id="__NEXT_DATA__" type="application/json">'
                + json.dumps(page) + '</script>').encode()
        with patch.object(server, "get_source", return_value=(html, {})), \
             patch.object(netguard, "_resolve",
                          return_value=[ipaddress.ip_address("93.184.216.34")]):
            data = server.build_episode("site.teste", "serie-1", 1, False, fresh=True)
        self.assertEqual([s["label"] for s in data["sources"]],
                         ["1080p", "720p", "540p", "360p"])

    def test_group_library_items_agrupa_temporadas_e_separa_spinoff(self):
        def item(id_, title, param, seasons, parent=None, variant=None, category="series"):
            return {"id": id_, "title": title, "rawName": title, "category": category,
                    "host": "site.teste", "param": param, "parentId": parent,
                    "variantLabel": variant, "totalEpisodes": 12,
                    "seasons": seasons, "langs": ["pt"]}

        dex1 = item("1", "Dexter Temporada 1", "dexter-s1", [
            {"name": "Temporada 1", "param": "dexter-s1", "episodes": 12},
            {"name": "Temporada 2", "param": "dexter-s2", "episodes": 0}])
        dex2 = item("2", "Dexter Temporada 2", "dexter-s2", [
            {"name": "Temporada 1", "param": "dexter-s1", "episodes": 0},
            {"name": "Temporada 2", "param": "dexter-s2", "episodes": 12}], parent="1")
        dex3 = item("3", "Dexter Temporada 3", "dexter-s3", [
            {"name": "Temporada 3", "param": "dexter-s3", "episodes": 12}], parent="1")
        dex_pt = item("1pt", "Dexter Temporada 1 · Áudio PT", "dexter-s1-pt", [
            {"name": "Temporada 1", "param": "dexter-s1-pt", "episodes": 12}],
            parent="1", variant="Áudio PT")
        spinoff = item("9", "Dexter: Pecado Original", "dexter-po", [
            {"name": "not_season", "param": "dexter-po", "episodes": 10}])

        cards = server.group_library_items([dex1, dex2, spinoff, dex3, dex_pt])
        self.assertEqual([c["title"] for c in cards],
                         ["Dexter", "Dexter: Pecado Original"])
        dexter = cards[0]
        self.assertEqual([s["name"] for s in dexter["seasons"]],
                         ["Temporada 1", "Temporada 2", "Temporada 3"])
        self.assertEqual([s["param"] for s in dexter["seasons"]],
                         ["dexter-s1", "dexter-s2", "dexter-s3"])
        self.assertEqual([a["param"] for a in dexter["seasons"][0]["alts"]],
                         ["dexter-s1-pt"])
        self.assertEqual(set(dexter["ids"]), {"1", "2", "3", "1pt"})
        self.assertEqual(cards[1]["id"], "9")

    def test_group_library_items_base_sem_numero_e_t2(self):
        base = {"id": "20", "title": "A Imperatriz", "rawName": "A Imperatriz",
                "category": "series", "host": "site.teste", "param": "imp-1",
                "totalEpisodes": 6, "langs": ["pt"],
                "seasons": [{"name": "Temporada 1", "param": "imp-1", "episodes": 6},
                            {"name": "Temporada 2", "param": "imp-2", "episodes": 0}]}
        t2 = {"id": "21", "title": "A Imperatriz Temporada 2",
              "rawName": "A Imperatriz Temporada 2", "category": "series",
              "host": "site.teste", "param": "imp-2", "parentId": "20",
              "totalEpisodes": 6, "langs": ["pt"],
              "seasons": [{"name": "Temporada 1", "param": "imp-1", "episodes": 0},
                          {"name": "Temporada 2", "param": "imp-2", "episodes": 6}]}
        cards = server.group_library_items([base, t2])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["title"], "A Imperatriz")
        self.assertEqual(cards[0]["id"], "20")
        self.assertEqual([s["name"] for s in cards[0]["seasons"]],
                         ["Temporada 1", "Temporada 2"])

    def test_group_library_items_dedupe_audio_filme(self):
        main = {"id": "10", "title": "Filme Teste", "rawName": "Filme Teste",
                "category": "movie", "host": "site.teste", "param": "filme-1",
                "totalEpisodes": 1, "langs": ["pt"],
                "seasons": [{"name": "Parte 1", "param": "filme-1", "episodes": 1}]}
        var = {"id": "11", "title": "Filme Teste · Áudio PT",
               "rawName": "Filme Teste", "category": "movie",
               "host": "site.teste", "param": "filme-1-pt", "parentId": "10",
               "variantLabel": "Áudio PT", "totalEpisodes": 1, "langs": ["pt"],
               "seasons": [{"name": "Parte 1", "param": "filme-1-pt", "episodes": 1}]}
        cards = server.group_library_items([main, var])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["id"], "10")
        self.assertEqual(cards[0]["title"], "Filme Teste")
        self.assertEqual(set(cards[0].get("ids") or []), {"10", "11"})

    def test_fetch_por_host_limita_concorrencia(self):
        lock = threading.Lock()
        active = {}
        peak = {}

        def fake_meta(url):
            host = urllib.parse.urlparse(url).netloc
            with lock:
                active[host] = active.get(host, 0) + 1
                peak[host] = max(peak.get(host, 0), active[host])
            try:
                time.sleep(0.05)
                return {"id": url}
            finally:
                with lock:
                    active[host] -= 1

        urls = [f"https://h{n}.teste/pt/detail/drama/serie-{i}/1"
                for n in (1, 2) for i in range(3)]
        try:
            with patch.object(server, "meta_from_page", side_effect=fake_meta):
                results = server._fetch_metas_parallel(urls)
        finally:
            for host in ("h1.teste", "h2.teste"):
                server._host_last_start.pop(host, None)
                server._host_cooldown_until.pop(host, None)
                server._host_fetch_semaphores.pop(host, None)
        self.assertTrue(all(err is None for _res, err in results.values()))
        self.assertEqual(len(results), 6)
        self.assertTrue(all(count <= 2 for count in peak.values()))

    def test_fetch_429_entra_em_cooldown(self):
        calls = []

        def fake_meta(url):
            calls.append(url)
            if "h429.test" in url:
                raise urllib.error.HTTPError(
                    url, 429, "Too Many Requests", None, io.BytesIO(b"rate limited"))
            return {"id": url}

        bad1 = "https://h429.test/pt/detail/drama/serie-1/1"
        bad2 = "https://h429.test/pt/detail/drama/serie-2/1"
        good = "https://ok.test/pt/detail/drama/serie-3/1"
        try:
            with patch.object(server, "meta_from_page", side_effect=fake_meta):
                results = server._fetch_metas_parallel([bad1, bad2, good])
        finally:
            server._host_last_start.pop("h429.test", None)
            server._host_cooldown_until.pop("h429.test", None)
            server._host_fetch_semaphores.pop("h429.test", None)
        self.assertEqual(calls.count(bad1), 1)
        self.assertNotIn(bad2, calls)
        self.assertIsNotNone(results[bad1][1])
        self.assertIsNotNone(results[bad2][1])
        self.assertIsNone(results[good][1])

    def test_biblioteca_degradada_mescla_e_mantem_anterior(self):
        def card(i, unavailable=False, seasons=2):
            all_seasons = [
                {"name": "Temporada 1", "param": f"p{i}s1", "episodes": 10},
                {"name": "Temporada 2", "param": f"p{i}s2", "episodes": 10},
            ]
            return {"id": str(i), "title": f"Obra {i}", "category": "series",
                    "host": "h.test", "param": f"p{i}s1",
                    "totalEpisodes": 10, "unavailable": unavailable,
                    "seasons": all_seasons[:seasons]}

        prev = [card(i) for i in range(10)]
        new = [card(0, unavailable=True, seasons=0), card(1, seasons=1)]
        new += [card(i) for i in range(2, 7)]
        self.assertTrue(server._library_is_degraded(new, prev))
        self.assertTrue(server._library_is_degraded(
            [card(i, unavailable=(i < 3)) for i in range(10)], prev))
        self.assertFalse(server._library_is_degraded(
            [card(i) for i in range(10)], prev))

        merged = server._merge_library_items(new, prev)
        self.assertEqual(len(merged), 10)
        by_title = {c["title"]: c for c in merged}
        self.assertFalse(by_title["Obra 0"].get("unavailable"))
        self.assertEqual(len(by_title["Obra 0"]["seasons"]), 2)
        self.assertEqual(len(by_title["Obra 1"]["seasons"]), 2)

    _PNG_1PX = None

    def _png_bytes(self):
        import base64
        return base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")

    def _cleanup_cover(self, cover_id, host):
        server._host_last_start.pop(host, None)
        server._host_cooldown_until.pop(host, None)
        server._host_fetch_semaphores.pop(host, None)
        with server._cover_registry_lock:
            server._cover_registry.pop(cover_id, None)
        covers = server.storage.path("covers")
        for path in covers.glob(f"{cover_id}.*"):
            path.unlink(missing_ok=True)

    def test_cover_cache_hit_etag_304_e_headers(self):
        url = "https://site.teste/covers/poster-etag.png"
        cover_id = server._register_cover(url, "site.teste")
        calls = []

        def fake_get(u, timeout=10, headers=None, purpose="asset", max_bytes=None):
            calls.append(u)
            return self._png_bytes(), {"Content-Type": "image/png"}, u

        guest = self.guest()
        try:
            with patch.object(netguard, "get", side_effect=fake_get):
                status, headers, _data = guest.request("GET", f"/covers/{cover_id}/card")
                self.assertEqual(status, 200)
                got = {k.lower(): v for k, v in headers}
                self.assertIn("max-age=2592000", got.get("cache-control", ""))
                self.assertIn("private", got.get("cache-control", ""))
                etag = got.get("etag", "")
                self.assertTrue(etag)
                self.assertEqual(len(calls), 1)
                status2, _h2, _d2 = guest.request(
                    "GET", f"/covers/{cover_id}/card",
                    extra_headers={"If-None-Match": etag})
                self.assertEqual(status2, 304)
                self.assertEqual(len(calls), 1)
        finally:
            self._cleanup_cover(cover_id, "site.teste")

    def test_cover_recusa_sem_sessao_e_hash_desconhecido(self):
        anon = Client()
        status, _h, _d = anon.request("GET", "/covers/" + "0" * 40 + "/card")
        self.assertEqual(status, 401)
        guest = self.guest()
        with patch.object(netguard, "get") as mock_get:
            status, _h, _d = guest.request("GET", "/covers/" + "0" * 40 + "/card")
            self.assertEqual(status, 404)
            mock_get.assert_not_called()

    def test_cover_singleflight_e_stale_if_error(self):
        url = "https://covers429.teste/poster.png"
        cover_id = server._register_cover(url, "covers429.teste")
        calls = []

        def fake_ok(u, timeout=10, headers=None, purpose="asset", max_bytes=None):
            calls.append(u)
            time.sleep(0.05)
            return self._png_bytes(), {"Content-Type": "image/png"}, u

        def fake_429(u, timeout=10, headers=None, purpose="asset", max_bytes=None):
            raise urllib.error.HTTPError(u, 429, "Too Many Requests", None,
                                         io.BytesIO(b"rate limited"))

        try:
            with patch.object(netguard, "get", side_effect=fake_ok):
                from concurrent.futures import ThreadPoolExecutor as _Pool
                with _Pool(max_workers=5) as pool:
                    results = list(pool.map(lambda _i: server._fetch_cover(cover_id, "card"), range(5)))
            self.assertEqual(len(calls), 1)
            self.assertTrue(all(r[0] == results[0][0] for r in results))
            # Envelhece o meta e confirma stale-if-error apos um 429.
            meta_path = server._cover_meta_path(cover_id)
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["fetched_at"] = 0
            server.storage.atomic_write_json(meta_path, meta)
            with patch.object(netguard, "get", side_effect=fake_429):
                stale_data, _ctype, _etag = server._fetch_cover(cover_id, "card")
            self.assertIsNotNone(server._image_signature_ext(stale_data))
            self.assertNotEqual(server._host_cooldown_until.get("covers429.teste", 0), 0)
        finally:
            self._cleanup_cover(cover_id, "covers429.teste")

    def test_cover_chave_muda_com_a_url(self):
        h1 = server._register_cover("https://site.teste/covers/a.png?x=1", "site.teste")
        h2 = server._register_cover("https://site.teste/covers/a.png?x=2", "site.teste")
        self.assertNotEqual(h1, h2)
        for cid in (h1, h2):
            self._cleanup_cover(cid, "site.teste")

    def test_netguard_tenta_proximo_ip_apos_timeout(self):
        ips = [ipaddress.ip_address("93.184.216.34"),
               ipaddress.ip_address("93.184.216.35")]
        attempts = []

        class FakeResp:
            headers = {}

            def __init__(self):
                self._sent = False

            def read(self, _n=-1):
                if not self._sent:
                    self._sent = True
                    return b"ok"
                return b""

        class FakeOpener:
            def __init__(self, ip):
                self.ip = ip

            def open(self, req, timeout=None):
                attempts.append((str(self.ip), timeout))
                if str(self.ip) == str(ips[0]):
                    raise urllib.error.URLError(TimeoutError("timed out"))
                return FakeResp()

        def fake_build_opener(*handlers):
            pinned = [h._pinned_ip for h in handlers if hasattr(h, "_pinned_ip")]
            return FakeOpener(pinned[-1])

        netguard.add_source_host("example.test")
        try:
            with patch.object(netguard, "_resolve", return_value=ips), \
                 patch.object(urllib.request, "build_opener", side_effect=fake_build_opener):
                data, _headers, _target = netguard.get(
                    "https://example.test/x", timeout=10, purpose="source")
        finally:
            netguard._source_hosts.discard("example.test")
        self.assertEqual(data, b"ok")
        self.assertEqual([a[0] for a in attempts], [str(ips[0]), str(ips[1])])
        self.assertTrue(all(timeout <= 5.0 for _ip, timeout in attempts))

    def test_play_sempre_busca_fresco(self):
        g = self.guest()
        calls = []

        def fake_build(host, param, ep, is_movie=False, fresh=False):
            calls.append(fresh)
            return {"sources": [{"url": "https://site.teste/lista.m3u8",
                                 "label": "720p"}], "subtitles": []}

        with patch.object(server, "build_episode", side_effect=fake_build):
            status, _, data = g.request(
                "GET", "/api/play?host=site.teste&param=serie-1&ep=1")
        self.assertEqual(status, 200)
        self.assertEqual(calls, [True])

    def test_append_concorrente_preserva_todos(self):
        def append(i):
            server.append_links([f"https://site.teste/pt/detail/drama/serie-{i}/1"])

        threads = [threading.Thread(target=append, args=(i,)) for i in range(10, 22)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(server.read_links()), 13)  # 1 inicial + 12

    def test_persistencia_e_progresso_por_usuario(self):
        a, g = self.admin(), self.guest()
        entry = {"itemId": "x", "ep": 2, "time": 42, "duration": 100, "updated": 123}
        self.assertEqual(g.request("POST", "/api/state", {"progress": {"x|1|2": entry}})[0], 200)
        self.assertEqual(a.request("POST", "/api/state", {"progress": {"x|1|2": {
            "itemId": "x", "ep": 2, "time": 10, "duration": 100, "updated": 1}}})[0], 200)
        self.assertEqual(server.read_state("convidado")["progress"]["x|1|2"]["time"], 42)
        self.assertEqual(server.read_state("leonardo")["progress"]["x|1|2"]["time"], 10)
        # Nova sessao (simula reinicio): dados continuam no disco.
        g2 = Client()
        self.assertEqual(g2.login("convidado", GUEST_PASS)[0], 200)
        status, _, data = g2.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(data["progress"]["x|1|2"]["time"], 42)

    def test_logout_e_troca_de_senha_encerram_sessao(self):
        c = self.admin()
        self.assertEqual(c.request("POST", "/api/account/password", {
            "current": "errada", "new": "outra-senha-longa"})[0], 400)
        self.assertEqual(c.request("POST", "/api/account/password", {
            "current": ADMIN_PASS, "new": "nova-senha-longa"})[0], 200)
        self.assertEqual(c.request("GET", "/api/auth/me")[0], 401)
        auth.set_password("leonardo", ADMIN_PASS)  # restaura para os outros testes
        c2 = self.admin()
        self.assertEqual(c2.request("POST", "/api/logout", {})[0], 200)
        self.assertEqual(c2.request("GET", "/api/auth/me")[0], 401)

    def test_bloqueio_apos_falhas_sem_revelar_usuario(self):
        mensagens = []
        for user in ("leonardo", "inexistente"):
            c = Client()
            c.fetch_csrf()
            for _ in range(5):
                status, _, data = c.request("POST", "/api/login", {
                    "username": user, "password": "senha-errada"})
                self.assertEqual(status, 401)
            mensagens.append(data["error"])
        self.assertEqual(mensagens[0], mensagens[1])
        self.assertGreater(auth.get_user("leonardo")["locked_until"], 0)
        auth.set_disabled("leonardo", False)

    def test_admin_pode_bloquear_e_nao_se_bloqueia(self):
        self.guest()
        a = self.admin()
        self.assertEqual(a.request("POST", "/api/admin/users/state", {
            "id": "leonardo", "disabled": True})[0], 400)
        self.assertEqual(a.request("POST", "/api/admin/users/role", {
            "id": "leonardo", "role": "guest"})[0], 400)
        self.assertEqual(a.request("POST", "/api/admin/users/state", {
            "id": "convidado", "disabled": True})[0], 200)
        g = Client()
        self.assertEqual(g.login("convidado", GUEST_PASS)[0], 401)
        self.assertEqual(a.request("POST", "/api/admin/users/state", {
            "id": "convidado", "disabled": False})[0], 200)

    def test_ssrf_e_hosts_privados_bloqueados(self):
        import ipaddress
        for url in ("http://127.0.0.1/x", "http://169.254.169.254/latest/meta-data/",
                    "https://10.0.0.5/", "https://localhost/x"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    netguard.validate_url(url, "asset")
        with self.assertRaises(ValueError):
            netguard.validate_host("metadata.google.internal", "asset")
        self.assertTrue(netguard._ip_blocked(ipaddress.ip_address("169.254.169.254")))
        # Host publico mas nao cadastrado tambem e recusado.
        with self.assertRaises(ValueError):
            netguard.validate_url("https://example.com/x", "asset", resolve=False)

    def test_static_e_path_traversal(self):
        c = Client()
        status, _, _ = c.request("GET", "/")
        self.assertEqual(status, 200)
        status, _, _ = c.request("GET", "/app.js")
        self.assertEqual(status, 200)
        status, _, _ = c.request("GET", "/../auth.py")
        self.assertEqual(status, 404)

    def test_formulario_criar_usuario_identifica_campo_senha(self):
        html = (server.STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIn('<label for="newUserPass">Senha</label>', html)
        self.assertIn('id="newUserPass"', html)
        self.assertIn('autocomplete="new-password"', html)

    def test_reload_exige_post_e_sessao(self):
        c = self.admin()
        self.assertEqual(c.request("GET", "/api/reload")[0], 404)
        self.assertEqual(c.request("POST", "/api/reload", {})[0], 200)

    def test_media_e_image_exigem_sessao(self):
        c = Client()
        for path in ("/media?url=https%3A%2F%2Fsite.teste%2Fseg.ts&host=site.teste",
                     "/image?url=https%3A%2F%2Fsite.teste%2Fcover.jpg"):
            with self.subTest(path=path):
                status, _, data = c.request("GET", path)
                self.assertEqual(status, 401)
                self.assertIn("Entre", data["error"])

    def test_image_proxy_envia_user_agent_e_referer_do_site(self):
        c = self.admin()
        target = "https://site.teste/cover.jpg"
        url = ("/image?url=" + urllib.parse.quote(target, safe="")
               + "&host=" + urllib.parse.quote("site.teste", safe=""))
        fake_ip = [ipaddress.ip_address("93.184.216.34")]
        captured = {}

        def fake_get(url, timeout=20, headers=None, purpose="asset"):
            captured["headers"] = dict(headers or {})
            return b"\x89PNG\r\n\x1a\n", {"Content-Type": "image/png"}, url

        with patch.object(netguard, "_resolve", return_value=fake_ip), \
             patch.object(netguard, "get", side_effect=fake_get):
            status, _, _ = c.request("GET", url)
        self.assertEqual(status, 200)
        self.assertEqual(captured["headers"]["User-Agent"], server.UA)
        self.assertEqual(captured["headers"]["Referer"], "https://site.teste/")
        self.assertEqual(captured["headers"]["Origin"], "https://site.teste")
        self.assertEqual(server._image_cache.stats()["entries"], 1)
        self.assertLessEqual(server._image_cache.stats()["estimated_bytes"],
                             server._image_cache.max_bytes)

    def test_media_bloqueia_content_type_fora_da_allowlist(self):
        c = self.admin()
        target = "https://site.teste/seg.ts"
        url = "/media?url=" + urllib.parse.quote(target, safe="") + "&host=site.teste"
        fake_ip = [ipaddress.ip_address("93.184.216.34")]
        with patch.object(netguard, "_resolve", return_value=fake_ip), \
             patch.object(server, "_fetch_asset", return_value=(
                b"<html>malicioso</html>", {"Content-Type": "text/html"}, target)):
            status, _, data = c.request("GET", url)
        self.assertEqual(status, 400)
        self.assertIn("midia", data["error"])

    def test_media_hls_reescreve_segmentos_e_mantem_nosniff(self):
        c = self.admin()
        target = "https://site.teste/lista.m3u8"
        url = "/media?url=" + urllib.parse.quote(target, safe="") + "&host=site.teste"
        playlist = b"#EXTM3U\n#EXT-X-VERSION:3\nhttps://site.teste/seg1.ts\n"
        fake_ip = [ipaddress.ip_address("93.184.216.34")]
        with patch.object(netguard, "_resolve", return_value=fake_ip), \
             patch.object(server, "_fetch_asset", return_value=(
                playlist, {"Content-Type": "application/vnd.apple.mpegurl"}, target)):
            status, _, _ = c.request("GET", url)
        self.assertEqual(status, 200)
        self.assertIn(b"/media?url=", c.last_raw)
        self.assertNotIn(b"https://site.teste/seg1.ts", c.last_raw)
        self.assertTrue(any(k.lower() == "x-content-type-options" and v == "nosniff"
                            for k, v in c.last_headers))

    def test_media_aceita_token_cast_sem_sessao_mas_nao_abre_api(self):
        c = Client()
        token = auth.create_cast_token("leonardo")
        target = "https://site.teste/seg.ts"
        fake_ip = [ipaddress.ip_address("93.184.216.34")]
        url = ("/media?url=" + urllib.parse.quote(target, safe="")
               + "&host=site.teste&cast=" + urllib.parse.quote(token, safe=""))
        with patch.object(netguard, "_resolve", return_value=fake_ip), \
             patch.object(server, "_fetch_asset", return_value=(
                b"segmento", {"Content-Type": "video/mp2t"}, target)):
            status, _, _ = c.request("GET", url)
        self.assertEqual(status, 200)
        self.assertEqual(c.last_raw, b"segmento")
        self.assertTrue(any(k.lower() == "access-control-allow-origin" and v == "*"
                            for k, v in c.last_headers))
        # O mesmo token nao pode ser usado nas rotas privadas normais.
        self.assertEqual(c.request("GET", "/api/state?cast=" + token)[0], 401)
        self.assertEqual(c.request("GET", "/image?url=https%3A%2F%2Fsite.teste%2Fa.jpg&cast=" + token)[0], 401)
        # Token invalido tambem nao abre /media.
        bad = ("/media?url=" + urllib.parse.quote(target, safe="")
               + "&host=site.teste&cast=invalido")
        self.assertEqual(c.request("GET", bad)[0], 401)

    def test_media_responde_preflight_cors_do_chromecast(self):
        c = Client()
        status, headers, _ = c.request("OPTIONS", self._media_url("https://site.teste/lista.m3u8"))
        self.assertEqual(status, 204)
        got = {k.lower(): v for k, v in headers}
        self.assertEqual(got.get("access-control-allow-origin"), "*")
        self.assertIn("GET", got.get("access-control-allow-methods", ""))
        self.assertIn("Range", got.get("access-control-allow-headers", ""))
        self.assertEqual(c.request("OPTIONS", "/api/state")[0], 404)

    def test_media_hls_cast_propaga_token_atual_para_cada_requisicao(self):
        c = Client()
        target = "https://site.teste/lista.m3u8"
        playlist = (b"#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"https://site.teste/key.bin\"\n"
                    b"https://site.teste/seg1.ts\n")
        fake_ip = [ipaddress.ip_address("93.184.216.34")]
        first = auth.create_cast_token("leonardo")
        second = auth.create_cast_token("leonardo")
        with patch.object(netguard, "_resolve", return_value=fake_ip), \
             patch.object(server, "_fetch_asset", return_value=(
                playlist, {"Content-Type": "application/vnd.apple.mpegurl"}, target)):
            base = ("/media?url=" + urllib.parse.quote(target, safe="")
                    + "&host=site.teste&cast=")
            self.assertEqual(c.request("GET", base + first)[0], 200)
            first_body = c.last_raw
            self.assertEqual(c.request("GET", base + second)[0], 200)
            second_body = c.last_raw
        self.assertIn(("cast=" + first).encode(), first_body)
        self.assertIn(("cast=" + second).encode(), second_body)
        self.assertNotIn(("cast=" + first).encode(), second_body)
        self.assertIn(b"URI=\"/media?url=", first_body)

    def test_cast_prepare_exige_sessao(self):
        c = Client()
        status, _, _ = c.request("POST", "/api/cast/prepare", {
            "host": "site.teste", "param": "serie-1", "ep": 1})
        self.assertEqual(status, 401)

    def test_cast_prepare_devolve_url_assinada_do_episodio(self):
        c = self.admin()
        episode = {"sources": [
            {"url": "https://site.teste/lista.m3u8", "label": "720p", "rank": 0},
            {"url": "https://site.teste/lista-360.m3u8", "label": "360p", "rank": 2},
        ], "subtitles": []}
        with patch.object(server, "build_episode", return_value=episode), \
             patch.object(netguard, "_resolve", return_value=[
                 ipaddress.ip_address("93.184.216.34")]):
            status, _, data = c.request("POST", "/api/cast/prepare", {
                "host": "site.teste", "param": "serie-1", "ep": 2,
                "movie": False, "quality": "360p"})
        self.assertEqual(status, 200)
        self.assertTrue(data["url"].startswith("/media?"))
        self.assertEqual(data["contentType"], "application/x-mpegURL")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(data["url"]).query)
        self.assertIn("lista-360.m3u8", query["url"][0])
        self.assertTrue(auth.verify_cast_token(query["cast"][0]))

    def test_cast_token_expirado_e_usuario_desabilitado_sao_rejeitados(self):
        token = auth.create_cast_token("leonardo")
        future = int(time.time()) + auth.CAST_TOKEN_TTL + 10
        with patch.object(auth.time, "time", return_value=future):
            self.assertIsNone(auth.verify_cast_token(token))
        self.assertTrue(auth.verify_cast_token(token))
        try:
            auth.set_disabled("leonardo", True)
            self.assertIsNone(auth.verify_cast_token(token))
        finally:
            auth.set_disabled("leonardo", False)

    def test_update_state_concorrente_preserva_todos_os_aparelhos(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(
                lambda i: server.update_state(
                    {"progress": {"k%d" % i: {"updated": i, "time": i}}}, "leonardo"),
                range(12)))
        self.assertEqual(len(server.read_state("leonardo")["progress"]), 12)

    def test_csrf_no_corpo_e_aceito_no_beacon(self):
        c = self.admin()
        status, _, _ = c.request("POST", "/api/state", {
            "favorites": ["do-beacon"], "_csrf": c.csrf},
            extra_headers={"X-CSRF-Token": ""})
        self.assertEqual(status, 200)
        self.assertEqual(server.read_state("leonardo")["favorites"], ["do-beacon"])

    def test_me_devolve_csrf_da_sessao(self):
        c = self.admin()
        status, _, data = c.request("GET", "/api/auth/me")
        self.assertEqual(status, 200)
        self.assertEqual(data["csrf"], c.csrf)

    def test_xff_so_e_confiado_de_proxy_listado(self):
        with patch.dict(os.environ, {"LYPLAY_TRUSTED_PROXIES": "127.0.0.1"}):
            def shim(remote, xff):
                return wsgi.RequestShim({
                    "REQUEST_METHOD": "GET", "PATH_INFO": "/", "QUERY_STRING": "",
                    "REMOTE_ADDR": remote, "HTTP_X_FORWARDED_FOR": xff,
                    "wsgi.input": io.BytesIO(b""),
                }).client_ip
            self.assertEqual(shim("203.0.113.9", "198.51.100.7"), "203.0.113.9")
            self.assertEqual(shim("127.0.0.1", "198.51.100.7, 10.0.0.2"), "198.51.100.7")
            self.assertEqual(shim("127.0.0.1", "198.51.100.7"), "198.51.100.7")

    def test_x_forwarded_proto_do_cliente_e_ignorado(self):
        class Fake:
            headers = {"X-Forwarded-Proto": "https"}
            url_scheme = "http"

        with patch.object(auth, "_secure_override", "auto"):
            self.assertFalse(auth.request_is_secure(Fake()))
            Fake.url_scheme = "https"
            self.assertTrue(auth.request_is_secure(Fake()))

    # ---------------- Etapa 0: instrumentacao e contratos futuros ----------------
    #
    # Os testes abaixo verificam a instrumentacao somente-leitura e documentam
    # o comportamento que as proximas etapas devem implementar. Enquanto a
    # correcao nao existe, o teste futuro e marcado como skip (nunca falha).

    def test_snapshot_do_cache_registra_entradas_e_bytes_sem_conteudo(self):
        diagnostics.reset_metrics()
        server.cached("teste:diagnostico", 60, lambda: b"x" * 4096)
        snapshot = diagnostics.snapshot()
        stats = snapshot["caches"]["server._cache"]
        self.assertGreaterEqual(stats["entries"], 1)
        self.assertGreaterEqual(stats["estimated_bytes"], 4096)
        # O snapshot agrega apenas tamanhos: nunca repete chave/valor do cache.
        self.assertNotIn("teste:diagnostico", repr(snapshot))

    def test_cache_expira_apos_o_ttl_e_refaz_a_consulta(self):
        calls = []

        def load():
            calls.append(1)
            return b"valor-%d" % len(calls)

        key = "teste:ttl"
        self.assertEqual(server.cached(key, 60, load), b"valor-1")
        self.assertEqual(server.cached(key, 60, load), b"valor-1")
        # Substitui por uma entrada ja vencida para simular o TTL esgotado.
        self.assertTrue(server._cache.set(key, b"valor-1", ttl=0))
        self.assertEqual(server.cached(key, 60, load), b"valor-2")
        self.assertEqual(len(calls), 2)

    def test_snapshot_de_cache_cresce_com_os_bytes_armazenados(self):
        base = diagnostics.cache_stats(server._cache)["estimated_bytes"]
        server.cached("teste:pequeno", 60, lambda: b"a" * 1000)
        pequeno = diagnostics.cache_stats(server._cache)["estimated_bytes"]
        server.cached("teste:grande", 60, lambda: b"b" * 50000)
        grande = diagnostics.cache_stats(server._cache)["estimated_bytes"]
        self.assertGreaterEqual(pequeno - base, 1000)
        self.assertGreaterEqual(grande - pequeno, 40000)

    def test_cache_respeita_limite_de_bytes_quando_implementado(self):
        limite = getattr(server, "CACHE_MAX_BYTES", None)
        if limite is None:
            self.skipTest("orcamento de cache por bytes ainda nao existe (Etapa 2)")
        server.cached("teste:grande", 60, lambda: b"x" * (limite + 1))
        total = diagnostics.cache_stats(server._cache)["estimated_bytes"]
        self.assertLessEqual(total, limite)

    def test_caches_tem_orcamentos_separados_por_finalidade(self):
        for cache in (server._cache, server._media_cache,
                      server._rewritten, server._image_cache):
            self.assertIsInstance(cache, bytecache.ByteBudgetCache)
        self.assertEqual(server._cache.max_bytes, server.CACHE_META_MAX_BYTES)
        self.assertEqual(server._media_cache.max_bytes,
                         server.CACHE_MEDIA_MAX_BYTES)
        self.assertEqual(server._image_cache.max_bytes,
                         server.CACHE_IMAGE_MAX_BYTES)
        self.assertEqual(server._rewritten.max_bytes,
                         server.CACHE_PLAYLIST_MAX_BYTES)

    def test_cached_roteia_midia_para_o_cache_de_midia(self):
        server.cached("media:teste:rota", 60, lambda: b"m" * 2048)
        self.assertIsNone(server._cache.get("media:teste:rota"))
        self.assertEqual(server._media_cache.get("media:teste:rota"), b"m" * 2048)
        self.assertGreaterEqual(
            diagnostics.snapshot()["caches"]["server._media_cache"]["entries"], 1)

    def test_playlist_hdntl_mapeia_segmentos_e_nao_prende_token_antigo(self):
        c = self.admin()
        playlist_url = "https://site.teste/lista.m3u8"
        seg_url = "https://cdn.teste/seg1.ts?hdntl=token-antigo"
        playlist = ("#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n"
                    + seg_url + "\n").encode()
        fake_ip = [ipaddress.ip_address("93.184.216.34")]

        def fake_fetch(url, host, timeout=30):
            if url == playlist_url:
                return (playlist,
                        {"Content-Type": "application/vnd.apple.mpegurl"},
                        playlist_url)
            if url == seg_url:
                return b"segmento-novo", {"Content-Type": "video/mp2t"}, seg_url
            raise AssertionError("URL inesperada: " + url)

        with patch.object(netguard, "_resolve", return_value=fake_ip), \
             patch.object(server, "_fetch_asset", side_effect=fake_fetch):
            status, _, _ = c.request(
                "GET", "/media?url=" + urllib.parse.quote(playlist_url, safe="")
                + "&host=site.teste")
            self.assertEqual(status, 200)
            self.assertEqual(server._rewritten.get(seg_url), playlist_url)
            self.assertGreaterEqual(server._rewritten.stats()["entries"], 1)

            # Mesmo apos a eviccao/limpeza do mapa, o segmento e buscado de novo
            # em vez de reutilizar um token antigo preso na memoria.
            server._rewritten.clear()
            status, _, _ = c.request(
                "GET", "/media?url=" + urllib.parse.quote(seg_url, safe="")
                + "&host=site.teste")
        self.assertEqual(status, 200)
        self.assertEqual(c.last_raw, b"segmento-novo")

    def test_gauge_de_rate_hits_conta_apenas_chaves(self):
        auth._rate_hits.clear()
        self.assertTrue(auth.rate_limit("teste:gauge:1", 5, 60))
        self.assertTrue(auth.rate_limit("teste:gauge:2", 5, 60))
        snapshot = diagnostics.snapshot()
        self.assertEqual(snapshot["gauges"]["auth.rate_hits_keys"], 2)
        self.assertNotIn("teste:gauge:1", repr(snapshot))

    def test_persistencia_registra_metricas_de_lock(self):
        diagnostics.reset_metrics()
        for i in range(3):
            server.update_state(
                {"progress": {"lock%d" % i: {"updated": i, "time": i}}}, "leonardo")
        locks = diagnostics.snapshot()["locks"]
        self.assertGreaterEqual(locks["count"], 3)
        self.assertGreaterEqual(locks["wait_total_s"], 0.0)
        self.assertGreater(locks["hold_total_s"], 0.0)
        self.assertGreaterEqual(locks["hold_max_s"], locks["hold_total_s"] / locks["count"])

    def test_autenticacao_registra_metricas_de_scrypt(self):
        diagnostics.reset_metrics()
        stored = auth.hash_password("senha-de-diagnostico-longa")
        self.assertTrue(stored.startswith("scrypt$"))
        self.assertTrue(auth.verify_password(stored, "senha-de-diagnostico-longa"))
        self.assertFalse(auth.verify_password(stored, "senha-errada-longa"))
        scrypt = diagnostics.snapshot()["scrypt"]
        self.assertEqual(scrypt["count"], 3)  # 1 hash + 2 verificacoes
        self.assertEqual(scrypt["active"], 0)
        self.assertGreaterEqual(scrypt["max_active"], 1)
        self.assertGreater(scrypt["total_s"], 0)
        self.assertNotIn("senha-de-diagnostico-longa", repr(scrypt))

    def test_scrypt_concorrente_registra_pico_sem_travar(self):
        from concurrent.futures import ThreadPoolExecutor

        diagnostics.reset_metrics()
        senhas = ["senha-concorrente-%d" % i for i in range(4)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(auth.hash_password, senhas))
        self.assertTrue(all(item.startswith("scrypt$") for item in results))
        scrypt = diagnostics.snapshot()["scrypt"]
        self.assertEqual(scrypt["count"], 4)
        self.assertEqual(scrypt["active"], 0)
        self.assertGreaterEqual(scrypt["max_active"], 1)

    def test_scrypt_respeita_limite_de_concorrencia_quando_implementado(self):
        limite = getattr(auth, "SCRYPT_MAX_CONCURRENT", None)
        if limite is None:
            self.skipTest("limite de concorrencia scrypt ainda nao existe (Etapa 3)")
        from concurrent.futures import ThreadPoolExecutor

        diagnostics.reset_metrics()
        with ThreadPoolExecutor(max_workers=max(4, limite + 2)) as pool:
            list(pool.map(auth.hash_password,
                          ["senha-limite-%d" % i for i in range(limite + 2)]))
        self.assertLessEqual(diagnostics.snapshot()["scrypt"]["max_active"], limite)

    def _media_url(self, target):
        return ("/media?url=" + urllib.parse.quote(target, safe="")
                + "&host=" + urllib.parse.quote("site.teste", safe=""))

    def _patched_media(self, target, payload, ctype="video/mp2t"):
        fake_ip = [ipaddress.ip_address("93.184.216.34")]
        return (
            patch.object(netguard, "_resolve", return_value=fake_ip),
            patch.object(server, "_fetch_asset", return_value=(
                payload, {"Content-Type": ctype}, target)),
        )

    def test_media_sem_range_responde_200_com_corpo_completo(self):
        c = self.admin()
        target = "https://site.teste/seg.ts"
        payload = b"segmento-de-teste" * 10
        resolve, fetch = self._patched_media(target, payload)
        with resolve, fetch:
            status, headers, _ = c.request("GET", self._media_url(target))
        self.assertEqual(status, 200)
        self.assertEqual(c.last_raw, payload)
        header_map = {k.lower(): v for k, v in headers}
        self.assertEqual(header_map["content-length"], str(len(payload)))

    def test_media_head_devolve_cabecalhos_sem_corpo(self):
        c = self.admin()
        target = "https://site.teste/seg.ts"
        payload = b"segmento-head" * 4
        resolve, fetch = self._patched_media(target, payload)
        with resolve, fetch:
            status, headers, _ = c.request("HEAD", self._media_url(target))
        self.assertEqual(status, 200)
        self.assertEqual(c.last_raw, b"")
        header_map = {k.lower(): v for k, v in headers}
        self.assertEqual(header_map["content-length"], str(len(payload)))

    def test_media_range_206_quando_implementado(self):
        c = self.admin()
        target = "https://site.teste/seg.ts"
        payload = b"0123456789"
        resolve, fetch = self._patched_media(target, payload)
        with resolve, fetch:
            status, headers, _ = c.request(
                "GET", self._media_url(target),
                extra_headers={"Range": "bytes=2-5"})
        if status == 200:
            self.skipTest("Range HTTP ainda nao implementado (Etapa 5)")
        self.assertEqual(status, 206)
        self.assertEqual(c.last_raw, payload[2:6])
        header_map = {k.lower(): v for k, v in headers}
        self.assertIn("bytes 2-5/", header_map["content-range"])

    def test_media_range_invalido_416_quando_implementado(self):
        c = self.admin()
        target = "https://site.teste/seg.ts"
        resolve, fetch = self._patched_media(target, b"0123456789")
        with resolve, fetch:
            status, _, _ = c.request(
                "GET", self._media_url(target),
                extra_headers={"Range": "bytes=9999-"})
        if status == 200:
            self.skipTest("Range HTTP ainda nao implementado (Etapa 5)")
        self.assertEqual(status, 416)

    def _start_local_server(self, handler_class=None):
        """Sobe um servidor real apenas em 127.0.0.1, em porta efemera."""
        srv = server.LyPlayHTTPServer(
            ("127.0.0.1", 0), handler_class or _QuietHandler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        # addCleanup e LIFO: shutdown, server_close e join da thread.
        self.addCleanup(thread.join, 2)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, thread

    def test_servidor_define_timeout_de_conexao_ociosa(self):
        self.assertEqual(server.IDLE_TIMEOUT, 60)
        self.assertEqual(server.Handler.timeout, 60)

    def test_servidor_configura_backlog_e_threads_daemon(self):
        self.assertEqual(server.REQUEST_QUEUE_SIZE, 128)
        self.assertEqual(server.LyPlayHTTPServer.request_queue_size, 128)
        self.assertTrue(server.LyPlayHTTPServer.daemon_threads)

    def test_bind_padrao_e_loopback(self):
        self.assertEqual(server.DEFAULT_BIND, "127.0.0.1")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LYPLAY_BIND", None)
            self.assertEqual(server.resolve_bind(), "127.0.0.1")
        self.assertTrue(server.bind_is_loopback("127.0.0.1"))
        self.assertTrue(server.bind_is_loopback("localhost"))
        self.assertTrue(server.bind_is_loopback("::1"))

    def test_bind_explicito_0_0_0_0_e_respeitado(self):
        with patch.dict(os.environ, {"LYPLAY_BIND": "0.0.0.0"}):
            self.assertEqual(server.resolve_bind(), "0.0.0.0")
        self.assertEqual(server.resolve_bind("0.0.0.0"), "0.0.0.0")
        self.assertFalse(server.bind_is_loopback("0.0.0.0"))
        self.assertFalse(server.bind_is_loopback("::"))

    def test_aviso_de_bind_publico(self):
        aviso = server.bind_warning("0.0.0.0")
        self.assertIsNotNone(aviso)
        self.assertIn("AVISO", aviso)
        self.assertIn("0.0.0.0", aviso)
        self.assertIsNone(server.bind_warning("127.0.0.1"))
        self.assertIsNone(server.bind_warning("::1"))

    def test_servidor_local_atende_requisicao_http(self):
        srv, _ = self._start_local_server()
        self.assertEqual(srv.request_queue_size, 128)
        conn = http.client.HTTPConnection(
            "127.0.0.1", srv.server_address[1], timeout=3)
        try:
            conn.request("GET", "/")
            response = conn.getresponse()
            body = response.read()
            status = response.status
            ctype = response.getheader("Content-Type", "")
        finally:
            conn.close()
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertTrue(body)

    def test_conexao_ociosa_e_encerrada_pelo_timeout(self):
        class FastHandler(_QuietHandler):
            timeout = 0.2

        srv, serve_thread = self._start_local_server(FastHandler)
        sock = socket.create_connection(
            ("127.0.0.1", srv.server_address[1]), timeout=2)
        try:
            sock.settimeout(2)
            started = time.monotonic()
            self.assertEqual(sock.recv(1), b"")
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2)
        finally:
            sock.close()
        srv.shutdown()
        srv.server_close()
        serve_thread.join(2)
        self.assertFalse(serve_thread.is_alive())


class MigrationTests(unittest.TestCase):
    """Migracao do catalogo: integral, com backup e sem sobrescrever nada."""

    SAMPLE = (b"# catalogo de teste\r\n"
              b"https://site.teste/pt/detail/a/1\r\n"
              b"\r\n"
              b"https://site.teste/pt/detail/b/1\r\n")

    def setUp(self):
        # A classe de testes anterior remove TMP ao finalizar; recriamos o
        # diretorio para que storage.file_lock() tenha onde gravar o lock.
        DATA.mkdir(parents=True, exist_ok=True)

    def _prepare(self, source_bytes, existing_dest=None):
        tmp = Path(tempfile.mkdtemp(prefix="lyplay-migrate-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        src = tmp / "origem-links.txt"
        src.write_bytes(source_bytes)
        dst = tmp / "destino" / "links.txt"
        dst.parent.mkdir()
        if existing_dest is not None:
            dst.write_bytes(existing_dest)
        backups = tmp / "backups"
        env = patch.dict(os.environ, {"LYPLAY_BACKUP_DIR": str(backups)})
        env.start()
        self.addCleanup(env.stop)
        patched = patch.object(server, "LINKS_FILE", dst)
        patched.start()
        self.addCleanup(patched.stop)
        return src, dst, backups

    def test_migra_byte_a_byte_com_backup(self):
        src, dst, backups = self._prepare(self.SAMPLE)
        result = server.migrate_links(str(src))
        self.assertEqual(result["status"], "migrated")
        self.assertEqual(result["entries"], 2)  # comentario e linha vazia nao contam
        self.assertEqual(dst.read_bytes(), self.SAMPLE)  # CRLF preservado
        self.assertEqual(src.read_bytes(), self.SAMPLE)  # origem intacta
        saved = list(backups.glob("*.bak"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), self.SAMPLE)

    def test_destino_existente_nunca_e_sobrescrito(self):
        atual = b"https://site.teste/pt/detail/ja-existe/1\n"
        src, dst, backups = self._prepare(self.SAMPLE, existing_dest=atual)
        result = server.migrate_links(str(src))
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "destino-existente")
        self.assertEqual(dst.read_bytes(), atual)
        self.assertEqual(src.read_bytes(), self.SAMPLE)
        self.assertFalse(backups.exists())  # nao houve migracao: sem backup

    def test_origem_ausente_nao_cria_destino(self):
        src, dst, backups = self._prepare(self.SAMPLE)
        src.unlink()
        with self.assertRaises(FileNotFoundError):
            server.migrate_links(str(src))
        self.assertFalse(dst.exists())
        self.assertFalse(backups.exists())

    def test_cli_nao_imprime_conteudo_dos_links(self):
        src, dst, _ = self._prepare(self.SAMPLE)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = server.migrate_cli(["--from", str(src)])
        self.assertEqual(code, 0)
        self.assertEqual(dst.read_bytes(), self.SAMPLE)
        self.assertNotIn("site.teste", out.getvalue() + err.getvalue())
        self.assertIn("2 links", out.getvalue())

    def test_redact_mascara_urls_soltas_nos_logs(self):
        masked = server.redact("erro https://site.teste/pt/detail/x/1?token=abc")
        self.assertNotIn("site.teste", masked)
        self.assertIn("[link-redacted]", masked)
        cast_masked = server.redact("/media?url=x&cast=segredo-do-chromecast")
        self.assertNotIn("segredo-do-chromecast", cast_masked)
        self.assertIn("cast=[redacted]", cast_masked)


if __name__ == "__main__":
    unittest.main()
