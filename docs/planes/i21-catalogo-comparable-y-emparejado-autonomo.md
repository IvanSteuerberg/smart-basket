# Plan de Iteración 21 (`feat/i21-catalogo-comparable`): catálogo comparable entre cadenas y emparejado autónomo

> **Estado:** ejecutada entre el 6 y el 8 de diciembre de 2026 y **abierta**: el autor no la da por cerrada hasta que todo el catálogo esté revisado (§7 dice qué falta y por dónde seguir). Nada del trabajo del 7 y del 8 está en un commit todavía. Lo decidido está en las decisiones [0028](../../knowledge/decisions/0028-comparable-catalog-and-reversible-regroup.md) y [0029](../../knowledge/decisions/0029-comparable-unit-and-product-measures.md) y lo medido en la [evaluación del catálogo](../../knowledge/evaluation/catalog-agent-evaluation.md). Este documento se conserva como el plan del 5 de diciembre: durante la Ola 2 las auditorías a ciegas mostraron que fusionar canónicos no bastaba y la capa de canónicos se reconstruyó desde los productos (entrega `E7`, no prevista en §4). Las metas de §2 quedaron como propuesta: R1, R2 y R4 no se alcanzan y R5, R6 y R7 siguen sin medir tras el reagrupado. Iba **después** de la [Iteración 20](i20-separar-canonicos-y-tamanos.md) y **antes** de la [Iteración 22](i22-precio-de-referencia-y-respaldo.md).

---

## 1. Diagnóstico (medido el 5 de diciembre, durante I20)

El catálogo está bien clasificado: en I15–I17 las auditorías completas dejaron 0 errores de familia en los 96.197 productos (`knowledge/evaluation/catalog-agent-evaluation.md`). El problema es otro: **es demasiado fino para comparar precios**.

| Medida | Valor |
|---|---|
| Canónicos con productos activos | 35.791 |
| Canónicos con un solo producto | 26.501 (**74 %**) |
| Canónicos con productos de 2 o más cadenas | 6.722 (19 %) |
| Productos en un canónico de 2 o más cadenas | **65,1 %** |
| Productos en un canónico de 4 o más cadenas | 46,2 % |

Canónicos de un solo producto por cadena: El Corte Inglés 8.821, Alcampo 6.834, Carrefour 4.019, Froiz 2.656, Aldi 1.263, Gadis 814, Lupa 760, Mercadona 587, Alimerka 566, Dia 106, Lidl 72, E.Leclerc 3.

**Origen de la fragmentación.** Una muestra aleatoria de 25 canónicos de un solo producto lo muestra:
- La `variant_key` lleva atributos de preferencia: sabores («naranja sanguina», «brownie chocolate»), líneas de marca («aniversario»), recuentos («24 unidades»).
- Cada combinación nueva crea un canónico. Un sabor de una sola marca acaba en su propio canónico y no se compara con nada.
- Casi no hay duplicados exactos: solo 8 pares con el mismo nombre en la misma categoría. Por eso no basta con una deduplicación por nombre.

**Efecto en el emparejado.** Al buscar el canónico de un producto nuevo con embeddings (`text-embedding-3-small`, 298 productos de Mercadona):
- top-1: 33,6 %;
- top-5: 74,2 %;
- top-10: 84,2 % (el verificador recibe 8 candidatos).

En I14, con 2.185 canónicos, el top-1 era del 75,7 %. En el 98 % de la muestra, el canónico correcto tiene en su misma categoría un hermano cuyo nombre es una ampliación del suyo.

---

## 2. Qué significa «listo» (objetivos que se congelan en la Ola 0)

Propuesta, pendiente del visto bueno del autor:

| # | Objetivo | Hoy | Meta |
|---|---|---|---|
| R1 | Productos activos en un canónico con 2 o más cadenas | 65,1 % | ≥ 85 % |
| R2 | Canónicos con un solo producto | 74 % | ≤ 30 % |
| R3 | Fusiones correctas en una auditoría a ciegas de 200 fusiones con un modelo independiente, más 20 revisadas por el autor | — | ≥ 98 % |
| R4 | Canónico correcto entre los 8 primeros candidatos para un producto nuevo (conjunto de oro de 300, congelado, de varias cadenas) | 79,2 % (90,9 % con centroides, §5) | ≥ 95 % |
| R5 | Precisión de lo que se asigna sin revisión (auditoría a ciegas, n = 250) | — | ≥ 98 % |
| R6 | Productos nuevos asignados sin pasar por revisión | — | ≥ 90 %, con la cola ≤ 2 % al día |
| R7 | Líneas de las listas de prueba del autor (en local, nunca en el repo) que llevan a un canónico con precio en 3 o más cadenas de León | por medir | ≥ 90 % |

