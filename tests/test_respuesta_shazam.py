"""
Pruebas del parseo de la respuesta de Shazam.

Se trabaja sobre un JSON de ejemplo guardado en tests/datos/, con la forma
real que devuelve la API. Ninguna prueba toca la red.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nucleo.reconocimiento import pista_desde_respuesta

DATOS = Path(__file__).parent / "datos"


@pytest.fixture
def respuesta() -> dict:
    return json.loads((DATOS / "shazam_ejemplo.json").read_text(encoding="utf-8"))


@pytest.fixture
def sin_coincidencia() -> dict:
    return json.loads(
        (DATOS / "shazam_sin_coincidencia.json").read_text(encoding="utf-8")
    )


def test_campos_principales(respuesta):
    pista = pista_desde_respuesta(respuesta)

    assert pista is not None
    assert pista.titulo == "Bohemian Rhapsody"
    assert pista.artista == "Queen"
    assert pista.id_shazam == "40333609"
    assert pista.isrc == "GBUM71029604"
    assert pista.genero == "Rock"


def test_metadatos_de_la_seccion_song(respuesta):
    """Album, sello y anio viven dentro de sections, no en la raiz."""
    pista = pista_desde_respuesta(respuesta)

    assert pista.album == "A Night at the Opera"
    assert pista.sello == "Hollywood Records"
    assert pista.anio == "1975"


def test_prefiere_la_caratula_de_mayor_resolucion(respuesta):
    pista = pista_desde_respuesta(respuesta)

    assert pista.portada_url.endswith("800x800.jpg")


def test_enlace_a_shazam(respuesta):
    pista = pista_desde_respuesta(respuesta)

    assert pista.url_shazam == (
        "https://www.shazam.com/track/40333609/bohemian-rhapsody"
    )


def test_enlaces_externos(respuesta):
    pista = pista_desde_respuesta(respuesta)

    valores = list(pista.enlaces.values())
    assert any("music.apple.com" in v for v in valores)
    assert any("open.spotify.com" in v for v in valores)
    assert any("deezer.com" in v for v in valores)


def test_descarta_los_esquemas_propios_de_aplicacion(respuesta):
    """spotify: no se puede abrir en un navegador, y no debe ofrecerse."""
    pista = pista_desde_respuesta(respuesta)

    assert all(v.startswith("http") for v in pista.enlaces.values())


def test_sin_coincidencia_devuelve_none(sin_coincidencia):
    assert pista_desde_respuesta(sin_coincidencia) is None


def test_respuesta_vacia_devuelve_none():
    assert pista_desde_respuesta({}) is None


def test_entrada_que_no_es_diccionario_devuelve_none():
    assert pista_desde_respuesta([]) is None
    assert pista_desde_respuesta(None) is None


def test_acepta_el_subdiccionario_track(respuesta):
    """Tambien sirve si se le pasa solo la parte 'track'."""
    pista = pista_desde_respuesta(respuesta["track"])

    assert pista is not None
    assert pista.titulo == "Bohemian Rhapsody"


def test_respuesta_minima():
    """Una pista sin secciones ni hub no debe romper el parseo."""
    pista = pista_desde_respuesta(
        {"matches": [{"id": "1"}], "track": {"key": "1", "title": "Tema", "subtitle": "Artista"}}
    )

    assert pista is not None
    assert pista.album == ""
    assert pista.enlaces == {}
    assert pista.portada_url == ""


def test_recae_en_share_si_falta_url():
    datos = {
        "matches": [{"id": "1"}],
        "track": {
            "key": "1",
            "title": "Tema",
            "subtitle": "Artista",
            "share": {"href": "https://www.shazam.com/track/1/tema"},
        },
    }

    pista = pista_desde_respuesta(datos)

    assert pista.url_shazam == "https://www.shazam.com/track/1/tema"


def test_clave_de_deduplicacion(respuesta):
    pista = pista_desde_respuesta(respuesta)

    assert pista.clave == "shazam:40333609"


def test_serializacion_a_diccionario(respuesta):
    """La salida JSON del programa se construye desde aqui."""
    datos = pista_desde_respuesta(respuesta).a_dict()

    assert datos["titulo"] == "Bohemian Rhapsody"
    assert datos["artista"] == "Queen"
    assert datos["album"] == "A Night at the Opera"
    assert datos["origen"] == "shazam"
    assert isinstance(datos["enlaces"], dict)
