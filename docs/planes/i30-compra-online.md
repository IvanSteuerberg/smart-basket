# I30 · Comparación de la compra online y trazabilidad de ECI

La I30 permanece abierta. El [seguimiento de pendientes](i30-pendientes.md) distingue lo publicado, las comprobaciones pendientes y las pruebas opcionales.

## Criterio de producto del 29 de diciembre

Por indicación del autor se considera que la compra online de El Corte Inglés tiene los mismos precios para 24001 y 28224. Es una hipótesis del proyecto. No se ha medido una igualdad de precios entre ambos destinos ni se presupone que los precios de tienda física sean idénticos.

El lector diario utiliza el destino mostrado al abrir el catálogo cuando es uno de esos dos. No necesita cambiar la dirección en ese caso. Conserva las páginas originales y exige que todas las secciones mantengan una misma etiqueta. Un tercer destino no se acepta como equivalente. Las capturas de invitado también conservan su código de origen y deben incluir existencias explícitas. Se siguen comprobando la fecha, los recuentos, los agotados y la integridad del lote. Un rechazo HTTP sigue interrumpiendo la lectura sin reemplazar precios.

La fecha de cambio del lector deja de decidir qué precios pueden entrar en mínimos, ordenación, ofertas, avisos de bajada, previsiones, comparaciones del agente, alternativas, ahorro y compras guardadas. Se conservan las comprobaciones generales de disponibilidad, cantidad, vigencia de las ofertas y antigüedad de cada precio. El esquema sigue en 0045. No se han modificado los agregados históricos de BI.

## Lectura diaria por secciones del 31 de diciembre

El proceso mantiene un perfil de invitado. Reutiliza el documento inicial y abre las secciones mediante los enlaces de la tienda. Lee las tarjetas visibles al desplazarse, con el estado del botón de compra. Tras una recarga exige solapamiento con lo ya leído. Cada sección debe recuperar el número anunciado de referencias distintas. Una denegación del catálogo prevalece sobre un tiempo de espera. No se reintenta durante esa tanda.

El archivo conserva el documento inicial y los grupos de tarjetas con fecha, sección y destino. Las lecturas del navegador no reciben un código HTTP inventado. `scripts/check_eci_archive.py --grid-run <id>` permite comprobar sus huellas y reconstruir la lectura. Se conserva la fecha de la primera tarjeta aunque el proceso termine después.

En una reproducción local de las 863 páginas archivadas de la lectura 229, Chromium recuperó las 20.471 referencias con los mismos precios, pesos, unidades y cantidades. Detectó 44 promociones adicionales y descartó seis imágenes genéricas. Una ficha de Lorenzana aparecía agotada en un carrusel y disponible en el listado. Se comprobó el botón del listado. La prueba aislada de `scripts/check_eci_grid.py` también cubre la carga tardía, los elementos repetidos, la pérdida de continuidad y la denegación al navegar o desplazarse.

En otra reproducción de la lectura 316 se recuperaron las 20.771 referencias, 18.784 disponibles, con 21 recargas que conservaron las 24 tarjetas de solapamiento. Las pruebas en Chromium cubren controles y precios ocultos, aparición tardía del aviso de cookies, actualización demorada del destino y cancelación de la navegación pendiente al recibir un rechazo. En un caso de prueba el lector anterior elegía 9,99 € ocultos en lugar de los 1,85 € visibles. Un lote que no se ha podido publicar no cuenta como éxito.

El comprobador de formatos acepta `--eci-html-run 229` para los documentos históricos y `--grid-dir <directorio>` para los grupos de tarjetas de la lectura 316. Ambos modos se eligen expresamente. No se utiliza una fuente como sustituto silencioso de otra. De las 228 referencias con reglas en el corte de esta revisión, la lectura 229 confirma 143, carece de 81 y registra diferencias en Oro Bailén, Yosoy, Smint y unos pañuelos. Esas cuatro diferencias mantienen la salida de error. La lectura 316 confirma 227 y no incluye MAGIC. La referencia de MAGIC aparece en el documento 23438 de la 229 con diez cajas de cuarenta fósforos.

La lectura en vivo de este cambio sigue pendiente. La última completa sigue siendo la 316 del 29. El nuevo lector no permite deducir la causa del 403 anterior.

## Diagnóstico de la lectura 338 del 31 de diciembre

El proceso diario abrió `/supermercado/alimentacion-general/` con HTTP 200 y destino 28224. A las 05:22:57 de Madrid, la navegación `GET https://www.elcorteingles.es/supermercado/frescos/` devolvió HTTP 403. El cuerpo contenía una página de denegación con referencia de soporte. La navegación falló antes de enviar 24001. Un POST de medición había recibido otro 403, que el lector ignoró correctamente.

El servidor no indica qué condición motivó el rechazo. La captura completa 316 del 29 sigue disponible y los precios conservan sus fechas. El proceso termina ante la denegación. Para futuras lecturas se guarda junto al error del documento el método, la fase y la presencia de una referencia de soporte, sin copiar el cuerpo ni identificadores de sesión. El perfil y la entrega pasaron los ensayos aislados. La descarga autónoma completa sigue pendiente.

## Diagnóstico de la lectura 326 del 30 de diciembre

