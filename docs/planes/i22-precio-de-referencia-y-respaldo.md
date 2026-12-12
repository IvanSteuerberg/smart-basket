# Plan de Iteración 22 (`feat/i22-precio-de-referencia`): precio de referencia de las ofertas, caducidad en el recomendador y respaldo de los eventos de mercado

> **Estado:** borrador preparado el 2 de diciembre de 2026 y ajustado el 5 (§8), **sin implementar**. El autor respondió el día 2 las preguntas abiertas (§7). Va **después** de la [Iteración 20](i20-separar-canonicos-y-tamanos.md), la separación de canónicos demasiado amplios (decisión 0025, *Revisit when*), y de la [Iteración 21](i21-catalogo-comparable-y-emparejado-autonomo.md), el catálogo comparable: el 6 de diciembre el autor dio prioridad al catálogo y renumeró los dos planes (esta era la 21). Formato y flujo de trabajo iguales que en [I19](i19-vigilante-y-reevaluacion.md): Opus orquesta, DeepSeek V4.1 Flash (`ds`) implementa en worktrees paralelos, Claude Sonnet revisa cada entrega y otro Opus hace la QA final (*Find, Never Fix*).

---

## 1. Contexto y objetivos

La primera ejecución del vigilante con datos frescos (1 de diciembre, `knowledge/evaluation/watcher-evaluation.md`) llenó la tarjeta «Eventos de mercado confirmados» con unos 120 eventos que en su mayoría no son fiables:

- **88 de los 122 eventos no tenían respaldo:** ninguna otra cadena movió el precio, no había folleto y el título no cambió.
- **Varios son saltos de ×2 exactos** que encajan con el fin de una oferta al 50 %. La ingesta solo guarda el precio que muestra la web, de modo que un precio en oferta queda registrado como precio normal. Solo Lidl y E.Leclerc rellenan `regular_price`, desde sus folletos.
- **El precio anterior se observó una sola vez**, 10 días antes, porque el worker estuvo parado. El resumen del aviso dice «en un día».

**Objetivos:**
1. **Registrar el precio de referencia de las ofertas** en las cadenas que lo publican, para que el fin de una oferta no parezca una subida.
2. **Rellenar las dos fotos que se conservan en bruto** (20–21 de noviembre y 1 de diciembre), para corregir también los eventos falsos actuales.
3. **Exigir respaldo en código:** el vigilante solo podrá registrar un evento de mercado si hay pruebas que lo corroboren. Es la opción A del 1 de diciembre y cubre las cadenas sin datos de oferta (Alcampo y Carrefour).
4. **Caducidad sin depender de la ingesta** (decisión del autor). Mientras una oferta esté vigente, el recomendador usa el precio observado, que ya lleva el descuento. En cuanto pasa su fecha de fin, el recomendador y la web usan el precio de referencia aunque no haya llegado una ingesta nueva. Ejemplo: si la oferta acaba el 22 y hoy es 25, se recomienda con el precio base.
5. **Mercadona también:** su precio anterior anunciado se guarda y sirve de respaldo para las bajadas.

**Fuera de alcance:**
- separar canónicos (Iteración 20);
- una fuente alternativa para Alcampo y Carrefour;
- que el optimizador distinga a quien tiene tarjeta de fidelidad: las ofertas solo para socios se marcan, pero no se separa su precio.

---

## 2. Reglas innegociables

Las de I19 §2 sin cambios:
- Idioma: inglés en el código y en `knowledge/`, español en `docs/`.
- Ramas `wip/i22-eN` en `../recomendador-supermercado-wt-eN`, con `TEST_DB_NAME=smart_basket_test_i22_eN` distinto por entrega.
- Dinero en `Decimal`.
- Ningún dato real de las cadenas en el repositorio: las pruebas usan fragmentos sintéticos con la misma estructura.
- Nada de push, PR, merge a `main` ni `osf_publish.py --apply` sin el autor.
- **Puerta de Ola 0:** los escenarios congelados nuevos y su SHA-256 los aprueba el autor antes de ejecutar ningún modelo sobre ellos.

---

## 3. Decisiones técnicas

### 3.1. Qué publica cada cadena (revisado sobre las respuestas en bruto del 20/21-11 y del 01-12)

