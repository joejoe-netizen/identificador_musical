"""
Pruebas del calculo de ventanas.

Es la funcion pura mas delicada del programa: de ella dependen cuantas
consultas se hacen a Shazam y que tramos del audio quedan cubiertos.
"""

from __future__ import annotations

import pytest

from nucleo.audio import calcular_ventanas
from nucleo.modelos import ErrorAudio


def test_short_de_sesenta_segundos():
    """Caso tipico: 60 s con ventana de 12 y paso de 6."""
    ventanas = calcular_ventanas(60.0, 12.0, 6.0)

    assert len(ventanas) == 9
    assert ventanas[0].inicio == 0.0
    assert ventanas[0].fin == 12.0
    assert ventanas[-1].fin == pytest.approx(60.0)
    assert [v.indice for v in ventanas] == list(range(9))


def test_las_ventanas_se_solapan():
    """El paso menor que el largo es lo que garantiza el solapamiento."""
    ventanas = calcular_ventanas(60.0, 12.0, 6.0)

    for anterior, siguiente in zip(ventanas, ventanas[1:]):
        assert siguiente.inicio < anterior.fin


def test_sin_huecos_entre_ventanas():
    """Ningun instante del tramo puede quedar sin analizar."""
    ventanas = calcular_ventanas(47.0, 10.0, 7.0)

    for anterior, siguiente in zip(ventanas, ventanas[1:]):
        assert siguiente.inicio <= anterior.fin
    assert ventanas[0].inicio == 0.0
    assert ventanas[-1].fin == pytest.approx(47.0)


def test_audio_mas_corto_que_la_ventana():
    """Un audio de 8 s con ventana de 12 da una sola consulta."""
    ventanas = calcular_ventanas(8.0, 12.0, 6.0)

    assert len(ventanas) == 1
    assert ventanas[0].inicio == 0.0
    assert ventanas[0].fin == 8.0


def test_duracion_exacta_de_una_ventana():
    """El borde donde la duracion coincide con el largo de ventana."""
    ventanas = calcular_ventanas(12.0, 12.0, 6.0)

    assert len(ventanas) == 1
    assert ventanas[0].duracion == pytest.approx(12.0)


def test_la_ultima_ventana_se_ancla_al_final():
    """Con una cola sobrante, la ultima ventana se pega al final."""
    ventanas = calcular_ventanas(20.0, 12.0, 6.0)

    assert ventanas[-1].fin == pytest.approx(20.0)
    assert ventanas[-1].duracion == pytest.approx(12.0)


def test_rango_acotado():
    """Con desde y hasta solo se analiza el tramo pedido."""
    ventanas = calcular_ventanas(300.0, 12.0, 6.0, desde_s=30.0, hasta_s=60.0)

    assert ventanas[0].inicio == pytest.approx(30.0)
    assert ventanas[-1].fin == pytest.approx(60.0)
    assert all(30.0 <= v.inicio and v.fin <= 60.0 for v in ventanas)


def test_hasta_mas_alla_del_final_se_recorta():
    """Pedir mas alla de la duracion no inventa audio."""
    ventanas = calcular_ventanas(40.0, 12.0, 6.0, hasta_s=999.0)

    assert ventanas[-1].fin == pytest.approx(40.0)


def test_maximo_reparte_por_todo_el_tramo():
    """El tope de consultas no puede quedarse solo con el principio."""
    completas = calcular_ventanas(600.0, 12.0, 6.0)
    limitadas = calcular_ventanas(600.0, 12.0, 6.0, maximo=10)

    assert len(completas) > 10
    assert len(limitadas) == 10
    assert limitadas[0].inicio == completas[0].inicio
    assert limitadas[-1].fin == pytest.approx(completas[-1].fin)
    # Reparto parejo: la distancia entre consultas es mucho mayor que el paso.
    assert limitadas[1].inicio - limitadas[0].inicio > 6.0


def test_maximo_mayor_que_las_ventanas_no_cambia_nada():
    ventanas = calcular_ventanas(60.0, 12.0, 6.0, maximo=100)

    assert len(ventanas) == 9


def test_indices_consecutivos_tras_limitar():
    """Los indices se renumeran para nombrar los archivos temporales."""
    ventanas = calcular_ventanas(600.0, 12.0, 6.0, maximo=5)

    assert [v.indice for v in ventanas] == [0, 1, 2, 3, 4]


def test_rango_invertido_falla():
    with pytest.raises(ErrorAudio):
        calcular_ventanas(60.0, 12.0, 6.0, desde_s=40.0, hasta_s=20.0)


def test_rango_fuera_del_audio_falla():
    with pytest.raises(ErrorAudio):
        calcular_ventanas(30.0, 12.0, 6.0, desde_s=60.0)


def test_parametros_no_positivos_fallan():
    with pytest.raises(ErrorAudio):
        calcular_ventanas(60.0, 0.0, 6.0)
    with pytest.raises(ErrorAudio):
        calcular_ventanas(60.0, 12.0, -1.0)
    with pytest.raises(ErrorAudio):
        calcular_ventanas(0.0, 12.0, 6.0)


def test_etiqueta_legible():
    ventanas = calcular_ventanas(120.0, 12.0, 6.0)

    assert ventanas[0].etiqueta == "0:00-0:12"
