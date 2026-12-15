# Plan: taxonomía disjunta y catálogo guiado por características (iteración 24)

## Contexto y diagnóstico medido (15-12-2026)

El catálogo ha evolucionado en tres capas sucesivas:

1. **Árbol de hojas (ADR 0015 / 0020):** nació para emparejar productos y resolver listas de texto por hoja. Hoy `category` tiene **8.037 nodos** y **7.965 hojas** bajo 58 familias:
   - **4.686 hojas están vacías** (58,8 % sin ninguna ficha activa).
   - **1.133 hojas** tienen 1 sola ficha; **1.045** tienen entre 2 y 5; solo **1.101** tienen más de 5.
   - Las hojas mezclan ejes ortogonales en todas las familias grandes: `fiambres` (401 hojas), `platos_preparados` (373), `dulces` (361), `carne_fresca` (343), `conservas` (330), `aperitivos` (321), `bolleria` (299), `quesos` (238), `cafe_infusiones` (224), `pan` (196), `galletas` (144), `vino` (143), `pasta` (123).
   - Ejemplos concretos del problema: `queso_gouda` frente a `queso_lonchas` y `queso_de_oveja`; `cafe_molido` frente a `cafe_descafeinado`; `vino_tinto` frente a `vino_tinto_crianza`; e incluso duplicados léxicos heredados (`bagel`/`bagels`, `espagueti`/`espaguetis`, `barquillo`/`barquillos`/`barquillos_banados`, `alimentacion_general_general_*`).
2. **Parche de enlaces entre hojas hermanas (ADR 0030):** `canonical_category_link` guarda **4.646 veredictos** (**1.700 enlaces aceptados**) para que una ficha (p. ej. *Queso gouda en lonchas*) aparezca en dos hojas a la vez.
3. **Características cerradas y navegación por secciones (ADR 0031 y 0035):** el usuario en la web ya no ve las 7.965 hojas, pero por debajo **896 de las 900 características** (`characteristics_es.json`) y **644 de las 726 secciones de navegación** (`sections_es.json`) siguen acopladas a listas de hojas, y el preprocesador de texto, el recomendador y el agente de entrada (`catalog_entry.py`) siguen pivotando sobre `category_id` de hoja.

## Principio de diseño de la I24 (Regla de Ortogonalidad)

No se trata de dejar las 58 familias planas sin subtipos (en `conservas`, *atún*, *mejillones* y *espárragos* son artículos distintos), sino de separar de raíz **qué es el artículo** de **sus características**:

- **Hoja = tipo de artículo mutuamente excluyente** (nivel 3 limpio: `Sección (13) → Familia (58) → Tipo de artículo`). Un producto pertenece exactamente a **un** tipo de artículo, nunca a dos:
  - En `quesos`: `queso` (una sola hoja para todos los quesos), `tabla_de_quesos`, `queso_rebozado`, `preparado_fondue` — en lugar de 238 hojas.
  - En `conservas`: `atun_en_conserva`, `mejillones`, `esparragos`, `aceitunas`, etc. — artículos disjuntos, sin separar por aceite, calibre ni formato.
  - Objetivo global: pasar de **7.965 hojas** a **~300–600 tipos de artículo disjuntos** (>92 % de reducción, **0 hojas vacías** y **0 solapamientos de ejes**).
- **Característica = todo eje que cualifica o cruza artículos** (`presentacion`, `maduracion`, `leche`, `variedad`, `sabor`, `dieta`, `ecologico`, `formato`, `descafeinado`, `crianza`, `calibre`, `fragancia`, `tono`…).
- **Un único modelo de consulta para texto y navegación:** tanto una línea escrita en texto («queso gouda en lonchas», «café descafeinado molido») como un clic en la web producen el mismo contrato estructurado: `(family_id / article_type_id, characteristic_values, brand, diet, quantity)`.

## Metas medibles, sin rebajarlas

