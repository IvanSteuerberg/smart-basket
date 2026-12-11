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
| R7 | Líneas de las listas de prueba del autor (en local, nunca en el repo) que llevan a un canónico con precio en 3 o más cadenas de León | 100 % (48 de 48, 9 de diciembre) | ≥ 90 % |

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

## 7. Estado a 10 de diciembre de 2026 y por dónde seguir

**Hecho y aplicado en la base de datos real** (reagrupaciones 3 a 42, todas reversibles con `undo-regroup`):

- 26.736 canónicos con productos; ningún nombre repetido en dos canónicos; ningún producto activo en un canónico retirado.
- La hoja de los **20.871 canónicos que están en hojas oficiales** está auditada con juez, refutador y revisión a mano de los rechazos (reagrupaciones 16 a 19).
- Un canónico admite productos que las cadenas miden de forma distinta y nunca se estima una medida (decisión 0029, migración `0019`). 969 productos se comparan en una medida distinta de la que declaran; 1.020 (571 canónicos) no declaran la de su canónico y se listan sin compararse.
- Una pieza entera cuenta como una unidad y las bolsas cortadas van aparte de las piezas (lechugas, reagrupación 20). Una línea sin cantidad compra el menor precio por kilo alrededor del envase habitual; el autor lo confirmó el 8 de diciembre: prefiere el formato familiar al individual cuando supone ahorro (la malla de aguacates frente a la bandeja de dos, el pack de yogures frente al suelto).
- Medido la noche del 9 de diciembre, tras las reagrupaciones 39 y 40: R1 81,2 %, R2 55,2 % (R4 era 95,0 % entre los ocho primeros antes de ellas). Las tres listas reales del autor no dejan ningún producto sin encontrar y cuestan 17,72 €, 41,91 € y 20,24 €. 26.735 canónicos con productos, ningún nombre repetido. 3.016 pruebas del backend en verde.

**Lo que falta para darla por cerrada**, un bloque por sesión y en este orden:

