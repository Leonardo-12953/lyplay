"""Invariantes de responsividade do LYPlay (sem navegador e sem dependencias).

O comportamento visual completo e validado manualmente; aqui garantimos que o
contrato entre index.html, app.js e style.css nao regrediu.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
CSS = (ROOT / "static" / "style.css").read_text(encoding="utf-8")


class ResponsividadeTests(unittest.TestCase):
    def test_viewport_mobile_corretto(self):
        self.assertIn('name="viewport"', HTML)
        self.assertIn("width=device-width", HTML)
        self.assertIn("initial-scale=1.0", HTML)

    def test_script_de_layout_vem_antes_do_css(self):
        self.assertLess(HTML.index("LYPlayLayout"), HTML.index('rel="stylesheet"'))

    def test_chave_de_preferencia_e_local_e_nao_da_conta(self):
        self.assertIn("'lyplay:layout'", HTML)
        self.assertIn("localStorage.getItem(KEY)", HTML)
        self.assertIn("localStorage.setItem(KEY", HTML)
        # app.js nao escreve a chave diretamente: usa o helper do <head>.
        self.assertNotIn("localStorage.setItem('lyplay:layout'", JS)
        self.assertNotIn("store.set('layout'", JS)

    def test_deteccao_usa_largura_e_nao_user_agent(self):
        self.assertIn("window.innerWidth", HTML)
        self.assertIn("document.documentElement.clientWidth", HTML)
        self.assertIn("w < 720", HTML)
        self.assertIn("w < 1024", HTML)
        self.assertNotIn("userAgent", HTML)
        self.assertNotIn("userAgent", JS)

    def test_preferencia_manual_vence_deteccao(self):
        self.assertIn("var mode = manual || detected;", HTML)
        self.assertIn("window.LYPlayLayout.write(proximo)", JS)
        self.assertIn("aria-pressed", JS)
        self.assertIn("b.textContent", JS)

    def test_resize_e_orientacao_nao_apagam_escolha_manual(self):
        self.assertIn("window.addEventListener('resize'", JS)
        self.assertIn("window.addEventListener('orientationchange'", JS)
        self.assertIn("if (window.LYPlayLayout && window.LYPlayLayout.read()) return;", JS)

    def test_layout_e_aplicado_antes_do_bootstrap_de_autenticacao(self):
        self.assertLess(JS.rindex("  applyLayout();"), JS.index("bootstrap();"))

    def test_css_tem_tres_modos_e_sem_conflito_de_media_query(self):
        for mode in ("mobile", "tablet", "desktop"):
            self.assertIn(f'html[data-layout="{mode}"]', CSS)
        self.assertNotIn("body.mobile-mode", CSS)
        # Comentarios podem citar @media; o que nao pode existir e regra ativa.
        self.assertIsNone(re.search(r"@media\s*\(", CSS))

    def test_mobile_cobre_player_modais_e_transbordo(self):
        for trecho in (
            'html[data-layout="mobile"] header',
            'html[data-layout="mobile"] #grid',
            'html[data-layout="mobile"] .player-body',
            'html[data-layout="mobile"] #video',
            'html[data-layout="mobile"] .links-panel',
            'html[data-layout="mobile"] .episodes',
            "overflow-x: hidden",
            "100dvh",
        ):
            self.assertIn(trecho, CSS)

    def test_limiares_de_deteccao(self):
        limites = [int(n) for n in re.findall(r"w < (\d+)", HTML)]
        self.assertEqual(limites, [720, 1024])

    def test_js_nao_usa_sintaxe_que_quebra_navegador_de_tv(self):
        # Tizen 2019 (M63) e webOS 2020 (M68) nao entendem optional chaining,
        # nullish coalescing nem catch sem binding: o script inteiro morre e o
        # player nunca abre. `padStart`/`Object.entries` tambem faltam em TVs 2018.
        for proibido in ("?.", "??", "catch {", "padStart",
                         "Object.entries(", "Object.values("):
            self.assertNotIn(proibido, JS)

    def test_hlsjs_e_carregado_antes_do_app(self):
        self.assertTrue((ROOT / "static" / "hls.min.js").is_file())
        self.assertIn('src="/hls.min.js"', HTML)
        self.assertIn("'/app.js?v=20261230-capas-hover'", HTML)
        self.assertIn("'/app.compat.js?v=20261230-capas-hover'", HTML)
        self.assertLess(HTML.index('src="/hls.min.js"'), HTML.index("'/app.js?v=20261230-capas-hover'"))

    def test_busca_por_temporada_e_plural_nos_dois_fronts(self):
        compat = (ROOT / "static" / "app.compat.js").read_text(encoding="utf-8")
        for src in (JS, compat):
            self.assertIn("normalizeSearchText", src)
            self.assertIn("searchSeasonQuery", src)
            self.assertIn("seasonByNumber", src)
            self.assertIn("preferredParam", src)
            self.assertIn("seasonCountText", src)
            self.assertNotIn("temporada(s)", src)

    def test_ux_admin_busca_e_player_nos_dois_fronts(self):
        compat = (ROOT / "static" / "app.compat.js").read_text(encoding="utf-8")
        for src in (JS, compat):
            self.assertIn("applyAdminVisibility", src)
            self.assertIn("clearSearch", src)
            self.assertIn("sortLibraryItems", src)
            self.assertIn("updatePtButton", src)
            self.assertIn("togglePass", src)
            self.assertIn("Não consegui carregar. Tente de novo.", src)
            self.assertIn("Próximo episódio automático", src)
            self.assertNotIn("split('.')[1]", src)
            self.assertNotIn('split(".")[1]', src)
        self.assertNotIn("store.get('quality', '720p')", JS)
        self.assertNotIn('store.get("quality", "720p")', compat)
        for trecho in ('id="searchClear"', 'id="sortSel"', 'id="backTop"',
                       'id="togglePass"', 'novalidate', 'Transmitir pra TV',
                       'Qualidade', 'Legenda', 'id="backPlayerBtn"',
                       'id="retryLoadBtn"'):
            self.assertIn(trecho, HTML)

    def test_capas_priorizadas_e_continuar_so_na_inicio_nos_dois_fronts(self):
        compat = (ROOT / "static" / "app.compat.js").read_text(encoding="utf-8")
        for src in (JS, compat):
            self.assertIn("/covers/", src)
            self.assertIn("coverError", src)
            self.assertIn('loading="${loading}"', src)
            self.assertIn("idx < 12", src)
            self.assertIn("renderContinue();", src)
        self.assertIn("posterHtml(item, false, true)", JS)
        self.assertIn("posterHtml(item, true)", JS)

    def test_capa_visivel_sem_hover_nos_dois_fronts(self):
        css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r":hover[^{}]*img[^{}]*\{[^}]*opacity", css))
        self.assertIn("position: relative; z-index: 1; opacity: 0", css)
        self.assertIn("z-index: 0", css)
        compat = (ROOT / "static" / "app.compat.js").read_text(encoding="utf-8")
        for src in (JS, compat):
            self.assertIn("fixCachedCovers", src)
            self.assertIn("naturalWidth", src)
            self.assertIn("img.complete", src)
            self.assertIn('data-cover="1"', src)
        self.assertIn("/style.css?v=20261230-capas-hover", HTML)

    def test_build_compat_para_tv_antiga_esta_presente(self):
        compat = (ROOT / "static" / "app.compat.js").read_text(encoding="utf-8")
        # async/await e a unica sintaxe que ainda quebraria Chromium 53.
        self.assertNotRegex(compat, r"\basync function\b")
        self.assertNotRegex(compat, r"\bawait\b")
        self.assertIn("__async", compat)

    def test_google_cast_oficial_esta_integrado_ao_player(self):
        # SDK oficial do Google Cast, carregado sem bloquear o player.
        self.assertIn("cast_sender.js?loadCastFramework=1", HTML)
        self.assertIn("__onGCastApiAvailable", HTML)
        self.assertIn('id="castBtn"', HTML)
        self.assertIn('id="castModal"', HTML)
        self.assertIn('id="castBtn" title="Transmitir pra TV" hidden', HTML)
        for trecho in (
            "window.chrome.cast.initialize",
            "window.chrome.cast.requestSession",
            "chrome.cast.media.LoadRequest",
            "CC1AD845",
            "/api/cast/prepare",
            "castSeekBy",
            "castToggle",
        ):
            self.assertIn(trecho, JS)
        self.assertIn("html[data-layout=\"mobile\"] .cast-controls .btn", CSS)

    def test_mobile_profile_menu_ancorado_a_direita(self):
        self.assertIn(
            'html[data-layout="mobile"] .profile-wrap { margin-left: auto; }', CSS)
        self.assertNotIn(
            'html[data-layout="mobile"] .profile { margin-left: auto; }', CSS)
        self.assertIn('html[data-layout="mobile"] .profile-menu', CSS)
        self.assertIn('max-width: calc(100vw - 8vw)', CSS)


if __name__ == "__main__":
    unittest.main()
