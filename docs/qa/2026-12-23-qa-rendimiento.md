# QA de rendimiento: la app como la usa alguien que no para

- **Fecha:** 23 de diciembre de 2026
- **Rama:** `feat/i24-catalogo-por-caracteristicas`, sobre la app en marcha (`http://127.0.0.1:8080`, base `smart_basket`, 102.019 productos)
- **Qué se midió:** 1.682 peticiones distintas a la API, 25 listas de la compra y unas 750 acciones en un navegador automatizado (Chromium), en escritorio, en móvil y en un móvil lento con 4G.
- **Cómo leer las cifras:** milisegundos. *p50* es lo normal; *p95*, lo que tardan como mucho 95 de cada 100. Por debajo de unos 100 ms se percibe como instantáneo.

## Resultado

| | Antes | Ahora |
|---|---|---|
| Entrar por primera vez, hasta ver algo | 1.000–9.000 | 124–196 |
| Tocar algo en la web (escritorio, p50 / p95) | 30 / 101 | 27–30 / 40–47 |
| Tocar algo en la web (móvil, p50 / p95) | sin medir | 19 / 67 |
| Tocar algo en un móvil lento con 4G (p50 / p95) | sin medir | 114 / 217 |
| Volver atrás (escritorio, p50 / p95) | 14 / 35 | 14–17 / 25–36 |
| API, primera vez que alguien pide algo (p50 / p95) | 23 / 139 | 12 / 79 |
| API, petición repetida (p50 / p95) | 2 / 3 | 1 / 2 |
| API recién arrancada, primeros 10 s (p50 / p95) | 1.284 / 4.037 | 55 / 283 |
| 25 usuarios a la vez (p50 / p95) | 10 / 19 | 9 / 17, unas 2.400 peticiones por segundo |
| Entender una lista escrita (p50 / p95) | 2.489 / 7.405 | 102–126 / 202–226 |
| Calcular la cesta a pie (p50 / p95) | 533 / 1.086 | 369–461 / 814–930 |

En los recorridos finales no hubo peticiones fallidas, errores de JavaScript ni fotos rotas.

**Lo que aún no vuela son las fotos que no tienen copia propia todavía.** Hoy hay unas 15.000 copias; faltan unas 17.000 de las que salen primero en las tarjetas, y se hacen solas. Una foto sin copia puede tardar más de 5 segundos; con copia sale en unas decenas de milisegundos.

## API por tipo de petición

Primera vez que se pide cada cosa, con los datos del catálogo ya en memoria.

| Petición | Casos | Antes p50 / p95 | Ahora p50 / p95 | Repetida p50 / p95 |
|---|---|---|---|---|
| Sección + súper | 78 | 140 / 257 | 68 / 150 | 1 / 2 |
| Filtros combinados | 89 | 76 / 211 | 59 / 115 | 1 / 2 |
| Buscar productos | 127 | 51 / 149 | 29 / 113 | 1 / 2 |
| Familia + súper | 180 | 56 / 146 | 36 / 109 | 1 / 2 |
| Buscar artículos | 127 | 40 / 157 | 24 / 79 | 1 / 2 |
| Marca | 118 | 34 / 92 | 20 / 65 | 1 / 2 |
| Sugerencias al escribir | 60 | 38 / 60 | 35 / 43 | 1 / 2 |
| Familia grande | 15 | 22 / 54 | 17 / 37 | 2 / 2 |
| Un filtro | 177 | 16 / 32 | 12 / 26 | 1 / 2 |
| Familia | 44 | 17 / 37 | 13 / 25 | 1 / 2 |
| Seguir bajando | 45 | 18 / 30 | 14 / 23 | 1 / 2 |
| Sección de familia | 236 | 12 / 21 | 10 / 17 | 1 / 2 |
| Ficha de producto | 120 | 16 / 23 | 6 / 16 | 1 / 2 |
| Ficha de artículo | 120 | 7 / 16 | 5 / 10 | 1 / 2 |
| Ordenar | 45 | 17 / 27 | 1 / 2 | 1 / 2 |

El peor caso bajó de 1.088 a 383 ms. En el uso real es mejor: las pantallas que están a un toque se preparan de antemano.

## Navegador por acción

Hasta que cambia el contenido, sin contar las fotos (p50 / p95).