R1, R2 y R7 miden si el comparador sirve. R3 y R5 miden que no se estropee nada al fusionar. R4 y R6 miden si funciona solo.

---

## 3. Palancas

1. **Granularidad del canónico (decisión de fondo, §6).**
   - El canónico pasa a ser el producto comparable.
   - Los atributos de la `variant_key` se dividen en dos clases:
     - **de identidad:** cambian lo que es el producto (sabor, sin lactosa, integral, desnatada, especie de la mascota, uso de la nata);
     - **de preferencia:** línea de marca (Activia, bífidus de marca, 0 % de una gama), formato.
   - Solo los de identidad separan canónicos. Los de preferencia quedan como atributos del producto para filtrar y para fijar marca, como ya pide la UX de listas.
   - El tamaño, el pack y el número de unidades no separan nunca ni entran en la `variant_key`: ya están en `base_quantity` y `pack_count`, y se comparan por el €/kg.
   - **Regla del autor (6 de diciembre de 2026):** un canónico es «lo que pondrías en la lista sin pensar en la marca». «Yogur natural» y «yogur de fresa» son dos canónicos; Activia natural y el natural de marca blanca, uno solo.
   - **Línea genérica:** una línea que solo nombra el producto general («yogur») acepta cualquier canónico de esa categoría. Si el usuario tiene una preferencia habitual (marca fijada o lo que suele comprar, guardado en su dispositivo), se usa por defecto, a la vista y fácil de cambiar.
2. **Fusión reversible de canónicos.** Es el espejo de `canonical_split` de I20: una tabla `canonical_merge` con traza y deshacer.
   - **Candidatos:** misma hoja, atributos de identidad compatibles (reutilizando `attributes_compatible` y las guardas `mutex_compatible`), coseno ≥ τ entre centroides y similitud de trigramas.
   - **Juez:** DeepSeek por lotes. No pisa nada asignado por `review` ni por `ean`.
   - **Rutas de las separaciones de I20:** `SplitRoutes` (`matching/catalog.py`) descarta hoy los hijos fusionados. Al fusionar, las rutas deben seguir `merged_into` hasta el destino; si no, el emparejado por reglas devolvería esos productos al origen de la separación.
3. **Vector del canónico = centroide de sus productos.** Sustituye al vector de su nombre corto. La mejora se mide antes de decidir (§5).
4. **Búsqueda híbrida.**
   - Se combina el embedding con trigramas (`pg_trgm`, sin coste) mediante *reciprocal rank fusion*.
   - Se filtran antes la unidad base y la categoría.
5. **Puerta de autonomía.**
   - Se asigna solo cuando la regla o el EAN, el embedding y el verificador coinciden, con un umbral calibrado para R5.
   - Una auditoría por muestreo continua mide la precisión real. Si baja, el umbral sube solo.
   - Los conflictos van a la cola, y cada corrección del autor se convierte en regla (`match-decisions.json`).

---

## 4. Entregas (esbozo; se detalla al aprobar)

| Entrega | Contenido |
|---|---|
| E0 | Contratos: migración `0016_canonical_merge`, clases de atributo (identidad o preferencia), conjunto de oro congelado con su SHA-256, métricas R1–R7 como comando |
| E1 | Clasificación de los atributos de la `variant_key` (reglas y diccionario; el LLM solo para lo que quede sin clasificar) |
| E2 | Fusión: candidatos, juez, aplicar y deshacer, con dry-run e informe en `DATA_DIR` |
| E3 | Centroides y búsqueda híbrida en `nearest_canonicals` |
| E4 | Puerta de autonomía y auditoría continua por muestreo |
| Ola 2 | Fusión en vivo por categorías con auditoría, medición de R1–R7 y ADR |

---

## 5. Medidas previas (antes de congelar el plan)

- **Centroide frente a nombre (medido el 5 de diciembre, tras el recálculo de I20):**
  - Muestra de 298 productos de Mercadona y 37.692 canónicos, con *leave-one-out* (el producto no entra en el centroide de su canónico).
  - Si el canónico no tiene otros productos (51 de 298), se usa el vector del nombre.

  | Vector del canónico | top-1 | top-5 | top-8 | top-10 |
  |---|---|---|---|---|
  | Nombre (hoy) | 33,6 % | 74,2 % | 79,2 % | 84,2 % |
  | Centroide de sus productos | **48,0 %** | **84,2 %** | **90,9 %** | **93,3 %** |

  El centroide sube el top-8 casi 12 puntos sin cambiar de modelo ni de catálogo. Con la fusión de §3.2, menos canónicos tendrían un solo producto, y el efecto debería ser mayor.
