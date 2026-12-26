"""
Pruebas de las decisiones del flujo: cuando parar y que dar por bueno.

La red, la descarga y Demucs se sustituyen por dobles. El audio es un WAV
de silencio generado al vuelo, que solo sirve para que ffmpeg lo corte.
"""

from __future__ import annotations

import wave

import pytest

import cli
from nucleo import config, descarga, flujo
from nucleo.config import VENTANA_MAXIMA_S, Ajustes
from nucleo.modelos import (
    Coincidencia,
    MetadatosVideo,
    Pista,
    PistaAgregada,
    Resultado,
    Ventana,
)
from nucleo.reconocimiento import (
    incorporar_candidatas,
    segundos_de_huella,
    umbral_corte,
)

REAL = Pista(titulo="Bohemian Rhapsody (Remastered 2011)", artista="Queen", id_shazam="1")


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    """Prepara un video falso y anota que etapas llegan a ejecutarse."""
    llamadas: list[str] = []

    def preparar(info: dict, duracion_s: int, aciertos: dict[str, int]):
        ruta = tmp_path / "audio.wav"
        with wave.open(str(ruta), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\0\0" * 8000 * duracion_s)

        class YDL:
            def __init__(self, _):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def extract_info(self, url, download):
                return {"id": "x" * 11, "title": "Video", **info}

        def reconocer(pares, fuente, *_):
            llamadas.append(fuente)
            return [
                Coincidencia(REAL, ventana, fuente)
                for ventana, _ in pares[: aciertos.get(fuente, 0)]
            ]

        def separar(*_, **__):
            llamadas.append("demucs")
            return {"no_vocals": ruta, "vocals": ruta}

        monkeypatch.setattr(descarga, "_opciones", lambda extra=None: {})
        monkeypatch.setattr(descarga.yt_dlp, "YoutubeDL", YDL)
        monkeypatch.setattr(descarga, "descargar_audio", lambda *_: ruta)
        monkeypatch.setattr(flujo, "reconocer_ventanas", reconocer)
        monkeypatch.setattr(flujo.separacion, "separar", separar)
        resultado = flujo.ejecutar(flujo.Peticion("https://youtu.be/" + "x" * 11))
        return resultado, llamadas

    return preparar


# -- Descripcion -------------------------------------------------------

@pytest.mark.parametrize(
    "texto",
    [
        "Tema: como aprender Python de cero",
        "Instagram · TikTok",
        "Musica: Otra Cancion - Otro Artista",
    ],
)
def test_el_texto_libre_no_corta_el_analisis(entorno, texto):
    resultado, llamadas = entorno({"description": texto}, 30, {"original": 2})

    assert llamadas == ["original"]
    assert not resultado.desde_descripcion
    assert resultado.pistas[0].pista.artista == "Queen"
    assert resultado.pistas[-1].coincidencias == 0


def test_track_y_artist_si_cortan(entorno):
    resultado, llamadas = entorno({"track": "Tema", "artist": "Alguien"}, 30, {})

    assert llamadas == []
    assert resultado.desde_descripcion
    assert resultado.identificada


def test_track_con_creator_no_corta(entorno):
    """'creator' son los titulares de derechos, no siempre el artista."""
    resultado, llamadas = entorno(
        {"track": "Tema", "creator": "Una Discografica"}, 30, {"original": 2}
    )

    assert "original" in llamadas
    assert not resultado.desde_descripcion


def test_solo_candidatas_no_es_identificar(entorno):
    resultado, _ = entorno({"description": "Instagram · TikTok"}, 30, {})

    assert resultado.hay_pistas
    assert not resultado.identificada
    assert resultado.fuente_resuelta is None


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_la_consola_no_da_por_buena_una_candidata(monkeypatch, tmp_path, capsys, extra):
    candidata = PistaAgregada(Pista("Instagram", "TikTok"), 0, [], ["descripcion"])
    monkeypatch.setattr(config, "cargar_ajustes", lambda: Ajustes())
    monkeypatch.setattr(config, "configurar_logging", lambda **_: None)
    # main() redirige los manejadores de la raiz, entre ellos los de pytest.
    monkeypatch.setattr(cli.logging.getLogger(), "handlers", [])
    monkeypatch.setattr(cli.signal, "signal", lambda *_: None)
    monkeypatch.setattr(
        cli, "ejecutar", lambda *_: Resultado(origen="x", pistas=[candidata])
    )

    assert cli.main(["x", *extra]) == cli.SALIDA_ERROR
    assert "Instagram" in capsys.readouterr().out


def test_una_candidata_no_supera_a_un_acierto_tardio():
    acierto = PistaAgregada(REAL, 1, [30.0], ["original"])
    falsa = PistaAgregada(Pista("Python", "cero"), 1, [0.0], ["descripcion"])

    pistas = incorporar_candidatas([acierto], [falsa])

    assert [p.pista.artista for p in pistas] == ["Queen", "cero"]


def test_la_candidata_que_coincide_no_se_duplica():
    acierto = PistaAgregada(REAL, 2, [0.0, 6.0], ["original"])
    misma = PistaAgregada(Pista("Queen", "Bohemian Rhapsody"), 1, [0.0], ["descripcion"])

    pistas = incorporar_candidatas([acierto], [misma])

    assert len(pistas) == 1
    assert pistas[0].coincidencias == 2
    assert pistas[0].fuentes == ["original", "descripcion"]
    assert acierto.fuentes == ["original"]


# -- Largo de la huella --------------------------------------------------

def test_la_huella_cubre_la_ventana_entera():
    assert segundos_de_huella([Ventana(0, 0.0, 12.0)]) == 12
    assert segundos_de_huella([Ventana(0, 0.0, 7.4)]) == 8


def test_la_huella_no_pasa_del_maximo_de_shazam():
    assert segundos_de_huella([Ventana(0, 0.0, 20.0)]) == VENTANA_MAXIMA_S


def test_una_ventana_larga_se_reduce_sin_dejar_huecos():
    ajustes = Ajustes(ventana_s=20.0, paso_s=20.0).validar()

    assert ajustes.ventana_s == VENTANA_MAXIMA_S
    assert ajustes.paso_s <= ajustes.ventana_s


# -- Umbral de corte -----------------------------------------------------

@pytest.mark.parametrize(
    ("minimo", "ventanas", "esperado"), [(2, 1, 1), (2, 2, 2), (2, 9, 2), (3, 2, 2)]
)
def test_umbral_segun_las_ventanas(minimo, ventanas, esperado):
    assert umbral_corte(minimo, ventanas) == esperado


def test_un_video_corto_no_pasa_por_demucs(entorno):
    resultado, llamadas = entorno({}, 10, {"original": 1})

    assert llamadas == ["original"]
    assert resultado.fuente_resuelta == "original"


def test_un_video_largo_sigue_exigiendo_dos(entorno):
    _, llamadas = entorno({}, 30, {"original": 1})

    assert "demucs" in llamadas