1. **Árbol limpio y disjunto:** 0 hojas vacías; reducción de hojas activas de 3.280 (7.965 totales) a ≤650 tipos de artículo mutuamente excluyentes, sin duplicados singular/plural ni ejes cruzados.
2. **Retirada completa de ADR 0030:** `canonical_category_link` queda vacía y retirada; ninguna ficha necesita estar listada en dos hojas hermanas.
3. **Cobertura de características ≥99 %:** toda distinción que antes aportaba una hoja existe como característica cerrada con valores poblados en los productos activos (0 fichas huérfanas de tipo o presentación).
4. **Preprocesador unificado:** la batería de 132 líneas (116 de reglas) mantiene **0 regresiones** y gana precisión en consultas combinadas de ejes (p. ej. «queso de oveja en lonchas», «café descafeinado en cápsulas», «vino tinto crianza»).
5. **Listas reales R1–R4:** 0 líneas vacías y coste comparable igual o inferior a la base actual (`main` a 15-12-2026).
6. **Duplicados entre hojas hermanas a 0:** las fusiones destapadas al unificar hojas hermanas se revisan con el mismo protocolo de auditoría a ciegas (pureza ≥97 %, 0 fusiones falsas).
7. **Navegación (`sections_es.json`) desacoplada:** 0 reglas `name:` y 0 referencias a hojas heredadas; 100 % cobertura de fichas y 0 secciones vacías.
8. **Rendimiento y calidad:** p95 < 250 ms en navegación y filtros, 100 % de tests de backend y web en verde, y QA en navegador (**APROBADO** en móvil y escritorio).

## Alcance por módulos del repositorio

| Capa | Módulos afectados | Cambio en I24 |
|---|---|---|
| **Taxonomía y BD** | `seed/data/taxonomy_es.json`, `seed/loader.py`, `db/migrations/` (0032+) | Tabla de mapeo reversible `category_consolidation` (hoja vieja → tipo nuevo + valores heredados); retirada final de hojas vacías y `canonical_category_link`. |
| **Características** | `seed/data/characteristics_es.json`, `matching/characteristics.py`, `matching/characteristic_rules.py`, `matching/canonical_facets.py`, `matching/canonical_ordinary.py` | Las características se acotan a **familia** o **tipo de artículo limpio** (no a listas de decenas de hojas); relleno garantizado de los valores implícitos que antes solo decía el nombre de la hoja. |
| **Preprocesador y vocabulario** | `preprocessor/rules_es.py`, `preprocessor/lexicon.py`, `preprocessor/preprocessor.py`, `vocabulary/build.py` | Extraer `(tipo_articulo, valores_caracteristica)` en vez de resolver contra 7.965 hojas; eliminar hacks de plural/hojas cruzadas y formas que solo existían por hojas redundantes. |
| **Recomendador y optimizador** | `recommender/candidates.py`, `recommender/catalog.py`, `recommender/service.py`, `optimizer/` | Resolver tanto líneas de texto como líneas de navegación con la misma consulta sobre `(category_id, canonical_product.facets, ordinary, unusual)`, sin `JOIN canonical_category_link`. |
| **Agente de entrada y reagrupación** | `agent/catalog_entry.py`, `agent/catalog_regroup.py`, `agent/characteristic_audit.py` | El agente clasifica en `(tipo_articulo, valores)` y compara contra las fichas del tipo limpio, eliminando de raíz los duplicados entre hojas hermanas. |
| **Navegación y API** | `seed/data/sections_es.json`, `navigation/sections.py`, `navigation/service.py`, `api/canonicals.py`, `api/products.py`, `api/catalog.py` | Secciones definidas solo por `(tipo_articulo, values)`; simplificación de consultas SQL al desaparecer `canonical_category_link`. |
| **BI y snapshot** | `bi/dimensions.py`, `scripts/catalog_snapshot.py` | `dim_category` limpia de 3 niveles reales; nuevo formato de snapshot sin `canonical_category_link` ni hojas muertas. |

## Plan de entregas (enfoque piloto primero, reversible en cada paso)