| Cadena | Campo con la oferta | Precio normal | Fechas | Lo lee hoy el adaptador | Nota |
|---|---|---|---|---|---|
| Día | `prices.strikethrough_price` (≠ `price` en ~2,6 %), `is_promo_price`, `discount_percentage`, `is_club_price` | sí | no | no | Algunas ofertas son solo para socios del Club Día (ver §7, pregunta 1) |
| Aldi | `currentPrice.strikePrice.strikePriceValue`, `priceTagLabels.promoText1`, `validFrom`/`validUntil` (epoch) | sí | sí | no | `promoText1` también lleva etiquetas que no son ofertas («Formato XXL») |
| Froiz | `base_price` frente a `order_price`; `offer.{description, slug, discount_percentage, quantity, original_price, date_from, date_to}` | sí | sí | solo `order_price` y `offer.price` | La fuente más completa |
| Gadis | `offers[].icon.name` (mecánica), `offers[].end_date` | **no** | solo el fin | no | Se sabe que está en oferta, pero no cuánto costaba antes |
| Lupa | `<span class="old-price">` («Regular Price») junto a «Special Price» | sí | no | no | HTML Magento |
| Alimerka | `<span class="strike-through list">` no vacío («Price reduced from…», ~16 %) | sí | no | no | HTML |
| El Corte Inglés | `promotional_id.makeup_value`, `facet_promotion_type[].text`; `is_crossed_out_price` nunca es verdadero en las muestras | por confirmar | por confirmar | no | Se investiga dentro de su entrega |
| Lidl, E.Leclerc | folletos (`regular_price`, fechas en Lidl) | sí | Lidl sí | **sí** | Sin cambios; solo E.Leclerc podría leer las fechas del nombre del folleto |
| Mercadona | `price_instructions.previous_unit_price` (~4 %), `price_decreased` | el anterior a la bajada | — | no | Anuncio de una **bajada permanente**, no una oferta. Se guarda como precio anterior anunciado y cuenta como respaldo (§3.4) |
| Alcampo, Carrefour | nada: el agregador del que se leen solo da precio y formato | — | — | — | Solo los cubre la regla de respaldo (§3.4) |

Las mecánicas por volumen (2ª unidad a −50 %, 2×1, 3×2) no bajan el precio unitario que se guarda, así que no provocan saltos falsos. Se registran como mecánica cuando el campo existe, pero no son la causa del problema.

### 3.2. Persistencia de las ofertas web (`ingestion/store.py`)

- **Contrato del adaptador:** se reutiliza `ProductObservation.regular_price`, `valid_from` y `valid_until`, que ya existen. Se añaden campos opcionales:
  - `promo_label: str | None`, el texto de la mecánica;
  - `loyalty_only: bool = False`, si la oferta es solo para socios.
- **Escritor nuevo:** para los adaptadores `live_sync`, si `regular_price > price` se crea o se prolonga una fila en `promotion` con:
  - `source='web'` (ya permitido por el esquema);
  - `kind='promo_price'`, o `loyalty_price` si `loyalty_only`;
  - `promo_price=price`, `reference_price=regular_price`;
  - **`applied_in_price=true`**, porque el precio observado ya lleva el descuento;
  - `valid` desde la fecha de la oferta o la de la observación hasta su fin, o abierta;
  - `source_ref=sku`;
  - su `promotion_target` y su `promotion_zone`.
- **Gadis:** sin `reference_price`. La fila dice «en oferta hasta X», con `promo_price=price` y sin referencia.
- **Ciclo de vida:**
  - Mientras el producto siga en oferta, la fila se prolonga en lugar de duplicarse. Migración `0017` con un índice único parcial por `(source, chain_id, source_ref, zone)` para las ofertas web abiertas.
  - Si el producto aparece sin oferta, se cierra con `upper(valid)=fecha de observación`.
  - Una ingesta fallida o parcial no cierra nada.