1. **Canónicos en hojas creadas: 6.744 en 2.023 hojas. Auditado el 8 de diciembre (reagrupaciones 21 y 22), con restos a mano.** Un juez vio cada grupo entero (sus hojas oficiales y todas las creadas con sus canónicos) y propuso qué hojas creadas se pliegan en otra y qué canónicos están fuera de sitio; un refutador con los productos delante revisó cada propuesta (de 321 pliegues aprobó 184 enteros y 39 en parte; de 268 traslados, 211) y los rechazos se miraron a mano. Los 192 canónicos que el juez sacó de su grupo se buscaron en el árbol entero con los productos delante y se revisaron a mano uno a uno. Resultado: 748 canónicos cambian de hoja, 9 hojas cambian de nombre, 212 hojas creadas quedan vacías; siguen 1.811 hojas creadas con 6.355 canónicos (804 con uno solo), que el juez dio por categorías propias. **Segunda pasada, con los productos delante (reagrupación 23, 8 de diciembre):** 43 jueces leyeron las 1.811 hojas creadas que seguían con canónicos, con hasta dos productos de cada canónico; un segundo juez intentó refutar cada traslado dentro del grupo (aprobó 95 de 122 traslados y 9 de 11 pliegues) y un localizador buscó hoja en todo el árbol para los 148 que no eran de su grupo (dio hoja a 76; se aceptaron a mano 61). Resultado: 177 canónicos cambian de hoja, 14 cambian de nombre porque no describía sus productos, 7 que mezclaban dos cosas se separan por producto, dos gemelos se unen y 20 hojas cambian de nombre. Siguen 1.776 hojas creadas con 6.307 canónicos (774 con uno solo). **Palabras de las hojas vaciadas:** una línea de la lista llega a una hoja por sus palabras, y 4.009 solo llevaban a hojas sin productos. Las palabras de cada hoja vaciada se dan también a la hoja que hoy tiene al menos el 80 % de lo que tuvo, siguiendo el historial de las reagrupaciones (3.074 hojas); quedan 978 palabras sin destino (hojas cuyos productos se repartieron entre varias, 408, o que nunca tuvieron productos). Viven en un archivo nuevo de la semilla, `form_aliases_es.json`, que el cargador vuelve a añadir en cada carga; por el mismo archivo reciben su nombre como palabra 54 hojas con productos que no tenían ninguna (creadas por una reagrupación, sin propuesta de hoja, a las que el cargador vaciaba las palabras). **Repaso a mano de lo que dejó la segunda pasada (reagrupación 24, 8 de diciembre):** el agua de mar sale de la hoja «Agua»; un vino blanco semidulce que estaba con una bebida digestiva de zumo va al canónico de su denominación; el espagueti de mar deshidratado se separa del fresco (77–112 frente a 29 €/kg); un gel exfoliante facial se separa de un gel *peeling*; los palitos de mar salen de una hoja de varitas de pescado; seis hojas con nombre de folleto o con entidades HTML cambian de nombre. 18 productos de cadena que son rótulos de folleto, promociones de tarjeta o encabezados (15 canónicos) quedan fuera de venta; el lector de folletos que los produce sigue sin filtro y puede volver a traerlos. Lo que rechazaron los refutadores se queda donde estaba (ante la duda no se mueve). **Vocabulario:** una categoría deja de dar palabra cuando una reagrupación o una fusión se llevó lo que tenía a otra y no le queda nada a la venta, o cuando es una hoja que propuso el agente de catálogo y nunca tuvo un canónico; las de la semilla y las que solo tienen sus productos fuera de venta hoy la conservan. Una palabra que reclaman dos categorías va a la que tiene más productos aunque difieran en una tilde. De 978 palabras sin destino quedan 278, todas de hojas cuyos productos no vende hoy ninguna cadena («Yogur cremoso» o «Caldo en pastillas» caen ahora en «Yogures» y «Caldo»). **Cantidad habitual (respuesta del autor, 8 de diciembre):** cuando la cantidad de una línea sin cantidad es el envase mediano a la venta, cada unidad pedida es un solo envase, el de menor precio por kilo dentro de la banda, y nunca dos en su lugar; los envases de la mitad de lo habitual o menos son piezas sueltas y se siguen sumando (plátanos por pieza). «Queso» compra un envase de 250 g en vez de dos de 200 g; en las tres listas reales cambian «Queso», «Pepino» y «Pimiento» (uno en vez de dos) y no falta nada. Queda de este bloque: las hojas vacías, que no salen en los filtros pero siguen en el árbol, y el filtro del lector de folletos.
2. **Gemelos entre los canónicos de un solo producto: 15.691. Hecho el 9 de diciembre (reagrupaciones 25 a 38), con restos.** Se repartieron en 2.004 bloques por hoja, cada uno con todos los canónicos de su hoja y hasta tres productos de cada uno. Un primer juez propuso qué fichas son el mismo producto (DeepSeek V4.1 Flash por OpenCode Go o Sonnet), un refutador del otro modelo intentó tumbar cada propuesta con todos los productos delante y Opus hizo una última revisión estricta; solo se une lo que aprueban los tres. Se aplicó una reagrupación por familia, tras revisar a mano una muestra de cada una (la 29, de bebé, se deshizo por precaución y se repitió como la 31 al comprobar que estaba bien). Resultado: 664 canónicos se unen a su gemelo y 3 uniones dudosas se descartan a mano; R1 pasa de 80,0 % a 80,9 % y R2 de 56,8 % a 55,6 %; las tres listas reales del autor dan lo mismo que el día 8. **Restos, hechos la noche del 9 de diciembre.** Las 205 propuestas apartadas porque las fichas se medían en unidades distintas o su precio por kilo se alejaba más del triple pasaron por los dos jueces y por Opus con todos los productos delante: 116 uniones se aplican (reagrupación 39, 144 canónicos retirados) y 45 se descartan. Los gemelos entre hojas hermanas (816 grupos candidatos por parecido de nombre) pasaron el mismo filtro: 36 uniones se aplican (reagrupación 40, 38 canónicos retirados) y el superviviente sigue apareciendo en la otra hoja por un enlace (decisión 0030). Tras ambas: 26.736 canónicos con productos, R1 81,2 %, R2 55,2 %. La pureza de los canónicos solo está corregida donde un juez la señaló.

   **Tamaños mal leídos que salieron al revisar las apartadas.** El Corte Inglés escribe el número de unidades en el nombre («pack 9 SPRITE») y el tamaño de cada una en el envase («latas | 33 cl»): se guardaba como una sola lata, con el precio por litro multiplicado por nueve. Comparando con el precio por kilo de las otras cadenas, la lectura por unidad acierta en 607 de 631 packs; la regla no se aplica cuando el envase es la caja exterior («estuche», «caja»), cuando tras el número viene algo más que unidades o envases («pack 2 de 2 barritas», «pack 2 medallones») o cuando el nombre da su propio tamaño. 895 productos se leen de nuevo como pack. Quedan mal unos pocos packs en los que el envase da el total (chicles, caramelos «formato ahorro», sopas de sobre, un batido de 1.692 ml): el vigilante de precios los señala como precio por unidad anómalo. Froiz vende a granel productos que nombra «… kg» y guardaba el peso de una pieza (0,367 kg para un pimiento cuyo precio es el del kilo): 250 productos de Froiz y 6 mariscos de El Corte Inglés («40-60 piezas/kg») pasan a un kilo, y 38 sin tamaño lo reciben. Un producto a granel no cuenta para la cantidad habitual de una línea sin cantidad: su kilo es la unidad del precio, no un envase (si contara, «Pepino» compraría un kilo en vez de una pieza).
