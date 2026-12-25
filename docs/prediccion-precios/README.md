# Predicciones de precios publicadas antes de conocer el resultado

Cada archivo `AAAA-MM-DD.csv` lista las ofertas vigentes ese día cuya cadena publica hasta cuándo duran, con su precio y la proporción de subidas que se espera al acabar (`expected_share`). Se sube a GitHub antes de que terminen, así que la fecha del *commit* demuestra que no se escribieron a posteriori. Son hechos públicos de las webs de las cadenas: no hay ningún dato personal.

## Qué se predice

> Cuando acaba una oferta con fecha de fin publicada, el precio sube un 5 % o más.

La regla no usa ningún modelo: la proporción esperada es la que se midió en las ofertas ya terminadas de la misma cadena ([decisión 0039](../../knowledge/decisions/0039-buy-now-from-published-offer-ends.md)).

| Cadena | Subieron | Esperado | Campañas grandes medidas |
| --- | --- | --- | --- |
| Gadis | 541 de 597 | 91 % | 1 |
| Aldi | 47 de 63 | 75 % | 1 |
| Froiz | 412 de 556 | 74 % | 1 |

## Predicciones del 24 de diciembre de 2026

1.473 ofertas. Las campañas grandes, que son las que deciden:

| Cadena | Último día | Ofertas | Esperado |
| --- | --- | --- | --- |
| Aldi | 27 de diciembre de 2026 | 102 | 75 % |
| Gadis | 29 de diciembre de 2026 | 390 | 91 % |
| Froiz | 6 de enero de 2027 | 794 | 74 % |

## Cómo se juzgan

Criterio fijado el 24 de diciembre, antes de conocer ningún resultado:

- Se compara el precio anotado con el primero que se lea después del último día, dentro de los diez días siguientes.
- **Se cumple** en una campaña si sube un 5 % o más al menos el 60 % de las ofertas comparadas. **Falla** si no llega al 50 %; entre medias, no concluye.
- La referencia es «el precio no cambia»: entre los productos que no están rebajados, en unos diez días solo sube un 5 % o más entre el 1 % y el 2 %.
- Los productos que dejan de venderse o cambian de tamaño no cuentan ni a favor ni en contra, y se dice cuántos son.
- Una cadena con una campaña grande por debajo del 50 % deja de dar avisos en la app sin que nadie intervenga.

Resultado: `smart-basket-forecast report`, o la tarjeta «Qué hacen los precios al acabar una oferta» del panel de precios.

## Qué no demuestra

Los precios de una campaña se mueven a la vez, así que cientos de ofertas de un mismo folleto valen casi como un solo caso. Hay una campaña grande por cadena, y todas en Navidad. Hacen falta tres o cuatro por cadena, algunas fuera de estas fechas, para dar la proporción por buena.
