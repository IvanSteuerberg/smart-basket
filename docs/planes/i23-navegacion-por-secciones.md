# Plan: navegación por secciones (iteración 23)

## Contexto

El autor, el 12-12: «Tenemos que hacer el mejor recomendador posible del mundo con navegación tremendamente fácil e intuitiva y completa. Además de lo innovador de las listas a texto.» Le gustó el boceto de la decisión 0031 y pidió terminar la navegación.

**Qué hay hoy en la app.** 13 secciones → 58 familias → 7.965 hojas. Las hojas se eligen en un desplegable «Subcategoría»: unas 137 por familia, demasiadas.
- Filtros que ya existen:
  - marca, escrita a mano;
  - marca blanca, sin gluten, sin lactosa, vegano;
  - ofertas, precio y «cerca de mí».
- Orden por relevancia, por €/kg o por precio.
- «Por producto / Por súper».
- Fotos en las tarjetas.
- No usa las características de la decisión 0031.

**El boceto.** Para quesos, yogures y aceites:
- secciones definidas como reglas sobre hojas y valores;
- botones de filtro de un toque con su recuento;
- tipo de queso;
- «Añadir cualquier…».

## Metas medibles, sin rebajarlas

1. Toda ficha viva (33.547) sale en al menos una sección de su familia, y se llega a ella desde el inicio en 3 toques como mucho: sección, familia y sección de la familia.
2. De 5 a 15 secciones por familia, con nombres como los de las webs de los súper y ninguna vacía.
3. Todo botón de filtro enseña su recuento y nunca lleva a cero resultados. Esto vale para las características que separan, el tipo, las marcas y las dietas.
4. Hay un buscador dentro de la familia o la sección, que filtra lo que se está viendo.
5. Hay fotos en las familias, las secciones y las fichas, todas fotos reales de productos.
6. «Añadir cualquier…» desde unos filtros crea una línea que el recomendador resuelve con lo más barato por kilo de esa vista. La misma línea escrita en texto («queso de vaca en lonchas») da la misma vista.
7. Rapidez: p95 por debajo de 300 ms en secciones y filtros, sobre el catálogo vivo.
8. Ninguna regresión: R1–R4 cuestan igual o menos y la batería de 132 líneas no cambia.
9. La QA de Opus en navegador, en móvil y escritorio, da APROBADO.

## Requisito del catálogo (de la I21)

Una navegación limpia necesita un catálogo sin fichas repetidas:
- **Piloto de hoy:** la relectura de quesos y yogures, con fusiones y nombres legibles.
- **Las otras 56 familias:** la relectura ya está en marcha con Ember, que solo es gratis hasta el 15-12, y Savant. Se aplica familia a familia, con una auditoría a ciegas por muestra y nombres legibles.

## Entregas (grafo)

| Id | Entrega | Depende de | Quién |
|---|---|---|---|
| E0 | Relectura y fusión de las 56 familias, nombres legibles, auditoría | piloto validado | Lote (yo) |
| C0 | Contratos (ver abajo) | — | ds |
| E1 | Secciones de las 58 familias (ver abajo) | C0 | Lote (yo) |
| E2 | Servidor (ver abajo) | C0 | ds |
| E3 | Pantalla (ver abajo) | C0 | ds |
| E4 | Línea desde la navegación (ver abajo) | C0 | ds |
| QA | Batería completa, revisión transversal de Sonnet y QA de Opus en navegador | todo | — |

**C0, contratos.**
- Formato `seed/data/sections_es.json`, con una lista por familia de secciones: clave, nombre, orden y regla (hojas, valores, palabras).
- Tablas `catalog_section` y `canonical_section`, materializada y refrescada tras cada cambio del catálogo.
- Cargador y validador.
- Modelos de la API y tipos de TypeScript.

**E1, secciones de las 58 familias.**
- Ember propone las secciones y Savant las rebate. Reviso yo, con un informe de cobertura del 100 %.
- El piloto son quesos, yogures y aceites, con las reglas del boceto.
- El tipo es una característica allí donde haga falta, como en quesos.

**E2, servidor.**
- `GET /api/families/{key}`: las secciones con su recuento y su foto.
- `GET /api/canonicals` acepta `family`, `nav_section` y `values`, y devuelve `facets`: valores con recuento y marcas con recuento.
- Búsqueda dentro de la vista y caché.

**E3, pantalla, pensada primero para móvil.**
- Familias con foto, cuadrícula de secciones, filtros de un toque con recuento, marcas de un toque y buscador dentro.
- La ficha enseña sus valores y tiene «Añadir cualquier…».
- Matriz de estados: cargando, error, y un vacío que nunca debería darse.

**E4, línea desde la navegación.**
- La línea guarda la vista (familia, sección y valores) y el recomendador la resuelve.
- Su texto es legible, y escrito a mano da lo mismo.

**Revisión.** Sonnet revisa C0, E2, E3 y E4 en una sola pasada. Las fusiones del catálogo llevan la auditoría a ciegas de tres modelos.

**Implementadores.**
- ds por la clave 2 (semana al 77 %, tope 95 %; mes al 38 %, tope 50 %).
- Si ds no basta: Ember hasta el 15-12, y luego Sonnet.

## Dónde

- Rama `feat/i23-navegacion` desde `feat/i21-catalogo-comparable`, porque usa las características.
- Plan en `docs/planes/i23-navegacion-por-secciones.md`.
- Decisión 0035: la navegación como vistas sobre características. Es diseño que sale de 0031, así que no lleva Señal.
- Registro y conocimiento al cerrar cada bloque.
- Solo commits locales. Push, PR y OSF con tu visto bueno.

## Comprobación final

- La batería completa (backend y web) y el typecheck, en verde.
- Un informe de cobertura con 0 fichas sin sección y 0 secciones vacías.
- Una prueba de filtros: ningún botón lleva a cero.
- p95 medido.
- R1–R4 y la batería de líneas.
- Capturas en móvil y escritorio.
- APROBADO en la QA de Opus.