3. **Fichas que deben aparecer en dos hojas (decisión 0030, 9 de diciembre).** Las hojas de un grupo cortan los mismos productos de dos maneras («Queso gouda» junto a «Queso en lonchas»; «Vino tinto» junto a «Vino tinto crianza»), y una ficha vive en una sola hoja: quien buscaba «queso en lonchas» no veía las lonchas de gouda. Una ficha puede enlazarse a hojas hermanas cuyo nombre cumple; el enlace la lista allí, la cuenta, la encuentra la búsqueda que nombra la hoja y la acepta una línea genérica de esa hoja (las promociones de categoría no la alcanzan). Una regla general sobre todo el catálogo propone las candidatas: una hoja cuyo nombre dice dos palabras o más recibe las fichas de sus hermanas que dicen todas esas palabras (4.653 candidatas, 18.716 productos). Dos jueces de modelos distintos (Sonnet y DeepSeek) votan cada una y Opus decide toda la que aprueba al menos uno: en una muestra de las que solo aprobaba uno, una de cada siete era claramente correcta («Salsa mexicana de queso» en «Salsa de queso»). Lo que rechazan los dos jueces, o rechaza Opus, queda anotado como rechazado para no volver a preguntarlo. `smart-basket-catalog-agent links-check` cuenta las candidatas sin veredicto. **Hecho la noche del 9 de diciembre, con el 100 % de las candidatas revisadas.** Los jueces aprobaron las dos 1.885, discreparon en 1.101 y rechazaron las dos 1.713; Opus aceptó 1.807. Un refutador de DeepSeek buscó errores en esas 1.807 con una lista concreta de fallos (otra calidad que la hoja distingue, líquido frente a de cuchara, sabor añadido a un producto básico, recambio frente a aparato, formato que no se espera) y objetó 297; Opus, con la objeción delante, dio la razón al refutador en 82 (los 26 aceites de oliva virgen extra que iban a «Aceite de oliva virgen», el jamón cocido que iba a «Jamón asado»). Una revisión a mano de todas las parejas de hojas raras y de las frecuentes quitó 28 más (agua con sabor en «Agua mineral», yogur líquido en «Yogur desnatado», taquitos en «Jamón curado», que por ser los más baratos por kilo se llevarían una línea «jamón curado»). Quedan 1.702 candidatas enlazadas y 2.951 rechazadas; con los 30 enlaces de los gemelos entre hojas hermanas, 1.729 enlaces. «Queso en lonchas» lista 55 fichas, la primera «Queso gouda en lonchas»; las listas reales cuestan lo mismo que antes de los enlaces. En la muestra al azar de 50 aprobadas por los dos jueces y Opus no había ningún error; en la de 50 aprobadas por Opus tras un empate había 6, de ahí el refutador. La búsqueda de categorías deja fuera, además, la que tuvo fichas y hoy no lista nada a la venta, propio ni enlazado (seguían visibles 305; quedan 8, tres nodos vagos y cinco hojas de la semilla sin palabras, ninguna alcanzable desde la lista de la compra).
4. **A mano, sin subagentes:** hojas que no existen (guantes de esquí y de piel, bolsa de red para lavadora), los casos sueltos sin tocar, las piezas enteras de las que la cadena solo da el peso (trocadero de Mercadona, hoja de roble de Carrefour) y el QA en navegador de las hojas tocadas.
5. **R7 medida el 9 de diciembre: 48 de 48 líneas (100 %).** Todas las líneas de las cuatro listas reales del autor llevan a un canónico con precio en 3 o más cadenas en la medida en que se compara la línea; la más justa, «Lechuga», en 5. La cuarta lista sacó un fallo: «Salsa de soja» salía sin producto porque su hoja decía kilos y todas las salsas de soja se venden por litros; ahora cada línea genérica compara en la medida en que más cadenas venden sus productos, y las 34 categorías con la medida cambiada (mayonesa, allioli, helado en tarrina, leche en polvo, jabón en pastilla…) se corrigieron. Se mide con las interpretaciones guardadas de las listas, sin llamar al modelo, y el script está con ellas, fuera del repositorio. R5 sigue sin medir y R6 da 0 de 82: los productos nuevos no se asignan solos, porque falta el camino de entrada (1.178 sin emparejar, 90 de ellos de E.Leclerc tras limpiar su lector de folletos).
6. **Lector de folletos de E.Leclerc (9 de diciembre).** El texto de los folletos no sigue el orden de lectura: el precio suele quedar junto al producto vecino y los reembolsos de la tarjeta se pegan a los nombres. Ahora un bloque solo es producto si cuadran un precio en euros, un tamaño en un nombre de un solo producto y el precio por kilo o por litro impreso (2 % de margen). De 681 bloques de los seis folletos guardados quedan 189; se descartan los juguetes, los electrodomésticos, los lotes y los rótulos. Los envases de 1 kg o 1 litro no imprimen precio por kilo; se conservan cuando el bloque sigue la maqueta del folleto y su rótulo («EL LITRO») o el reembolso de la segunda unidad cuadran con el precio (21 envases: arroz, aceite, leche, caldos). La recogida del 9 de diciembre deja 102 productos a la venta, ninguno de texto de folleto.
7. **A pie más caro que en coche (10 de diciembre).** Con la cuarta lista, ir a pie salía más caro (Alimerka) que en coche (Dia y Mercadona), aunque el autor va andando a las dos. El pollo de mostrador se compraba como un kilo entero: en las secciones de frescos, un producto que se vende al kilo se pesa ahora a la cantidad que pide la línea (0,75 kg por 5,44 €); las bolsas «… kilo» de otras secciones siguen siendo una bolsa. Y la prioridad «equilibrada» cuenta el minuto a 9 €/h: el autor eligió que el plan enseñe también el de «ahorro» con lo que ahorra y los minutos que añade, y un botón para quedarse con él (decisión 0013, punto 15). R2 baja a 41,88 € a pie y 41,76 € en coche porque la fruta al kilo ya no se compra por kilos enteros; R1 y R3 cuestan lo mismo.

