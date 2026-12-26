"""
Pruebas de la eleccion de la sesion de YouTube.

Ninguna lee cookies reales: solo se comprueba que opciones recibe yt-dlp.
"""

from __future__ import annotations

import pytest

import cli
from nucleo import config, descarga, flujo, yt_cookies
from nucleo.config import Ajustes
from nucleo.modelos import MetadatosVideo


@pytest.fixture(autouse=True)
def equipo_limpio(monkeypatch, tmp_path):
    monkeypatch.setattr(yt_cookies, "ARCHIVO_COOKIES", tmp_path / "cookies.txt")
    monkeypatch.delenv("YTDLP_SIN_COOKIES", raising=False)


def test_por_defecto_usa_brave():
    assert descarga._opciones()["cookiesfrombrowser"] == ("brave",)


def test_usa_el_navegador_elegido():
    assert descarga._opciones(None, "firefox")["cookiesfrombrowser"] == ("firefox",)


def test_el_archivo_exportado_tiene_prioridad():
    yt_cookies.ARCHIVO_COOKIES.touch()

    opciones = descarga._opciones(None, "firefox")

    assert opciones["cookiefile"] == str(yt_cookies.ARCHIVO_COOKIES)
    assert "cookiesfrombrowser" not in opciones


def test_se_pueden_desactivar(monkeypatch):
    monkeypatch.setenv("YTDLP_SIN_COOKIES", "1")

    opciones = descarga._opciones()

    assert "cookiesfrombrowser" not in opciones
    assert "cookiefile" not in opciones


def test_navegador_desconocido_recae_en_el_predeterminado():
    assert Ajustes(navegador_cookies="netscape").validar().navegador_cookies == "brave"


def test_el_navegador_se_guarda_en_la_configuracion(tmp_path):
    ruta = config.guardar_ajustes(
        Ajustes(navegador_cookies="vivaldi"), tmp_path / "config.toml"
    )

    assert config.cargar_ajustes(ruta).navegador_cookies == "vivaldi"


def test_la_consola_respeta_la_configuracion_y_el_argumento():
    base = Ajustes(navegador_cookies="firefox")
    parser = cli.construir_parser(base)

    def elegido(*argumentos: str) -> str:
        args = parser.parse_args(list(argumentos))
        return cli.ajustes_desde_argumentos(args, base).navegador_cookies

    assert elegido("url") == "firefox"
    assert elegido("url", "--navegador", "opera") == "opera"


def test_el_navegador_llega_a_las_dos_consultas(monkeypatch):
    recibidos: list[str] = []

    class Alto(Exception):
        pass

    def metadatos(url, progreso, navegador):
        recibidos.append(navegador)
        return MetadatosVideo(id="x", url=url)

    def audio(*argumentos):
        recibidos.append(argumentos[-1])
        raise Alto

    monkeypatch.setattr(descarga, "obtener_metadatos", metadatos)
    monkeypatch.setattr(descarga, "descargar_audio", audio)

    with pytest.raises(Alto):
        flujo.ejecutar(
            flujo.Peticion("https://youtu.be/x", Ajustes(navegador_cookies="edge"))
        )

    assert recibidos == ["edge", "edge"]


def test_deno_esta_disponible():
    """Sin el, YouTube puede no ofrecer ninguna pista de audio."""
    assert config.asegurar_path_binarios()
