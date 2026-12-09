"""
Pruebas de la agregacion y el ranking de coincidencias.

Lo que se comprueba aqui es que la misma cancion detectada en varias
ventanas produzca una sola fila, con el recuento y los segundos correctos,
y que el orden refleje cual es la pista de fondo mas probable.
"""

from __future__ import annotations

from nucleo.modelos import Coincidencia, Pista, Ventana
from nucleo.reconocimiento import agregar, fusionar, hay_suficiente


def pista(titulo: str, artista: str, clave: str = "", **extra) -> Pista:
    return Pista(titulo=titulo, artista=artista, id_shazam=clave, **extra)


def coincidencia(p: Pista, inicio: float, fuente: str = "original") -> Coincidencia:
    indice = int(inicio // 6)
    return Coincidencia(p, Ventana(indice, inicio, inicio + 12.0), fuente)


def test_una_pista_en_varias_ventanas_es_una_sola_fila():
    reina = pista("Bohemian Rhapsody", "Queen", "40333609")
    entradas = [
        coincidencia(reina, 0.0),
        coincidencia(reina, 6.0),
        coincidencia(reina, 12.0),
    ]

    agregadas = agregar(entradas)

    assert len(agregadas) == 1
    assert agregadas[0].coincidencias == 3
    assert agregadas[0].segundos == [0.0, 6.0, 12.0]


def test_ordena_por_numero_de_coincidencias():
    mucha = pista("Cancion de fondo", "Artista A", "111")
    poca = pista("Corte incidental", "Artista B", "222")
    entradas = [
        coincidencia(poca, 0.0),
        coincidencia(mucha, 6.0),
        coincidencia(mucha, 12.0),
        coincidencia(mucha, 18.0),
    ]

    agregadas = agregar(entradas)

    assert [a.pista.titulo for a in agregadas] == [
        "Cancion de fondo",
        "Corte incidental",
    ]
    assert agregadas[0].coincidencias == 3


def test_el_empate_lo_gana_la_que_suena_antes():
    temprana = pista("Primera", "A", "111")
    tardia = pista("Segunda", "B", "222")
    entradas = [
        coincidencia(tardia, 30.0),
        coincidencia(tardia, 36.0),
        coincidencia(temprana, 0.0),
        coincidencia(temprana, 6.0),
    ]

    agregadas = agregar(entradas)

    assert agregadas[0].pista.titulo == "Primera"


def test_deduplica_por_identificador_de_shazam():
    """El mismo id con titulo escrito distinto sigue siendo una pista."""
    una = pista("Bohemian Rhapsody", "Queen", "40333609")
    otra = pista("Bohemian Rhapsody (Remastered)", "Queen", "40333609")

    agregadas = agregar([coincidencia(una, 0.0), coincidencia(otra, 6.0)])

    assert len(agregadas) == 1
    assert agregadas[0].coincidencias == 2


def test_deduplica_por_texto_cuando_no_hay_identificador():
    """Las pistas de la descripcion no traen id y se comparan por texto."""
    una = Pista(titulo="Bohemian Rhapsody", artista="Queen", origen="descripcion")
    otra = Pista(titulo="bohemian rhapsody!", artista="QUEEN", origen="descripcion")

    agregadas = agregar([coincidencia(una, 0.0), coincidencia(otra, 6.0)])

    assert len(agregadas) == 1


def test_no_repite_el_mismo_segundo():
    """Dos fuentes que coinciden en la misma ventana no duplican el instante."""
    reina = pista("Bohemian Rhapsody", "Queen", "40333609")
    entradas = [
        coincidencia(reina, 6.0, "original"),
        coincidencia(reina, 6.0, "no_vocals"),
    ]

    agregadas = agregar(entradas)

    assert agregadas[0].coincidencias == 2
    assert agregadas[0].segundos == [6.0]
    assert agregadas[0].fuentes == ["original", "no_vocals"]


def test_los_segundos_quedan_ordenados():
    reina = pista("Bohemian Rhapsody", "Queen", "40333609")
    entradas = [
        coincidencia(reina, 24.0),
        coincidencia(reina, 0.0),
        coincidencia(reina, 12.0),
    ]

    assert agregar(entradas)[0].segundos == [0.0, 12.0, 24.0]


def test_completa_metadatos_que_faltaban():
    """Una respuesta posterior puede traer el album que la primera omitio."""
    pobre = pista("Tema", "Artista", "999")
    rica = pista("Tema", "Artista", "999", album="Un disco", anio="1999")

    agregadas = agregar([coincidencia(pobre, 0.0), coincidencia(rica, 6.0)])

    assert agregadas[0].pista.album == "Un disco"
    assert agregadas[0].pista.anio == "1999"


def test_fusionar_suma_las_etapas():
    """Lo hallado en el instrumental se suma a lo hallado en el original."""
    reina = pista("Bohemian Rhapsody", "Queen", "40333609")
    original = agregar([coincidencia(reina, 0.0, "original")])
    instrumental = agregar(
        [coincidencia(reina, 12.0, "no_vocals"), coincidencia(reina, 18.0, "no_vocals")]
    )

    unido = fusionar(original, instrumental)

    assert len(unido) == 1
    assert unido[0].coincidencias == 3
    assert unido[0].segundos == [0.0, 12.0, 18.0]
    assert unido[0].fuentes == ["original", "no_vocals"]


def test_fusionar_mantiene_el_orden_por_recuento():
    principal = pista("Principal", "A", "111")
    secundaria = pista("Secundaria", "B", "222")

    unido = fusionar(
        agregar([coincidencia(secundaria, 0.0)]),
        agregar([coincidencia(principal, 6.0), coincidencia(principal, 12.0)]),
    )

    assert [a.pista.titulo for a in unido] == ["Principal", "Secundaria"]


def test_fusionar_sin_entradas():
    assert fusionar([], []) == []


def test_agregar_sin_coincidencias():
    assert agregar([]) == []


def test_umbral_de_corte():
    reina = pista("Bohemian Rhapsody", "Queen", "40333609")
    una = agregar([coincidencia(reina, 0.0)])
    dos = agregar([coincidencia(reina, 0.0), coincidencia(reina, 6.0)])

    assert not hay_suficiente(una, 2)
    assert hay_suficiente(dos, 2)
    assert hay_suficiente(una, 1)
    assert not hay_suficiente([], 1)


def test_etiqueta_para_el_portapapeles():
    agregadas = agregar([coincidencia(pista("Tema", "Artista", "1"), 0.0)])

    assert agregadas[0].pista.etiqueta == "Artista - Tema"