La única respuesta archivada es el documento inicial, con HTTP 200 y destino 28224. La sección de alimentación general anuncia 3.565 artículos en 149 páginas. El lector acepta ese destino para el piloto sin enviar 24001. El 403 posterior interrumpió la lectura. El registro antiguo no identifica la petición concreta ni permite deducir el motivo del rechazo.

El proceso diario conserva ahora en el registro de ingesta la etapa, el método, el tipo de recurso y la operación de la primera petición rechazada. Para rutas desconocidas guarda el origen de ECI. Se han probado la selección de destino y la reutilización del perfil con Chromium en una red aislada. La última descarga completa sigue siendo la 316.

## Comprobaciones reproducibles

- El [cotejo de archivos](../../scripts/check_eci_archive.py) con `--html-run 229` ejecuta el adaptador de catálogo sobre los documentos originales después de comprobar su integridad. Se recuperaron los 20.471 productos de 863 páginas con destino 28224, sin cambiar de dirección ni descargar datos. Con `--guest-run 316 --folder RUTA` se cotejaron 20.771 referencias de 24001. Las 18.784 disponibles coincidieron en importe, fecha y procedencia. Ninguno de los 1.987 agotados recibió un precio nuevo.
- En la comprobación directa de las 17:52 del 29, antes del cambio, el documento inicial llegó al navegador. El POST de medición devolvió 403 y se distinguió de otro 403 en un GET de la API de alimentación durante la carga. No llegó a enviarse el código postal. El registro no guardó la operación exacta. Este fallo es distinto del rechazo anterior de `set-delivery-cp`. El diagnóstico nuevo distingue palabras públicas de la ruta sin registrar identificadores ni parámetros. Sigue sin haber evidencia de una descarga autónoma completa con la nueva versión.
- El [ensayo del recomendador](../../backend/tests/recommender/test_shopping_prices.py) utiliza una leche de 0,40 € en ECI y una alternativa de 0,95 €. Se comprueba que la opción económica puede ganar, que se ofrece como alternativa y que la diferencia calculada es de 0,55 €.
- Se probaron once compras con rutas de León a partir de ocho fichas que tenían precios competitivos en ECI. Seis de las ocho compras individuales y las tres combinadas eligieron ECI. Un litro de aceite de oliva virgen extra hojiblanca, un litro de bebida de coco sin azúcar y 400 g de acelgas en hojas dieron 7,06 €. La muestra se eligió para probar esa cadena y no mide su cuota de recomendaciones.
- En otras tres pruebas con las ocho fichas juntas, ECI aportó seis líneas. La primera repartió 15,10 € en ECI y 2,74 € en Carrefour, en total 17,84 € frente a 18,31 € en una sola tienda. Al duplicar las cantidades el ahorro fue de 0,94 €. Al cuadruplicarlas se combinaron ECI y Mercadona con 3,03 € de ahorro. No faltó ninguna línea.
- Antes del cambio, [la prueba de compra](../../scripts/check_shopping_trip.py) con `--preload --runs 20 --mode walk --priority time` dio 0,331 s de mediana y 0,558 s en el percentil 95. Con `--large --mode car --priority savings`, la mediana fue de 1,765 s y el percentil 95 de 2,372 s. En las 40 ejecuciones se resolvieron todas las líneas con reglas locales.

## Catálogo y operación del 29 de diciembre

El cribado de 1.207 referencias sin equivalencia produjo 46 coincidencias nominales y 22 asignaciones comprobadas contra fichas activas, unidades, envase y precio. El lote `348f6a20-3694-42b2-a523-0a5fd21b5ed1` contiene 20 de ECI, una de Aldi y una de DIA. Quedan 1.185 sin equivalencia, 1.080 de ECI. La copia coincide con 105.049 asignaciones y 961.773 valores de características. El proceso de clasificación en producción continúa en modo de reglas a la espera de la clave de OpenAI.

El generador del panel de agentes distingue los 37.666 grupos tratados en 553 ejecuciones de reagrupación de los pasos registrados por los agentes. Los demás tipos coincidieron con el recuento de pasos. El lector compartido respeta fechas HTTP y segundos en `Retry-After`. Si el plazo supera el tiempo de espera del proceso, conserva el límite para ese servidor y puede continuar con los demás. No se atribuye una actualización a Alcampo a partir de una prueba simulada.

## Despliegue local del 29 de diciembre

Se desplegaron la web, la API y el proceso diario de la revisión `cb2ecf3`. Coincidieron los 240 archivos Python de cada imagen con las fuentes. La tarjeta 56 de Metabase separa las medias de grupos y pasos de decisión. El histórico de ECI conservó las 95.679 filas de categorías de precios y las 673.166 observaciones de producto y día. La comprobación de la API devolvió las 18.784 referencias disponibles de ECI. Las tres cestas mixtas reprodujeron los mismos importes después del despliegue. El perfil se abrió sin conexión y el siguiente trabajo quedó programado a las 05:07 de Madrid.

La prueba de referencia de una sola tienda seguía esperando que se ocultara el ahorro si el precio de la leche de ECI se había observado justo antes del cambio de lector. Con la regla de compra online, la cesta mixta cuesta 8,90 €, la referencia cuesta 10,90 € y la diferencia de 2,00 € se conserva también al guardar el plan.
