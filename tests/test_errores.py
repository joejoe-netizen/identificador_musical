"""
Pruebas de la traduccion de fallos a mensajes accionables.

La diferencia entre un programa usable y uno que no lo es suele estar
aqui: que el usuario lea "inicie sesion con Brave" en vez de una traza de yt-dlp.
"""

from __future__ import annotations

import pytest

from nucleo import descarga
from nucleo.config import Ajustes
from nucleo.modelos import ErrorCookies, ErrorDependencia, ErrorEsperado, ErrorVideo


class FalloFalso(Exception):
    """Sustituto de yt_dlp.utils.DownloadError para las pruebas."""


@pytest.fixture(autouse=True)
def sin_archivo_de_cookies(monkeypatch, tmp_path):
    """Los mensajes dependen de que exista cookies.txt en el equipo."""
    monkeypatch.setattr(descarga, "ARCHIVO_COOKIES", tmp_path / "cookies.txt")


@pytest.mark.parametrize(
    "texto",
    [
        "ERROR: Could not copy Firefox cookie database: database is locked",
        'could not find firefox cookies database in "/home/x"',
    ],
)
def test_cookies_del_navegador_ilegibles(texto):
    error = descarga._traducir_error(FalloFalso(texto), "firefox")

    assert isinstance(error, ErrorCookies)
    assert "Firefox" in str(error)
    assert "cookies.txt" in str(error)


def test_sin_sesion_nombra_el_navegador_elegido():
    error = descarga._traducir_error(
        FalloFalso("ERROR: Sign in to confirm you're not a bot"), "vivaldi"
    )

    assert isinstance(error, ErrorCookies)
    assert "Vivaldi" in str(error)
    assert "--navegador" in str(error)


def test_cookies_vencidas():
    descarga.ARCHIVO_COOKIES.touch()
    error = descarga._traducir_error(
        FalloFalso("ERROR: Sign in to confirm you're not a bot")
    )

    assert isinstance(error, ErrorCookies)
    assert "caducado" in str(error)


def test_error_403_es_de_sesion():
    error = descarga._traducir_error(FalloFalso("unable to download: HTTP Error 403"))

    assert isinstance(error, ErrorCookies)


def test_video_no_disponible():
    error = descarga._traducir_error(FalloFalso("ERROR: Video unavailable"))

    assert isinstance(error, ErrorVideo)
    assert not isinstance(error, ErrorCookies)


def test_fallo_desconocido_queda_como_error_de_video():
    error = descarga._traducir_error(FalloFalso("algo raro paso"))

    assert isinstance(error, ErrorVideo)
    assert "algo raro paso" in str(error)


def test_todos_los_errores_previstos_comparten_raiz():
    """Las interfaces distinguen lo previsto por el tipo base, no por texto."""
    assert issubclass(ErrorCookies, ErrorEsperado)
    assert issubclass(ErrorVideo, ErrorEsperado)
    assert issubclass(ErrorDependencia, ErrorEsperado)


def test_identificadores_de_youtube():
    assert descarga.extraer_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert descarga.extraer_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert descarga.extraer_id("https://www.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert descarga.extraer_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ"


def test_direccion_sin_identificador():
    with pytest.raises(ErrorVideo):
        descarga.extraer_id("https://example.com/una-pagina")


def test_distingue_direccion_de_ruta_local():
    assert descarga.es_url("https://www.youtube.com/shorts/abc")
    assert descarga.es_url("youtu.be/dQw4w9WgXcQ")
    assert not descarga.es_url("/home/usuario/video.mp4")
    assert not descarga.es_url("video.mp4")
    assert not descarga.es_url("")


def test_el_paso_nunca_supera_la_ventana():
    """Un paso mayor dejaria tramos del audio sin analizar."""
    ajustes = Ajustes(ventana_s=10.0, paso_s=30.0).validar()

    assert ajustes.paso_s == 10.0


def test_ventana_demasiado_corta_se_eleva():
    """Shazam necesita unos segundos de audio para generar la huella."""
    assert Ajustes(ventana_s=1.0).validar().ventana_s == 3.0


def test_rango_invertido_no_se_acepta():
    with pytest.raises(ErrorEsperado):
        Ajustes(desde_s=60.0, hasta_s=30.0).validar()


def test_modelo_desconocido_recae_en_htdemucs():
    assert Ajustes(modelo_demucs="inventado").validar().modelo_demucs == "htdemucs"


def test_validar_no_modifica_el_original():
    ajustes = Ajustes(ventana_s=1.0)
    ajustes.validar()

    assert ajustes.ventana_s == 1.0


def test_cookie_load_error_se_traduce_aunque_el_texto_no_diga_nada():
    """
    Regresion: CookieLoadError no desciende de DownloadError, asi que
    escapaba sin traducir, y su mensaje ('failed to load cookies') no
    explica que el problema esta en el navegador elegido.
    """
    from yt_dlp.cookies import CookieLoadError

    error = descarga._traducir_error(
        CookieLoadError("failed to load cookies"), "firefox"
    )

    assert isinstance(error, ErrorCookies)
    assert "Firefox" in str(error)


def test_cookie_load_error_desciende_de_youtubedlerror():
    """La captura del modulo debe cubrirlo. Si yt-dlp cambia esto, falla."""
    import yt_dlp.utils
    from yt_dlp.cookies import CookieLoadError

    assert issubclass(CookieLoadError, yt_dlp.utils.YoutubeDLError)
    assert not issubclass(CookieLoadError, yt_dlp.utils.DownloadError)