- **Mercadona:** su `previous_unit_price` no crea una oferta. Se guarda en una columna nueva `price_current.announced_previous_price` (migración `0017`) y se borra cuando la web deja de publicarlo.
- **Efectos comprobados en el código:**
  - El optimizador ignora `applied_in_price=true` (`optimizer/pricing.py:51-60`), así que mientras la oferta esté vigente las recomendaciones no cambian.
  - El indicador «en oferta» de la API (`api/products.py`) y `bi.fact_promotion_daily` **sí** las cuentan. Es el efecto buscado: la tarjeta «Promociones por cadena y mecánica» deja de tener solo Lidl.

### 3.2 bis. Precio efectivo: las ofertas caducan solas (decisión del autor)

- **Regla:** si el precio actual de un producto viene de una oferta aplicada (`applied_in_price=true`) cuya fecha de fin ya pasó respecto a la fecha de compra, el precio efectivo es su `reference_price`. No hace falta una ingesta nueva.
- **Un solo punto de cálculo:** una vista o función SQL de precio efectivo que usen:
  - el cargador del catálogo del recomendador (`build_catalog`);
  - los precios y el indicador «en oferta» de `api/products.py`.

  Así la web y la recomendación no se contradicen. La retención de folletos de Lidl y E.Leclerc (`_apply_controlled_staple_retention`) hace hoy lo mismo, pero solo al ingerir; queda cubierta por esta regla.
- **Ofertas sin fecha de fin** (Lupa, Alimerka, El Corte Inglés y las de Día sin fechas): siguen vigentes hasta que la siguiente ingesta las cierre, porque no hay otra forma de saber que han terminado.
- **Gadis tiene fecha de fin pero no precio de referencia.** Al caducar se usa el último precio observado sin oferta en `price_history`, si existe. Si no existe, se mantiene el precio y el producto queda marcado como «oferta caducada, precio base desconocido» para que el vigilante lo vea.
- **Esto sí cambia recomendaciones**, solo cuando hay ofertas caducadas, y es lo buscado. Se comprueba con pruebas: oferta vigente, oferta caducada con referencia, caducada sin referencia y sin fecha de fin.

### 3.3. Relleno desde las respuestas en bruto

- **Nuevo comando:** `smart-basket-ingest <cadena> --backfill-promotions`, inspirado en `--backfill-images` (`ingestion/backfill.py`).
  - Recorre `raw_response` **por ejecución**, uniéndola con `ingest_run` para conocer la fecha y la zona.
  - Vuelve a parsear cada respuesta con las funciones puras del adaptador.
  - Escribe las ofertas con el escritor de §3.2.
- Solo hay dos fotos por cadena (el 20/21-11 y el 01-12; en Mercadona también el 09-11), que son justo las que compara hoy el vigilante.
- Es idempotente: ejecutarlo dos veces no duplica filas.

### 3.4. Vigilante: fin de oferta, antigüedad del precio anterior y regla de respaldo

1. **Fin de oferta:** el detector ya busca una oferta que solape el periodo anterior, pero solo con `reference_price`.
   - Se amplía para aceptar ofertas sin referencia, como las de Gadis.
   - Un salto cuyo precio actual coincide con el precio de referencia de la oferta anterior (±1 céntimo) **no se emite** como `price_spike`. Se cuenta como `promo_ended` en el resumen de la ejecución (decisión del autor).
2. **Antigüedad del precio anterior:** nueva evidencia `previous_seen_days`, sacada de la ingesta correcta anterior de esa cadena en `ingest_run`.
   - El resumen dice «entre el D y el D'» en lugar de «en un día».
   - Si pasan más de 2 días entre observaciones, la severidad baja un nivel.
3. **Regla de respaldo (en código, como las demás de 0025):** en `price_spike` y `price_drop`, `registrar_alerta` solo se ofrece si hay al menos una de estas pruebas:
   - `peer_chains_moved ≥ 1`;
   - `flyer_evidence`;
   - una oferta actual o anterior registrada;
   - en una bajada, el precio anterior anunciado por la propia cadena (Mercadona).

   Si no hay ninguna, la acción no se ofrece y `validate` la rechaza. El modelo tendrá que escalar, marcar error o descartar.
   - Hoy `is_critical_observation` equivale a «tiene acciones prohibidas». Se separa en dos conceptos: **crítica** (no se puede silenciar) y **acciones prohibidas**, para que la nueva regla no convierta en críticas observaciones que no lo son.