| Acción | Escritorio (85 acciones) | Móvil (58) | Móvil lento con 4G (40) |
|---|---|---|---|
| Abrir sección | 24 / 47 | 50 / 65 | 162 / 261 |
| Abrir familia | 34 / 40 | 51 / 162 | 208 / 217 |
| Sección de la familia | 29 / 30 | 48 / 48 | 143 / 167 |
| Poner un filtro | 46 / 129 | – | 140 / 208 |
| Elegir supermercado | 41 / 46 | – | 147 / 147 |
| Buscar desde la portada | 34 / 34 | 67 / 95 | 154 / 154 |
| Abrir ficha | 29 / 30 | 52 / 66 | 132 / 154 |
| Volver atrás | 14 / 25 | 13 / 21 | 36 / 103 |
| Entrar en frío | 183 | 222 | 841 |
| Entrar otra vez | 69 | 107 | 364 |

En los casos con menos de cinco muestras el p95 es simplemente el peor visto.

## Fallos encontrados y corregidos

1. **Las listas esperaban al modelo de IA sin necesidad.** «Queso», «leche» o «pasta» a secas provocaban una llamada de 2 a 12 segundos aunque el catálogo ya sabe qué comprar. 21 de 25 listas llamaban al modelo; ahora esas mismas listas no hacen ninguna llamada. Solo se consulta lo que de verdad no se entiende («algo para la cena»).
2. **La API recién arrancada era lenta unos 40 segundos.** Ahora abre con las respuestas de la última vez, guardadas en disco, y las renueva por detrás.
3. **La letra venía de Google** y bloqueaba la primera imagen de la web hasta 9 segundos. Ahora la sirve la app.
4. **PostgreSQL llevaba los ajustes de fábrica.** Con memoria adecuada, el peor filtro pasó de 1.334 a 155 ms.
5. **Las fotos venían a tamaño completo de cada cadena** (de 55 KB a 2,6 MB). La app guarda copias de unos 7 KB de media.
6. **La cesta perdía unos 100 ms** releyendo los nombres de las columnas en cada producto, y otros 70 preguntando otra vez el mismo trayecto.
7. **Al volver atrás**, la posición se colocaba un instante después de pintar. Ahora se coloca antes.
8. **Cuatro logos eran imitaciones** (Lupa, Froiz, El Corte Inglés y Carrefour). Los doce son ya los reales.
9. **Huecos en blanco:** una foto lenta parecía rota. Ahora aparece un icono suave si tarda.

## Qué se comprobó además de la velocidad

- Las cuatro listas reales de referencia dan los mismos totales a pie que antes de optimizar (18,43 / 35,30 / 19,30 / 11,11 €), sin nada por encontrar.
- Las 28 palabras generales («queso», «leche», «detergente»…) compran algo.
- La réplica del catálogo se reconstruyó en una base sin fichas: 100.917 productos en el mismo artículo y 923.497 características iguales a la exportación final. La búsqueda por significado hay que regenerarla aparte y ese paso no se ha probado.
- Pruebas automáticas en verde: servidor (por partes, tras actualizar dos pruebas que se habían quedado viejas) y 473 de la web.

## Lo que queda

- **Fotos:** terminar las copias. En total ocuparían unos 0,7 GB (92.246 fotos).
- **Aldi, Dia y Lupa** no permiten la copia automática. Sus fotos se cargan de su web y a veces tardan segundos; en las tarjetas se prefiere la foto de otra cadena si la hay.
- **Sección entera + un súper** es la petición más lenta la primera vez (p95 de 150 ms).
- **La cesta** tarda entre 0,3 y 1 segundo: es cálculo real sobre las doce cadenas.
- **`localhost` añade unos 300 ms** por conexión nueva en este ordenador, por cómo Windows y WSL resuelven ese nombre. Con `http://127.0.0.1:8080` no ocurre.

## Límites de la medida

- Todo se midió en el mismo ordenador que sirve la app; por internet se suma la red.
- El móvil lento es una simulación (60 ms de latencia, 12 Mb/s y procesador cuatro veces más lento).
- El recorrido automático lo rechazan los servidores de fotos de Dia y Lupa, que a un navegador normal sí se las sirven.
- La medida «antes» del navegador es la del primer recorrido de la tarde, más corto que los finales.
- El navegador cuenta como «salto» algunas vueltas atrás (hasta 0,31). Revisadas una a una, son una pantalla que sustituye a otra de golpe, no elementos que se muevan.