- **Clasificación de atributos:** cuántas `variant_key` distintas hay y qué parte cubre un diccionario sencillo.
- **R7 hoy:** el estado de las listas de prueba del autor.

---

## 6. Preguntas para el autor

1. ~~**Granularidad**~~ **Respondida el 6 de diciembre:** el sabor separa; la línea de marca no separa; el tamaño, el pack y el número de unidades nunca separan. «Yogur» a secas acepta cualquiera, con la preferencia habitual del usuario por defecto si la hay (§3.1).
2. **Metas de §2:** ¿valen las cifras propuestas?
3. **Memoria de prompts:** la granularidad del canónico es una decisión de fondo. ¿Le abrimos una Señal de Tiempo, con Opus y Gemini 4 Neon por `agy` como fuentes?

## 7. Estado a 8 de diciembre de 2026 y por dónde seguir

**Hecho y aplicado en la base de datos real** (reagrupaciones 3 a 20, todas reversibles con `undo-regroup`):

- 27.615 canónicos con productos; ningún nombre repetido en dos canónicos; ningún producto activo en un canónico retirado.
- La hoja de los **20.871 canónicos que están en hojas oficiales** está auditada con juez, refutador y revisión a mano de los rechazos (reagrupaciones 16 a 19).
- Un canónico admite productos que las cadenas miden de forma distinta y nunca se estima una medida (decisión 0029, migración `0019`). 969 productos se comparan en una medida distinta de la que declaran; 1.020 (571 canónicos) no declaran la de su canónico y se listan sin compararse.
- Una pieza entera cuenta como una unidad y las bolsas cortadas van aparte de las piezas (lechugas, reagrupación 20). Una línea sin cantidad compra el menor precio por kilo alrededor del envase habitual; el autor lo confirmó el 8 de diciembre: prefiere el formato familiar al individual cuando supone ahorro (la malla de aguacates frente a la bandeja de dos, el pack de yogures frente al suelto).
- Medido: R1 80,0 %, R2 56,8 %, R4 94,7 % entre los ocho primeros (51,7 % el primero). Las tres listas reales del autor no dejan ningún producto sin encontrar. 2.982 pruebas del backend en verde.

**Lo que falta para darla por cerrada**, un bloque por sesión y en este orden:

1. **Canónicos en hojas creadas: 6.744**, repartidos en 2.023 hojas (954 con un solo canónico). No están revisados uno a uno; de ahí el árbol fragmentado (cinco hojas de lacón, unas 25 de pizza que mezclan fresca y congelada). Es lo que más se nota al navegar y lo que decide qué entra en una línea genérica.
2. **Gemelos entre los canónicos de un solo producto: 15.691.** No se ha buscado si tienen el mismo artículo con otro nombre en otra cadena. Es el bloque que sube R1 y baja R2. La pureza de los canónicos solo está corregida donde un juez la señaló.
3. **A mano, sin subagentes:** hojas que no existen (guantes de esquí y de piel, bolsa de red para lavadora), los casos sueltos sin tocar, las piezas enteras de las que la cadena solo da el peso (trocadero de Mercadona, hoja de roble de Carrefour) y el QA en navegador de las hojas tocadas.
4. R5, R6 y R7 siguen sin medir tras el reagrupado, y falta el camino de entrada de los productos nuevos (1.180 sin emparejar).

Los bloques 1 y 2 necesitan tandas de subagentes: antes de lanzarlas hay que dar al autor el plan y el coste.

**Dónde está el material de trabajo.** No está en el repositorio porque contiene datos de las cadenas: vive en `data/i21-work/units/` del equipo principal del autor (agrupaciones `grouping-NN.json`, informes `regroup-NN.json`, guiones de consulta y `leaves/pendientes-regroup-18.md` con los casos sin tocar, id por id). La base de datos reagrupada también está solo en ese equipo; las copias previas a cada paso, en `data/backups/`.

**Copia ligera del catálogo.** `scripts/catalog_snapshot.py export` guarda en `catalog/catalog-snapshot.json` (unos 13 MB de texto, una entrada por línea) lo que un rastreo no devuelve: el árbol de categorías y, de cada canónico, su nombre, hoja, unidad, cantidad habitual y los productos que agrupa (por cadena y una huella del SKU y del nombre). Con `restore`, la reagrupación y `finish` se reconstruye sobre una base rastreada de nuevo (el README lo explica). Probado el 8 de diciembre en una base de pruebas vaciada de canónicos y de las categorías creadas: los 97.347 productos volvieron a su canónico y a su hoja. El archivo va en el repositorio porque no lleva nada de lo que publica una cadena: el SKU y el nombre de cada producto se guardan como huella (en varias cadenas el SKU es el propio nombre). Hay que exportarlo de nuevo tras cada sesión que cambie el catálogo.