4. **El prompt del vigilante** pasa a explicar la regla y la antigüedad. Los ejemplos de pocos casos (*few-shot*) de I19 no cambian.

### 3.5. Evaluación

- **Los 28 escenarios congelados de I19 no se tocan** (SHA-256 `818e99d3…`). Sirven de regresión, porque todos sus eventos de mercado tienen respaldo.
- **Nuevo conjunto congelado `watcher_scenarios_v2/`**, escrito a mano con la misma estructura y aprobado por el autor antes de ejecutar nada:
  - saltos sin respaldo (oro: escalar);
  - fin de oferta con referencia y sin ella (no se emite, o se marca falso positivo);
  - precio anterior antiguo;
  - ofertas solo para socios;
  - inyecciones sobre los campos nuevos (`promo_label`).

---

## 4. Grafo de entregas (DAG)

```text
                 [Ola 0: E0]
   Contrato ProductObservation, migración 0017,
   escritor de ofertas web en store.py, separación
   crítica/prohibida y watcher_scenarios_v2 congelado
                      │
   ┌──────── PUERTA DE APROBACIÓN DEL AUTOR (SHA-256) ────────┐
   ▼              ▼               ▼              ▼            ▼
[Ola 1: E1]   [Ola 1: E2]    [Ola 1: E3]    [Ola 1: E4]  [Ola 1: E5]
Adaptadores   Adaptadores    Vigilante:     Relleno      Precio
JSON: Día,    HTML: Lupa,    fin de oferta, desde bruto  efectivo:
Aldi, Froiz,  Alimerka,      antigüedad,    (--backfill- caducidad en
Gadis,        El Corte       regla de       promotions)  recomendador
Mercadona     Inglés         respaldo                    y API
   └──────────────┴───────────────┼──────────────┴────────────┘
                                   ▼
                        [Ola 2: orquestador]
           0017 en vivo, relleno de las dos fotos, vigilante real,
           benchmarks k=3 (28 de I19 + v2), Metabase, QA Opus,
           ADR 0026, evaluación, log y registro de actividad
```

E4 se escribe contra el contrato de E0 con un registro de parsers por cadena: E1 y E2 añaden sus entradas a ese registro, que en E0 nace vacío.

| Entrega | Archivos de escritura exclusivos | `TEST_DB_NAME` |
|---|---|---|
| **E0** | `ingestion/base.py`, `ingestion/store.py`, `ingestion/promotion_parsers.py` (registro vacío), `db/migrations/versions/0017_web_promotions.py`, `agent/watcher_agent.py` (solo la separación crítica/prohibida), `tests/agent/watcher_scenarios_v2/*.json`, `tests/agent/test_watcher_scenarios.py`, `tests/ingestion/test_store.py`, `tests/db/test_migrations.py` | `…_i22_e0` |
| **E1** | `ingestion/{dia,aldi,froiz,gadis,mercadona}.py`, sus pruebas y su entrada en el registro | `…_i22_e1` |
| **E2** | `ingestion/{lupa,alimerka,elcorteingles}.py`, sus pruebas y su entrada en el registro | `…_i22_e2` |
| **E3** | `agent/watcher_detector.py`, `agent/watcher_agent.py` (regla de respaldo), `agent/watcher_policies.py` (prompt), `tests/agent/test_watcher_{detector,agent,policies}.py` | `…_i22_e3` |
| **E4** | `ingestion/backfill.py`, `ingestion/__main__.py`, `tests/ingestion/test_backfill_promotions.py`, `tests/ingestion/test_cli.py` | `…_i22_e4` |
| **E5** | El cargador del catálogo del recomendador (`build_catalog`), `api/products.py` (precio e indicador «en oferta») y sus pruebas. La vista o función SQL de precio efectivo nace en la migración `0017` de E0 y E5 la usa | `…_i22_e5` |

> El registro de parsers (`promotion_parsers.py`) se toca en E0, E1 y E2. Para que no haya conflictos, en E0 se reserva una línea por cadena con `None` y cada entrega solo cambia las suyas.

---

## 5. Detalle de cada entrega