| Fase | Entrega | Descripción | Depende de | Salida verificable |
|---|---|---|---|---|
| **F0** | **Decisión y contrato** | **Señal de Tiempo 12** (dos fuentes: sesión + Gemini 4 Neon por `agy`) y **ADR 0036** (taxonomía disjunta por tipo de artículo + características, superando ADR 0030). Migración `0032` con tabla de consolidación reversible (`leaf_old → article_type_new + implied_values`) para poder deshacer cualquier familia con una orden. | — | `docs/memoria-prompts/entradas/diciembre.tex` (ST12), `knowledge/decisions/0036-...md`, migración `0032` probada. |
| **F1** | **Piloto vertical (3 familias)** | Validar todo el sistema de extremo a extremo en **3 familias arquetipo**: `quesos` (mono-artículo con 238 hojas cruzadas), `cafe_infusiones` (ejes formato×descafeinado, 224 hojas) y `conservas` (multi-artículo disjunto, 330 hojas). Incluye: propuesta de tipos disjuntos (2 modelos + revisión humana), traspaso de valores implícitos de hoja a `product_characteristic`, consolidación reversible de fichas, unificación de duplicados recién descubiertos entre ex-hermanas, actualización del preprocesador/recomendador/agente de entrada en modo híbrido (compatible con las otras 55 familias), y secciones limpias. | F0 | En las 3 familias: 792 hojas → ~45 tipos disjuntos; 0 enlaces en `canonical_category_link`; batería de 132 líneas y R1–R4 sin regresiones; `catalog_entry` y navegación validados con tests. |
| **F2** | **Migración por lotes (55 familias)** | Aplicar el mismo flujo validado en F1 en **4 lotes de ~14 familias** (Ember propone la tabla `hoja → tipo + valores implícitos`, Savant refuta, revisión humana de cada tabla antes de aplicar; auditoría a ciegas de duplicados que afloren al juntar ex-hermanas). Tras cada lote: batería de reglas + R1–R4 + informe de cobertura 100 % + snapshot. | F1 aprobado | Las 58 familias consolidadas en ≤650 tipos de artículo disjuntos; 0 hojas vacías; pureza ≥97 % en auditoría a ciegas de 58 familias. |
| **F3** | **Motor unificado y retirada de deuda** | Migrar por completo `preprocessor/rules_es.py`, `recommender/candidates.py`, `agent/catalog_entry.py`, `navigation/sections.py` y `sections_es.json` al modelo único (sin fallback legacy); migración `0033` para borrar hojas vacías/obsoletas y retirar `canonical_category_link`; marcar ADR 0030 como `deprecated` (`superseded_by: 0036`); actualizar `dim_category` y `catalog-snapshot.json`. | F2 | `0` referencias a `canonical_category_link` en código; `sections_es.json` sin hojas heredadas; suite completa (backend + web + `ruff` + `tsc`) en verde. |
| **F4** | **QA integral y cierre** | Auditoría a ciegas final de 580 casos (3 modelos), medición p95 en vivo, R1–R4 y batería ampliada con consultas multi-eje, QA en navegador («encontrar, nunca arreglar») en móvil y escritorio, lecciones aprendidas, registro de actividad y publicación en OSF. | F3 | Veredicto **APROBADO** en navegador, p95 < 250 ms, 0 regresiones, merge a `main`. |

## Riesgos y salvaguardas

1. **Pérdida de información implícita en el nombre de una hoja:** antes de mover ninguna ficha de una hoja vieja (p. ej. `queso_lonchas`) a su tipo limpio (`queso`), la migración escribe en `product_characteristic` todos los valores que la hoja implicaba (`presentacion=lonchas`) si el producto no los tenía ya, con `source='leaf_migration'` trazable y reversible.
2. **Regresiones silenciosas en el preprocesador de texto:** las 116 líneas de reglas de `battery_rules.py` más un bloque nuevo de ~30 líneas multi-eje (p. ej. *queso de cabra en lonchas*, *café descafeinado molido*, *atún al natural*) se ejecutan tras **cada familia piloto y cada lote**.
3. **Explosión de falsos positivos al unir ex-hermanas:** al juntar `queso_gouda` y `queso_lonchas` en `queso`, aparecerán gemelos reales que antes no se veían porque vivían en hojas distintas, pero también fichas distintas si alguna característica estaba incompleta. Se aplica estrictamente el protocolo aprendido en I21: primero completar características, luego agrupar por firma completa con `dup_guard` y revisión humana/tres modelos antes de fusionar.
4. **Trabajo incremental sin romper producción:** todo se desarrolla en rama `feat/i24-catalogo-por-caracteristicas` sobre una copia de la BD hasta cerrar F1 y validar que el modo híbrido convive sin fricción; `main` y producción siguen sirviendo I21+I23 estables en todo momento.

## Dónde y ritmo de trabajo

- **Rama:** `feat/i24-catalogo-por-caracteristicas` desde `main`.
- **Decisión de arquitectura:** `knowledge/decisions/0036-disjoint-article-types-and-characteristics.md` + **Señal de Tiempo 12** en `docs/memoria-prompts/entradas/diciembre.tex` (es decisión fundamental: sustituye el árbol de hojas y retira ADR 0030).
- **Ritmo sugerido (sin encadenar fases en un solo día):**
  - **Día 1 (F0):** Señal de Tiempo 12 (contraste con Gemini 4 Neon) + ADR 0036 + migración `0032` reversible.
  - **Días 2–3 (F1):** piloto completo en `quesos`, `cafe_infusiones` y `conservas` + validación con pruebas y navegador.
  - **Días 4–6 (F2):** 4 lotes del resto de familias, 1–2 lotes por jornada con auditoría.
  - **Día 7 (F3 + F4):** retirada de `canonical_category_link` y hojas muertas, simplificación del código y QA final.