El bloque 2 necesita tandas de subagentes: antes de lanzarlas hay que dar al autor el plan y el coste. El bloque 1 costó 31 jueces, 26 refutadores y 4 localizadores (unos 100.000 tokens cada uno); su segunda pasada, 43 jueces, 7 refutadores y 4 localizadores.

**Dónde está el material de trabajo.** No está en el repositorio porque contiene datos de las cadenas: vive en `data/i21-work/units/` del equipo principal del autor (agrupaciones `grouping-NN.json`, informes `regroup-NN.json`, guiones de consulta y `leaves/pendientes-regroup-18.md` con los casos sin tocar, id por id). La base de datos reagrupada también está solo en ese equipo; las copias previas a cada paso, en `data/backups/`.

**Copia ligera del catálogo.** `scripts/catalog_snapshot.py export` guarda en `catalog/catalog-snapshot.json` (unos 13 MB de texto, una entrada por línea) lo que un rastreo no devuelve: el árbol de categorías y, de cada canónico, su nombre, hoja, unidad, cantidad habitual y los productos que agrupa (por cadena y una huella del SKU y del nombre). Con `restore`, la reagrupación y `finish` se reconstruye sobre una base rastreada de nuevo (el README lo explica). Probado el 8 de diciembre en una base de pruebas vaciada de canónicos y de las categorías creadas: los 97.347 productos volvieron a su canónico y a su hoja. El archivo va en el repositorio porque no lleva nada de lo que publica una cadena: el SKU y el nombre de cada producto se guardan como huella (en varias cadenas el SKU es el propio nombre). Hay que exportarlo de nuevo tras cada sesión que cambie el catálogo.