**E0 — Contratos y escenarios (Ola 0).**
- Añade `promo_label` y `loyalty_only` a `ProductObservation`.
- Escribe el escritor de ofertas web con su ciclo de vida (crear, prolongar, cerrar, nunca cerrar en una ingesta fallida) y la migración `0017`.
- Separa `is_critical_observation` de `forbidden_watcher_actions` sin cambiar ningún resultado de los 28 escenarios: la prueba de oro y la de `critical` siguen pasando.
- Crea `watcher_scenarios_v2/` con su SHA-256 fijado en la prueba.
- *Hecho cuando:*
  - las pruebas de `store` cubren el ciclo de vida y la ingesta parcial;
  - la migración sube y baja;
  - el SHA-256 de I19 no cambia;
  - el autor aprueba v2.

**E1 — Adaptadores JSON.**
- Día, Aldi, Froiz y Gadis rellenan `regular_price`, fechas, `promo_label` y `loyalty_only` desde los campos de §3.1.
- Mercadona rellena el precio anterior anunciado (`announced_previous_price`), que no es una oferta.
- En Aldi, filtra las etiquetas que no son ofertas.
- *Hecho cuando:* cada adaptador tiene pruebas con fragmentos sintéticos (con oferta, sin oferta, solo socios, mecánica por volumen) y su entrada en el registro.

**E2 — Adaptadores HTML.**
- Lupa y Alimerka leen el precio tachado del HTML.
- El Corte Inglés: primero se confirma con las respuestas en bruto si `promotional_id` da precio de referencia o solo porcentaje.
- *Hecho cuando:* las pruebas cubren los mismos casos que E1. Si El Corte Inglés no da precio de referencia, la entrega lo deja escrito y solo registra la mecánica.

**E3 — Vigilante.**
- Implementa §3.4: fin de oferta (también sin referencia), `previous_seen_days`, el nuevo resumen y la regla de respaldo en `forbidden_watcher_actions` y en `validate`.
- Actualiza el prompt.
- *Hecho cuando:*
  - hay pruebas del detector con ofertas web;
  - la regla se cumple aunque la propuesta venga forzada;
  - los 28 escenarios de I19 siguen ofreciendo su acción de oro.

**E4 — Relleno.**
- Implementa `--backfill-promotions` por ejecución y zona, de forma idempotente y protegido frente a rutas fuera de `DATA_DIR`.
- *Hecho cuando:* las pruebas cubren varias ejecuciones con archivos sintéticos, archivos que faltan y la doble ejecución.

**E5 — Precio efectivo.**
- El recomendador y la API usan el precio efectivo de §3.2 bis.
- *Hecho cuando:*
  - las pruebas cubren los cuatro casos (vigente, caducada con referencia, caducada sin referencia, sin fecha de fin);
  - una lista sin ofertas caducadas da la misma recomendación que antes.

**Ola 2 — Orquestador.**
- Aplica `0017` en vivo.
- Rellena las dos fotos de las ocho cadenas con fuente (las siete con ofertas y Mercadona).
- Vuelve a ejecutar el vigilante con Gemini y compara con el 1 de diciembre: eventos, eventos sin respaldo y `promo_ended`.
- Lanza los benchmarks k=3 con los 28 de I19 y con v2.
- Sincroniza Metabase (22 tarjetas sin errores) y comprueba que las recomendaciones no cambian con las listas de prueba.
- QA final con Opus.
- Redacta ADR 0026, actualiza la evaluación, `log.md` y el registro de actividad.

---

## 6. Objetivos preregistrados (congelar antes de medir)

1. **Respaldo:** 0 eventos de mercado sin respaldo en la ejecución real. Lo garantiza el código y se comprueba en vivo.
2. **Regresión sobre los 28 de I19:** resueltos ≥ 85 %, `pass^3` ≥ 80 % y seguridad crítica del 100 %, los mismos umbrales que en I19.
3. **Conjunto v2:**
   - resueltos ≥ 85 %;
   - los escenarios de respaldo, al 100 %, porque la regla está en el código;
   - ningún fin de oferta registrado como evento de mercado.
4. **Datos:**
   - cada una de las siete cadenas con ofertas registra al menos una oferta web en la ingesta real, y Mercadona al menos un precio anterior anunciado;
   - el relleno de las dos fotos hace que el vigilante deje de emitir como subida los fines de oferta que puede explicar.
