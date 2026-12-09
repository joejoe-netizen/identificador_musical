"""
Pruebas de la lectura de pistas declaradas por el video.

Es el atajo mas barato del programa: si YouTube ya dice que cancion suena,
no hay que descargar ni separar nada.
"""

from __future__ import annotations

from pathlib import Path

from nucleo.descarga import pistas_desde_descripcion, pistas_desde_metadatos

DATOS = Path(__file__).parent / "datos"


def test_ficha_musical_de_los_metadatos():
    """Los campos track y artist son la fuente mas fiable."""
    pistas = pistas_desde_metadatos(
        {
            "track": "Bohemian Rhapsody",
            "artist": "Queen",
            "album": "A Night at the Opera",
            "release_year": 1975,
        }
    )

    assert len(pistas) == 1
    assert pistas[0].titulo == "Bohemian Rhapsody"
    assert pistas[0].artista == "Queen"
    assert pistas[0].album == "A Night at the Opera"
    assert pistas[0].anio == "1975"
    assert pistas[0].origen == "descripcion"


def test_metadatos_sin_ficha_musical():
    assert pistas_desde_metadatos({"title": "Un video cualquiera"}) == []


def test_linea_con_prefijo_musica():
    texto = DATOS.joinpath("descripcion_ejemplo.txt").read_text(encoding="utf-8")

    pistas = pistas_desde_descripcion(texto)

    assert len(pistas) == 1
    assert pistas[0].titulo == "Bohemian Rhapsody"
    assert pistas[0].artista == "Queen"


def test_prefijos_en_ingles():
    pistas = pistas_desde_descripcion("Song: Smells Like Teen Spirit - Nirvana")

    assert pistas[0].titulo == "Smells Like Teen Spirit"
    assert pistas[0].artista == "Nirvana"


def test_formato_con_punto_medio():
    """Es el formato de la ficha musical que muestra YouTube."""
    pistas = pistas_desde_descripcion("Bohemian Rhapsody · Queen")

    assert pistas[0].titulo == "Bohemian Rhapsody"
    assert pistas[0].artista == "Queen"


def test_separador_by():
    pistas = pistas_desde_descripcion("Music: Clair de Lune by Claude Debussy")

    assert pistas[0].titulo == "Clair de Lune"
    assert pistas[0].artista == "Claude Debussy"


def test_sin_separador_queda_solo_el_titulo():
    pistas = pistas_desde_descripcion("Musica: Cancion sin artista conocido")

    assert pistas[0].titulo == "Cancion sin artista conocido"
    assert pistas[0].artista == ""


def test_descripcion_sin_pistas():
    texto = (
        "Suscribete al canal y activa la campanita.\n"
        "Mi setup: teclado, monitor y silla.\n"
        "Contacto: correo@ejemplo.com\n"
    )

    assert pistas_desde_descripcion(texto) == []


def test_descripcion_vacia():
    assert pistas_desde_descripcion("") == []
    assert pistas_desde_descripcion("\n\n  \n") == []


def test_no_repite_la_misma_pista():
    texto = "Musica: Tema - Artista\nSong: Tema - Artista\n"

    assert len(pistas_desde_descripcion(texto)) == 1


def test_descripcion_automatica_de_youtube():
    """En las automaticas el titulo y el artista van en lineas propias."""
    texto = (
        "Provided to YouTube by Universal Music Group\n"
        "Bohemian Rhapsody\n"
        "Queen\n"
        "A Night at the Opera\n"
    )

    pistas = pistas_desde_descripcion(texto)

    assert pistas[0].titulo == "Bohemian Rhapsody"
    assert pistas[0].artista == "Queen"


def test_ignora_lineas_demasiado_largas():
    """Un parrafo entero no es una ficha de cancion."""
    largo = "Musica: " + "palabra " * 60

    assert pistas_desde_descripcion(largo) == []


def test_creator_sin_track_no_es_una_cancion():
    """
    Regresion: YouTube rellena 'creator' con los titulares de derechos de
    cualquier video. Tomarlo por una ficha musical hacia que el programa
    se saltara todo el analisis con una pista inventada y sin titulo.
    """
    pistas = pistas_desde_metadatos(
        {
            "title": "Queen - Bohemian Rhapsody (Live Aid 1985)",
            "creator": "Live Aid, Queen Official",
            "release_year": 1985,
        }
    )

    assert pistas == []


def test_track_sin_artista_usa_el_creator():
    """Con 'track' presente, 'creator' si sirve como artista."""
    pistas = pistas_desde_metadatos(
        {"track": "Bohemian Rhapsody", "creator": "Queen"}
    )

    assert len(pistas) == 1
    assert pistas[0].artista == "Queen"
