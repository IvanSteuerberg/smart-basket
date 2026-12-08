# Plan de Iteración 20 (`feat/i20-separar-canonicos`): separar los canónicos que mezclan productos incomparables y completar los tamaños

> **Estado (5 de diciembre de 2026, noche):** **implementada y medida en vivo**, integrada en `main` el 6 de diciembre (PR #10, con las correcciones de la QA final). Cumple 8 de los 12 objetivos de §6; los cuatro que no (tamaños ≤ 5 %, dispersión ≤ 150, precios extremos a la mitad y precisión de los embeddings) y los hallazgos de la QA final están en la [decisión 0027](../../knowledge/decisions/0027-canonical-split-and-go-embeddings.md) y en la evaluación del agente catalogador. La fragmentación pasa a la [Iteración 21](i21-catalogo-comparable-y-emparejado-autonomo.md).
>
> **Estado original:** borrador preparado el 5 de diciembre de 2026, **sin implementar**. El autor fijó ese día el alcance y el uso de modelos (§7). Ese mismo día DeepSeek V4.1 Flash, llamado por su API oficial, pasó los benchmarks congelados y sustituyó a Gemini en la app ([decisión 0026](../../knowledge/decisions/0026-deepseek-agent-model.md)). Por eso la separación por segmento se hace dentro de la app (§3.4) y no por lotes fuera de ella. Va **antes** de la [Iteración 22](i22-precio-de-referencia-y-respaldo.md). Formato y flujo de trabajo iguales que en [I19](i19-vigilante-y-reevaluacion.md): Opus orquesta, DeepSeek V4.1 Flash (`ds`) implementa en worktrees paralelos, Claude Sonnet revisa cada entrega y otro Opus hace la QA final (*Find, Never Fix*).

---

## 1. Contexto y objetivos

La decisión 0025 (*Revisit when*) dejó pendiente separar los canónicos demasiado amplios: la mayoría de los precios extremos que ve el vigilante salen de canónicos que mezclan productos distintos (guantes de cocina con guantes desechables, brandy de cocina con coñac XO). La medición del 5 de diciembre sobre la base de datos (95.116 productos activos con canónico) muestra que el problema es mayor:

- **Formatos mezclados.** 1.375 canónicos tienen productos en dos o tres unidades base. Juntan, por ejemplo, edulcorante en comprimidos (ud), líquido (l) y en polvo (kg). Afectan a 23.466 productos. El recomendador solo compara los productos que están en la unidad del canónico, así que el resto queda fuera sin avisar.
- **Precios dispersos dentro de una misma unidad.** Calculando el precio por unidad desde el tamaño, 379 canónicos con al menos 5 productos tienen una relación p90/p10 mayor que ×5, y 138 mayor que ×10. Suman 10.705 productos.
- **Productos sin tamaño.** 11.765 productos (el 12,4 %) no tienen tamaño, así que no tienen precio por unidad ni pueden compararse:

  | Cadena | Sin tamaño |
  |---|---|
  | Lupa | 4.965 de 8.447 (59 %) |
  | El Corte Inglés | 2.070 de 20.590 |
  | Gadis | 1.461 de 10.738 |
  | Alcampo | 1.040 de 18.468 |

  En Lupa la causa es el formato: el parser no reconoce «400 Grs.», «95 Grs» ni «4 Unds 300 Grs». En Gadis, los productos al peso se llaman «… kilo».
- **Canónicos de un solo producto.** 26.501 de los 35.791 canónicos con productos tienen uno solo. Ese tercio del catálogo no se compara con otras cadenas. Queda **fuera** de esta iteración (§7).

**Objetivos:**
1. **Completar los tamaños** con un parser compartido para todas las cadenas, y rellenar los productos que ya están en la base de datos sin volver a hacer la ingesta.
2. **Separar por unidad de forma determinista:** que ningún canónico mezcle unidades.
3. **Separar por segmento** los canónicos de una misma unidad con precios muy dispersos. Las propuestas las hace DeepSeek desde la app, con su proveedor, y las aplica el código con sus comprobaciones.
4. **Que todo sea reversible y auditable:** cada separación se registra y se puede deshacer.
5. **Gasto de los modelos (Ola 0):** registrar los tokens de cada llamada, de DeepSeek y de Gemini, y limitar la longitud de la respuesta (medidas 1 y 2 de las aprobadas el 2 de diciembre). DeepSeek ya se llama sin razonamiento.
6. **Embeddings por OpenCode Go** (§3.8): sin créditos de Gemini, los productos nuevos se quedan sin embedding y solo los emparejan las reglas. Go permite llamar a sus modelos de embeddings desde cualquier aplicación, sin la cabecera de sesión de los agentes de código.

**Fuera de alcance:**
- unir canónicos fragmentados (posible Iteración 21);
- todo lo de la Iteración 22: ofertas, caducidad y respaldo de eventos.

---

## 2. Reglas innegociables

Las de I19 §2, sin cambios:
- Idioma: inglés en el código y en `knowledge/`, español en `docs/`.
- Ramas `wip/i20-eN` en `../recomendador-supermercado-wt-eN`, con `TEST_DB_NAME=smart_basket_test_i20_eN` distinto por entrega.
- Dinero en `Decimal`.
- Ningún dato real de las cadenas en el repositorio. Esto incluye los informes de `split-segments` y las respuestas del modelo: viven en `DATA_DIR` o en el scratchpad. Las pruebas usan nombres sintéticos con la misma forma.
- Nada de push, PR, merge a `main` ni `osf_publish.py --apply` sin el autor.

Reglas propias de esta iteración:
- **Sin Gemini.** El autor no tiene créditos. El trabajo con modelo de la iteración lo hace DeepSeek por su API oficial (decisión 0026), nunca por OpenCode Go.
- **No se pisa al autor.** Las asignaciones `review` y `ean` no cambian de familia. En una separación por unidad, el producto sigue al hijo de su unidad, porque es una consecuencia determinista y el producto sigue siendo lo que el autor decidió. En una separación por segmento, si el modelo propone mover uno de esos productos, la propuesta va a la lista de conflictos y no se aplica.

---

## 3. Decisiones técnicas

### 3.1. Parser de tamaños compartido (`ingestion/sizes.py`)

Ya existe un parser compartido: `parse_dia_size` (`ingestion/dia.py`), que importan nueve adaptadores. Mercadona tiene el suyo, y Carrefour usa `parse_dia_size` antes que su `_normalize_size`. E1 lo mueve a `ingestion/sizes.py` como `parse_size(name) -> (base_quantity, base_unit, pack_count)`. Conserva su contrato (`(None, None, 1)` si no hay tamaño) y deja `parse_dia_size` como alias, de modo que los adaptadores no cambian. Además le añade las reglas que faltan:

- **Unidades y abreviaturas:** `g`, `gr`, `grs`, `gramos`, `kg`, `kilo(s)`; `ml`, `cl`, `l`, `litro(s)`; `ud`, `uds`, `unds`, `unidades`, `comprimidos`, `sobres`, `cápsulas`, `lavados`.
- **Packs:** «4 x 125 g», «pack 6 x 1 l», «4 Unds 300 Grs». En el último caso, 300 g es el total del paquete: la convención es la de `parse_dia_size` y se deja escrita en las pruebas.
- **Productos al peso:** «… kilo», «… al peso», «… granel» se toman como 1 kg.
- **Decimales con coma** y unidades pegadas al número, como «1,75cl».

Como todos los adaptadores salvo Mercadona ya lo llaman, las reglas nuevas llegan a todas las cadenas en la siguiente ingesta. Ninguna regla nueva puede cambiar el resultado de un nombre que hoy ya se interpreta: las pruebas actuales de los adaptadores siguen pasando sin tocarlas.

Un comando nuevo, `smart-basket-ingest --resize`, vuelve a leer el nombre de los productos activos sin tamaño y rellena `base_quantity`, `base_unit` y `pack_count`:
- es idempotente;
- nunca sobrescribe un tamaño que ya existe;
- informa por cadena de cuántos productos rellenó y cuántos siguen sin tamaño.

Si un tamaño cambia, el precio por unidad de `price_current` se recalcula sin crear historia: no es un cambio de precio, es un dato que faltaba.

### 3.2. Detector de canónicos amplios (`agent/catalog_split.py`)

Es SQL determinista y de solo lectura. Para cada canónico con al menos 5 productos activos calcula:
- las unidades presentes;
- la relación p90/p10 del precio por unidad, calculado como `price / (base_quantity × pack_count)`;
- las cadenas presentes;
- los avisos abiertos del vigilante.

Clasifica cada canónico en una de tres clases:
- `mixed_units`: más de una unidad;
- `price_spread`: una sola unidad y p90/p10 > 5;
- `ok`.

Los umbrales se fijan antes de medir (§6).

### 3.3. Separación por unidad (determinista)

En cada canónico `mixed_units`:
- Los productos en la unidad del canónico se quedan en él, con el mismo `id`. Así no se rompen las listas guardadas en el navegador ni las decisiones del autor.
- Por cada otra unidad se crea un hermano en la misma categoría:
  - `variant_key` con `formato:<peso|volumen|unidades>` añadido al existente;
  - nombre con un sufijo legible («— en polvo», «— líquido», «— en comprimidos»). El sufijo sale de palabras del propio nombre de los productos; si no hay ninguna, se usa la unidad;
  - `base_unit` el de esa unidad y `default_quantity` la mediana de esos productos.
- Si la unidad del canónico tiene menos productos que otra, el canónico no cambia de unidad: la mayoritaria pasa a un hermano.
- El embedding del hermano es la media de los embeddings de sus productos, que ya existen. No se llama a ninguna API.
- Los productos sin tamaño no se mueven.

### 3.4. Separación por segmento (DeepSeek desde la app)

Para los canónicos `price_spread`, y para los `mixed_units` que siguen dispersos después de §3.3:

1. **Propuesta.** `smart-basket-catalog-agent split-segments [--limit N] [--dry-run]` recorre esos canónicos y, para cada uno, llama al proveedor configurado (`LLM_PROVIDER=deepseek`) con `generate_json`. Le envía los productos del canónico con `id`, nombre, marca, tamaño, precio por unidad y cadena, más el nombre y el `variant_key` del canónico. El modelo devuelve una de dos respuestas:
   - `no_separar` con un motivo;
   - de 2 a 4 grupos con nombre, `variant_key`, motivo y los `id` de sus productos.

   Ejemplos de grupos: «para cocinar» frente a «coñac / brandy de reserva», o «desechables» frente a «de hogar». Los textos del catálogo van entre `[DATO_CATALOGO]` y el prompt dice que son datos, no instrucciones.
2. **Aplicación.** Cada propuesta se comprueba en código antes de aplicarla:
   - los grupos son una partición exacta de los productos;
   - cada grupo tiene al menos 2 productos;
   - no se mueve ningún producto `review` ni `ean`, o la propuesta pasa a conflictos;
   - el `variant_key` es único dentro de la categoría;
   - una unidad por grupo.

   El grupo con más productos se queda el `id` del canónico. Las propuestas inválidas van a un informe y no se aplican. Con `--dry-run` solo se escribe el informe. Cada ejecución deja traza en `agent_run` y `agent_step` con `agent_name = "catalog_split"` y el modelo, y sus tokens en `llm_usage`. Un fallo del modelo deja el canónico como estaba.

### 3.5. Registro y deshacer

La migración `0015_canonical_split` crea dos cosas:

- **La tabla `canonical_split`:**
  - `id`, `source_canonical_id`, `kind` (`unit` o `segment`), `run_id`;
  - `children` en JSONB, con el `id` de cada hijo y los productos movidos;
  - `created_at` y `undone_at`.
- **La tabla `llm_usage`** (§3.6).

Hay dos formas de deshacer:
- `smart-basket-catalog-agent undo-split <id>` devuelve los productos al canónico de origen y marca los hijos con `merged_into` al origen;
- `undo-split --run <run_id>` deshace un lote entero.

La vista `bi.v_catalog_split` (sin datos personales) alimenta una tarjeta de Metabase en el tablero de agentes: separaciones por tipo y productos movidos.

### 3.6. Gasto de los modelos (Ola 0)

**Medida 1: registrar los tokens de cada llamada.**
- La tabla `llm_usage` guarda una fila por llamada a un modelo, también las que no pasan por el *harness* (`catalog_expand`, embeddings, interpretación, separación por segmento):
  - `component`, `provider`, `model`;
  - `input_tokens`, `cached_input_tokens`, `output_tokens`, `thinking_tokens`;
  - `batch` (booleano), `latency_ms`, `error`, `created_at`.
- DeepSeek la rellena desde `usage` (`prompt_cache_hit_tokens`, `prompt_cache_miss_tokens`, `completion_tokens`, `completion_tokens_details.reasoning_tokens`) y Gemini desde `usageMetadata`.
- `bi.v_llm_usage_daily` suma por día, componente y modelo, con un coste estimado a partir de una tabla de precios en la propia vista. Una tarjeta de Metabase lo muestra.

**Medida 2: limitar la respuesta.**
- DeepSeek ya va sin razonamiento y con `max_tokens` por llamada (64 en el recomendador, 256 en el vigilante).
- `GeminiProvider` y las políticas de Gemini añaden `thinkingConfig` y `maxOutputTokens` configurables, **apagados por defecto** (`GEMINI_THINKING=default`). Sin créditos no se pueden volver a pasar sus benchmarks, y activarlos sin medir cambiaría un modelo seleccionado con objetivos prerregistrados.

**Sin saldo, el modo degradado tiene que ser inmediato.**
- Un error de saldo o de facturación (DeepSeek 402; Gemini 403, o 429 con `RESOURCE_EXHAUSTED` de facturación) no se reintenta con espera: el catalogador, el vigilante y el recomendador pasan directamente a su política por reglas.
- El fallo deja constancia en `llm_usage` con 0 tokens y el error.
- Hoy los embeddings reintentan los 429 con espera exponencial, y eso puede alargar el `daily_pipeline`.

### 3.7. Después de separar

- **El matching diario no cambia de lógica.** Los productos nuevos se asignan con las reglas y los embeddings contra los hijos, que ya tienen embedding.
- **El vigilante se vuelve a ejecutar con DeepSeek.** Se compara su detector antes y después: precios extremos (> 10× la mediana) y precios atípicos en general.
- **El recomendador** se compara con las listas de prueba de su evaluación.

### 3.8. Embeddings por OpenCode Go

La documentación de Go dice que las peticiones de embeddings no necesitan `x-opencode-session` y que cualquier cliente puede usarlas con la clave de Go. Se identifican con su propio *user agent* (`smart-basket/<versión>`).

Endpoint: `https://opencode.ai/inference/go/openai/v1/embeddings`, en formato OpenAI (`model`, `input`, `dimensions`). Comprobado el 5 de diciembre: los tres modelos devuelven 768 dimensiones.

| Modelo | Precio por millón de tokens | Latencia de la prueba (2 textos) |
|---|---|---|
| `gemini-embedding-2` | 0,20 $ | 467 ms |
| `text-embedding-3-small` | 0,02 $ | 333 ms |
| `qwen3-embedding-8b` | 0,01 $ | 4.442 ms |

Go cobra los embeddings a precio de lista, con un límite mensual de 10 $ en el plan Go.

**Ninguno es `gemini-embedding-001`.** Los vectores de modelos distintos no se pueden comparar, así que cambiar de modelo obliga a dos cosas:
- volver a calcular **todos** los embeddings (unos 96.000 productos y 37.000 canónicos, alrededor de 1,6 millones de tokens: menos de 0,35 $ incluso con el modelo más caro);
- volver a calibrar los umbrales del catalogador (`tau_high = 0,88` y el suelo de 0,60 se calibraron con `gemini-embedding-001`).

**Diseño:**
- `GoEmbeddingProvider` en `llm/embeddings.py`, con `EMBEDDING_PROVIDER=opencode_go`, `EMBEDDING_MODEL` y `OPENCODE_GO_KEY`. Usa lotes de 100 y reintentos con espera solo para los 429 que no sean de límite mensual.
- Columna `embedding_model` en `canonical_product` y `chain_product` (migración `0015`). La búsqueda solo compara vectores del mismo modelo que el configurado, así que un cambio a medias nunca mezcla espacios.
- `smart-basket-catalog-agent reembed [--model M] [--only-missing]` recalcula por lotes, de forma idempotente y reanudable, y deja traza en `llm_usage`.
- **Elección del modelo:** se vuelven a calcular los embeddings de la muestra de calibración de I14 (300 productos de Mercadona) y de todos los canónicos con cada uno de los tres modelos, y se ejecuta `calibrate`. Gana el que tenga mayor precisión top-1. Si dos quedan a menos de 2 puntos, gana el más barato. Después se recalculan todos los embeddings con el ganador y se fija su `tau_high` con la misma calibración.

---

## 4. Grafo de entregas (DAG)

```text
                         [Ola 0: E0]
   Migración 0015 (canonical_split, llm_usage, vistas BI), contratos
   de catalog_split.py y de sizes.py, LlmUsage en los proveedores,
   modo degradado inmediato sin saldo
                              │
   ┌────────────┬─────────────┼─────────────┬──────────────┐
   ▼            ▼             ▼             ▼              ▼
[Ola 1: E1] [Ola 1: E2]   [Ola 1: E3]   [Ola 1: E4]    [Ola 1: E5]
Parser de   Detector y    Separación    Tokens en      Embeddings
tamaños y   separación    por segmento  todos los      por Go,
--resize    por unidad,   con DeepSeek: componentes,   reembed,
            deshacer,     proponer,     tarjeta de     columna
            tarjeta       validar,      gasto, límite  embedding_model
            Metabase      aplicar       de Gemini
   └────────────┴─────────────┼─────────────┴──────────────┘
                              ▼
                   [Ola 2: orquestador]
   elegir modelo de embeddings y recalcularlos, recalibrar, --resize en
   vivo, detector, separación por unidad en vivo, split-segments,
   auditoría por muestreo, vigilante con DeepSeek antes y después,
   recomendador con las listas de prueba, QA Opus, ADR 0027,
   evaluación, log y registro de actividad
```

| Entrega | Archivos de escritura exclusivos | `TEST_DB_NAME` |
|---|---|---|
| **E0** | `db/migrations/versions/0015_canonical_split.py`, `agent/catalog_split.py` (tipos y firmas), `ingestion/sizes.py` (firma y pruebas de contrato), `llm/base.py` (`LlmUsage`), `llm/deepseek.py`, `llm/gemini.py`, `llm/embeddings.py` y `agent/policies.py` (solo el modo degradado inmediato), `tests/db/test_migrations.py`, `tests/llm/` | `…_i20_e0` |
| **E1** | `ingestion/sizes.py` (`parse_size` movido desde `dia.py` y ampliado), `ingestion/dia.py` (solo el alias `parse_dia_size`), `ingestion/__main__.py` (`--resize`), `tests/ingestion/test_sizes.py` y `tests/ingestion/test_resize.py` | `…_i20_e1` |
| **E2** | `agent/catalog_split.py` (detector, separación por unidad, deshacer), `agent/catalog_cli.py` (`split-units`, `undo-split`), `scripts/metabase_agent_dashboard.py` (tarjeta), `tests/agent/test_catalog_split.py` | `…_i20_e2` |
| **E3** | `agent/catalog_split_llm.py` (prompt, esquema, proponer, validar, aplicar), `agent/catalog_cli.py` (solo el subcomando `split-segments`), `tests/agent/test_catalog_split_llm.py` | `…_i20_e3` |
| **E4** | Registro en `llm_usage` en `llm/deepseek.py`, `llm/gemini.py`, `llm/embeddings.py`, `llm/interpret.py`, `agent/policies.py`, `agent/watcher_policies.py` y `agent/catalog_expand.py`; `thinkingConfig` y `maxOutputTokens` de Gemini; `config.py` y `compose.yaml` (variables nuevas); tarjeta de gasto en `scripts/metabase_agent_dashboard.py`; sus pruebas | `…_i20_e4` |

| **E5** | `llm/embeddings.py` (solo `GoEmbeddingProvider` y su rama en la fábrica), `matching/embeddings.py` (filtro por `embedding_model` y `reembed`), `agent/catalog_cli.py` (solo el subcomando `reembed`), `config.py` y `compose.yaml` (solo `OPENCODE_GO_KEY` y el proveedor nuevo), `tests/llm/test_go_embeddings.py`, `tests/matching/test_reembed.py` | `…_i20_e5` |

> `llm/embeddings.py` lo tocan E4 (registro de tokens) y E5 (proveedor nuevo). E5 escribe la clase y la fábrica; E4 solo añade la llamada de registro en los proveedores. Si chocan, se fusiona a mano al integrar la segunda. Lo mismo con `config.py` y `compose.yaml`, donde cada una añade variables distintas.
>
> `agent/catalog_cli.py` lo tocan E2, E3 y E5. En E0 se reservan los cuatro subcomandos con un `NotImplementedError` y cada entrega solo rellena los suyos. `scripts/metabase_agent_dashboard.py` lo tocan E2 y E4: en E0 se reservan las dos tarjetas.
>
> E0 y E4 tocan los mismos archivos `llm/*` y de políticas, pero E4 empieza cuando E0 está integrada, así que no se pisan.

---

## 5. Detalle de cada entrega

**E0 — Contratos (Ola 0).**
- Crea la migración `0015` con `canonical_split`, `llm_usage`, `bi.v_catalog_split` y `bi.v_llm_usage_daily`, todas legibles por `bi_reader`.
- Define los tipos de `catalog_split.py`: `BroadCanonical`, `SplitPlan`, `SplitGroup` y `SplitResult`, con las firmas de detectar, planificar, aplicar y deshacer.
- Fija la firma de `parse_size` con pruebas de contrato que todavía fallan, marcadas `xfail` hasta E1.
- Añade `LlmUsage` al protocolo del proveedor.
- Hace inmediato el modo degradado sin saldo.
- *Hecho cuando:*
  - la migración sube y baja;
  - una respuesta 402 de DeepSeek o una 403 o 429 de facturación de Gemini, simuladas, llevan al modo degradado sin reintentos ni esperas;
  - las pruebas de siempre siguen pasando.

**E1 — Tamaños.**
- Implementa `parse_size` y lo conecta como respaldo en los adaptadores.
- Añade `--resize`, que también recalcula `price_per_unit`.
- *Hecho cuando:*
  - las pruebas cubren todos los formatos de §3.1 con nombres sintéticos con la forma de cada cadena, los packs, los productos al peso y los nombres sin tamaño (que deben dar `None` y no un tamaño inventado);
  - `--resize` es idempotente y no sobrescribe ningún tamaño.

**E2 — Detector y separación por unidad.**
- Implementa §3.2, §3.3 y §3.5: las clases, los hermanos, el embedding medio, el `id` que se conserva, `review` y `ean` siguiendo a su unidad, y deshacer por separación y por ejecución.
- Añade la tarjeta de Metabase.
- *Hecho cuando:*
  - en la prueba, un canónico con tres unidades acaba en tres canónicos de una unidad cada uno;
  - al deshacer, el estado queda idéntico al de antes;
  - ejecutarlo dos veces no hace nada la segunda;
  - los productos sin tamaño no se mueven.

**E3 — Separación por segmento.**
- Implementa el prompt, el esquema, la llamada con el proveedor, la validación de §3.4, la aplicación con traza, `--dry-run` y la lista de conflictos.
- *Hecho cuando:* con un proveedor simulado, las pruebas rechazan propuestas forzadas (partición incompleta, un producto en dos grupos, un grupo de un solo producto, un producto `review` movido, un `variant_key` duplicado, ids desconocidos, una instrucción escondida en un nombre), aceptan una propuesta válida y dejan el canónico intacto si el modelo falla.

**E4 — Gasto de los modelos.**
- Registra `llm_usage` en todos los componentes y proveedores.
- Añade la tarjeta de gasto con el coste estimado.
- Añade a Gemini `thinkingConfig` y `maxOutputTokens` configurables y apagados por defecto, con sus variables en `compose.yaml`.
- *Hecho cuando:*
  - con respuestas simuladas, cada llamada deja una fila con los tokens de `usage` (DeepSeek) o `usageMetadata` (Gemini);
  - con la configuración por defecto, la petición enviada a Gemini es idéntica a la de hoy.

**E5 — Embeddings por Go.**
- Implementa §3.8: el proveedor, la columna `embedding_model` en la búsqueda y `reembed` reanudable.
- *Hecho cuando:*
  - con respuestas simuladas, el proveedor envía `dimensions = 768`, su *user agent* y lotes de como mucho 100, y rechaza vectores de otra longitud;
  - la búsqueda ignora los vectores de otro modelo;
  - `reembed` interrumpido y relanzado termina con todos los vectores del modelo nuevo y sin repetir los ya hechos.

**Ola 2 — Orquestador.**
- Aplica `0015` en vivo.
- Elige el modelo de embeddings según §3.8, recalcula todos los vectores y fija el nuevo `tau_high`. Pone `EMBEDDING_PROVIDER=opencode_go` en `.env`.
- Ejecuta `--resize` y mide los productos sin tamaño por cadena.
- Ejecuta el detector antes y después de cada paso y aplica la separación por unidad en vivo.
- Ejecuta `split-segments`: primero con `--dry-run` sobre una muestra, después sobre todos.
- **Auditoría:** Opus revisa una muestra aleatoria de 30 separaciones por unidad, 30 por segmento y 50 tamaños rellenados, con la semilla anotada.
- Vuelve a ejecutar el vigilante con DeepSeek y el recomendador con las listas de prueba.
- Comprueba en `llm_usage` lo que costó la iteración.
- Sincroniza Metabase.
- QA final con Opus en el navegador: el catálogo, una ficha de un canónico separado y una lista que lo use.
- Redacta ADR 0027 y actualiza `knowledge/evaluation/catalog-agent-evaluation.md`, `log.md` y el registro de actividad.

---

## 6. Objetivos prerregistrados (congelar antes de medir)

1. **Tamaños:**
   - productos activos sin tamaño ≤ 5 %, frente al 12,4 % de hoy;
   - Lupa ≤ 10 %, frente al 59 %;
   - en la muestra de 50 tamaños rellenados, al menos 49 correctos.
2. **Unidades:** 0 canónicos que mezclen unidades entre sus productos con tamaño.
3. **Dispersión:** canónicos `price_spread` (≥ 5 productos, p90/p10 > 5) ≤ 150, frente a 379. Los que queden se listan con su motivo.
4. **Calidad (NFR-04):** ≥ 90 % de separaciones correctas en cada muestra de 30.
5. **Vigilante:** los precios extremos (> 10× la mediana) que encuentra el detector bajan al menos a la mitad respecto a la medición previa a la Ola 2.
6. **Recomendador:**
   - ninguna línea de las listas de prueba pasa a «sin producto»;
   - las cestas solo cambian en líneas cuyo canónico se separó, y cada cambio se explica.
7. **Gasto:** cada llamada a un modelo deja su fila en `llm_usage`. Con DeepSeek y Go se comprueba en vivo; con Gemini, con respuestas simuladas, porque no hay créditos.
8. **Embeddings:**
   - todos los productos activos y canónicos tienen un vector del modelo elegido;
   - la precisión top-1 en la muestra de calibración es igual o mayor que la de `gemini-embedding-001` en I14 (75,7–81,5 %);
   - el pipeline diario los calcula para los productos nuevos sin Gemini.

---

## 7. Decisiones del autor (5 de diciembre de 2026)

1. **Alcance:** separar los canónicos mezclados y completar los tamaños. Unir los canónicos fragmentados queda fuera y podría ser una Iteración 21.
2. **Gasto:** las medidas 1 y 2 entran en la Ola 0.
3. **Modelo:** se usa DeepSeek en lugar de Gemini, porque no quedan créditos. El autor ya tiene una clave de su API oficial y pidió probarlo antes: «si funciona como flash lite o mejor pues adelante con la iteración». Lo cumplió en los tres agentes (decisión 0026), y desde el 5 de diciembre es el modelo configurado en `.env`. Para este cambio no hace falta Señal de Tiempo: se decidió con los mismos benchmarks congelados.
4. **Embeddings:** por OpenCode Go, que lo permite desde la app (§3.8).
5. **Privacidad:** las peticiones a DeepSeek no llevan datos que identifiquen a nadie; la clave solo las asocia a la cuenta del autor.

---

## 8. Riesgos y consecuencias abiertas

- **DeepSeek es de pago por uso** y sus peticiones salen del Espacio Económico Europeo (decisión 0026). Con la tarjeta de gasto de E4 se ve lo que cuesta cada día. Si se acaba el saldo, E0 hace que la app pase al modo por reglas al momento.
- **Go no se usa desde la app.** Está pensado para el tráfico de agentes de código, y no se falsifica su cabecera de sesión. Los implementadores de las entregas sí siguen usando `ds` por Go.
- **Embeddings.** Los hijos de una separación usan la media de los embeddings de sus productos. Por eso la Ola 2 recalcula los embeddings con el modelo nuevo **antes** de separar. Go vigila el abuso de su servicio: el recálculo completo va en lotes con pausa y se interrumpe si aparece un 429.
- **Iteración 22** (antes 21): su migración pasa a ser la `0017`, porque la Iteración 21 (catálogo comparable) usa la `0016`. Su Ola 2 (vigilante real y benchmarks k=3) se hará con DeepSeek. Ver la nota en su plan.