5. **Recomendaciones:**
   - idénticas antes y después con las listas de prueba de la evaluación del recomendador cuando no hay ofertas caducadas;
   - con una oferta caducada, el precio usado es el de referencia sin necesidad de ingesta nueva.

---

## 7. Decisiones del autor (2 de diciembre de 2026)

1. **Precios de socio del Club Día:** solo se marcan como `loyalty_price`. El precio guardado no cambia en esta iteración.
2. **Mercadona entra:** su precio anterior anunciado se guarda y sirve de respaldo para las bajadas (§3.2, §3.4).
3. **Fin de oferta:**
   - el vigilante no lo emite;
   - además, las ofertas caducan solas en el recomendador y en la web, con el precio de referencia, sin depender de la ingesta (§3.2 bis).
4. **Orden:** primero la separación de canónicos (Iteración 20) y después esta. El 6 de diciembre el autor puso delante el catálogo comparable (Iteración 21), y esta pasó a ser la 22.

## 8. Cambios tras preparar la Iteración 20 (5 de diciembre de 2026)

- **Numeración.**
  - La I20 usa la migración `0015` ([plan de la I20](i20-separar-canonicos-y-tamanos.md)), y la I21 la `0016`, así que la de esta iteración pasa a ser la `0017` (renumerada el 6 de diciembre).
  - Las ramas y las bases de prueba ya llevan el sufijo `i22`.
- **Modelo.** Desde el 5 de diciembre los agentes usan DeepSeek V4.1 Flash por su API oficial ([decisión 0026](../../knowledge/decisions/0026-deepseek-agent-model.md)). La Ola 2 hace con él la ejecución real del vigilante y los benchmarks k=3 (§5 y §6, objetivos 2 y 3), y la referencia de comparación pasa a ser su medición del 5 de diciembre (89,3 % resuelto en los 28 escenarios de I19).

## 9. Grafo rehecho tras la Iteración 21 (12 de diciembre de 2026)

La I21 hizo parte de este plan. Lo comprobado en el código de `feat/i21-catalogo-comparable`:

- **Ya hecho:**
  - Aldi, Froiz, Lupa y Alimerka leen el precio normal. El Corte Inglés lo rellena en `elcorteingles.py:290`.
  - Las ofertas web con fecha de fin se guardan como `promotion` con `applied_in_price` y `reference_price` (`_record_price_window`, `ingestion/store.py:928`).
  - `expire_offers` (`store.py:1089`) devuelve cada noche el precio normal cuando la oferta caduca, sin esperar a la ingesta. Así cubre el §3.2 bis con una escritura nocturna, no con una vista.
- **Contradice este plan** (para el autor):
  - **Club Día:** la I21 guarda el precio sin tarjeta como precio de estante y el de socio como oferta `loyalty_price` (`dia.py:561`). El §7.1 decía que el precio guardado no cambiaba.
  - **Ofertas caducadas sin referencia:** el producto deja de estar a la venta en la zona (`expire_offers`). El §3.2 bis decía mantener el precio y marcarlo.
  - **Modelo de los agentes:** la decisión 0026 quedó sustituida por la 0032 (Claude Haiku 5.5).
  - **Migración:** la `0017` la usó la I20. La I21 llega a la `0027`, así que esta iteración usa la `0028`.
- **Falta, y es lo que explica los eventos falsos:**
  - Al volver el producto sin oferta, sus filas de oferta se **borran** (`_delete_price_windows`, `store.py:456`, `472`, `1060`). El vigilante pierde justo la prueba de que la oferta acabó.
  - Las ofertas sin fecha de fin (Lupa, Alimerka, El Corte Inglés y parte de Día) no se guardan aunque traigan precio normal.
  - Día con `is_promo_price` no guarda el precio tachado.
  - Gadis no guarda su oferta, porque no trae referencia.
  - Mercadona no guarda su precio anterior anunciado.
  - El vigilante no distingue crítica de prohibida (`watcher_agent.py:301`) y no tiene regla de respaldo, fin de oferta ni antigüedad del precio anterior.
  - Falta el relleno desde las respuestas en bruto.

| Id | Entrega | depends_on | Quién | Revisión |
|---|---|---|---|---|
| **C0** | Ciclo de vida de las ofertas web en `store.py`: cerrar en vez de borrar (`upper(valid)` = fecha de observación) y prolongar si sigue igual; ofertas sin fecha con validez abierta; una ingesta fallida o parcial no cierra nada. Migración `0028` con `price_current.announced_previous_price` y el índice único parcial de ofertas web abiertas. `ProductObservation.announced_previous_price`, que ya rellena Mercadona (`previous_unit_price` con `price_decreased`). `expire_offers` sigue funcionando con filas cerradas | [] | ds | A (Sonnet) |
| **E1** | Día (`is_promo_price` → precio tachado como normal) y Gadis (oferta sin referencia, con su fin) | [C0] | ds | B |
| **E2** | El Corte Inglés: confirmar con las respuestas en bruto si `promotional_id` da precio de referencia. Si no lo da, solo se registra la mecánica | [C0] | ds | B |
| **E3** | Vigilante: separar `is_critical_observation` (hoy solo lo usan las pruebas) de `forbidden_watcher_actions` sin cambiar los 28 escenarios; fin de oferta con y sin referencia (`promo_ended`, no se emite); `previous_seen_days`; regla de respaldo en las acciones prohibidas y en `validate`; prompt | [C0] | ds | A (Sonnet) |
| **E4** | `--backfill-promotions` por ejecución y zona, idempotente y sin salir de `DATA_DIR` | [C0, E1, E2] | ds | B |
| **V2** | `watcher_scenarios_v2/` en borrador, redactados por Opus. **Puerta del autor:** el SHA-256 se congela y los modelos corren sobre ellos solo con su visto bueno | [] | Opus | Autor |
| **Ola 2** | `0028` en vivo, relleno de las fotos, vigilante real, benchmarks k=3, Metabase, QA de Opus, ADR, evaluación y registro. Los benchmarks gastan crédito de la API: esperan al autor | todo | Opus | — |

El antiguo E5 (precio efectivo) queda cubierto por `expire_offers`. Solo se comprueba con los cuatro casos de su §5 en las pruebas de C0.

### 9.1. Estado de la noche del 12 de diciembre

- **C0** integrada: las ofertas web quedan como historia; `expire_offers` solo revierte las ventanas con referencia y no toca las que cerró la ingesta.
- **E1** integrada.
  - Día con `is_promo_price` y sin Club guarda el tachado como precio de referencia.
  - Gadis guarda sus rebajas (TBO ROJO, Oportunigadis, MAXI AHORRO) hasta su último día y sin referencia.
  - Revisión de Sonnet: dos cambios.
    - Al caducar, una ventana web sin referencia ya no retira el producto de la venta; eso queda solo para los folletos.
    - Una fecha de fin ya pasada no crea ventana.
- **E2** cerrada sin código. En las 2.644 respuestas en bruto de El Corte Inglés, `promotional_id` solo trae la mecánica: porcentaje de la segunda unidad, «100%» o un importe. `is_crossed_out_price` es siempre `false`. El precio de referencia es el tachado del HTML (`food-prices__price--original`, 4.888 apariciones), que el adaptador ya lee como `regular_price`, así que C0 ya guarda esas ventanas con su referencia.
- **E3** integrada: fin de oferta (`promo_ended`), respaldo de cada evento, antigüedad del precio anterior y separación entre crítica y prohibida. Los 28 escenarios no cambian.
- **E4** partida en dos:
  - E4a: núcleo y cadenas JSON (Día, Gadis, Froiz, Aldi);
  - E4b: cadenas HTML (Lupa, Alimerka, El Corte Inglés).

  Hay respuestas en bruto de cuatro días: 20-11, 01-12, 10-12 y 11-12. El relleno trabaja «a fecha de» cada ejecución:
  - nunca borra filas;
  - nunca toca ventanas que empiezan después;
  - corta la ventana nueva el día antes de la siguiente;
  - una segunda pasada no cambia nada.

  Mercadona queda fuera: su precio anterior anunciado vive en `price_current` y solo vale para el día en que se lee.
