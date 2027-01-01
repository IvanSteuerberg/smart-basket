# I30 · Comparación de la compra online y trazabilidad de ECI

La I30 permanece abierta. El [seguimiento de pendientes](i30-pendientes.md) distingue lo publicado, las comprobaciones pendientes y las pruebas opcionales.

## Criterio de producto del 29 de diciembre

Por indicación del autor se admiten 24001 y 28224 como destinos equivalentes para comparar la compra online de El Corte Inglés. Es una hipótesis operativa del proyecto. Hay una diferencia de precio en la muestra contrastada. Se mantiene la procedencia de las observaciones y se conserva la distinción con los precios de tienda física.

El lector diario utiliza el destino mostrado al abrir el catálogo cuando es uno de esos dos. No necesita cambiar la dirección en ese caso. Conserva las páginas originales y exige que todas las secciones mantengan una misma etiqueta. Un tercer destino no se acepta como equivalente. Las capturas de invitado también conservan su código de origen y deben incluir existencias explícitas. Se siguen comprobando la fecha, los recuentos, los agotados y la integridad del lote. Un rechazo HTTP sigue interrumpiendo la lectura sin reemplazar precios.

La fecha de cambio del lector deja de decidir qué precios pueden entrar en mínimos, ordenación, ofertas, avisos de bajada, previsiones, comparaciones del agente, alternativas, ahorro y compras guardadas. Se conservan las comprobaciones generales de disponibilidad, cantidad, vigencia de las ofertas y antigüedad de cada precio. El esquema sigue en 0045. No se han modificado los agregados históricos de BI.

## Lectura 363 y contraste con Chrome del 1 de enero de 2027

El equipo reanudó el proceso diario a las 12:49 de Madrid. A las 13:07 el navegador de invitado del worker abrió Alimentación General con 28224. El documento 43829 llegó con HTTP 200. La captura 43830 contiene 24 referencias distintas de un total anunciado de 3.572. Las dos huellas coinciden con el archivo. A las 13:07:05 la propia tienda solicitó la segunda página al desplazarse. El servidor respondió HTTP 403 a `GET /supermercado/alimentacion-general/2/` (XHR). Se descartó la lectura parcial. Dos POST de publicidad y medición habían recibido también 403 y se distinguieron del fallo del listado. No se envió 24001.

En Chrome de escritorio, el menú de Alimentación General abrió Frescos con destino 28224 y un total anunciado de 2.688 artículos. La lista pasó de 36 a 62 elementos de página al desplazarse y la dirección cambió a `/supermercado/frescos/2/`. Esos elementos incluyen contenido distinto de las fichas. Se comprobó el precio del plátano de Canarias y la zanahoria de un kilo. La prueba confirma el paso de sección que falló el 31. No compara dos respuestas de la misma petición del día 1. Los dos navegadores usan perfiles distintos. El del worker es Chromium con interfaz en Linux y un perfil de invitado exclusivo.

La respuesta acredita un rechazo de paginación con 28224. No permite identificar la condición del servidor que lo causó. El lector conserva la última lectura completa y no reintenta una denegación. La prueba aislada `denied-xhr` reproduce la secuencia del día 1. Para las siguientes lecturas se distingue HTML, JSON y texto y se indica si hay una instrucción de espera, sin guardar cabeceras, parámetros ni cuerpos de error.

### Contraste por referencia y envase

Las capturas de entrada 32711 y 36457 de los días 27 y 29 de diciembre (28224) se cruzaron por SKU, nombre y envase con las lecturas completas de León 291 y 316 de esas mismas fechas. Son los mismos 28 productos de una página en ambos días. En cada cruce coincidieron los 28 formatos y 27 precios. La garrafa de cinco litros El Nuestro de Maestros de Hojiblanca (`B001018045901891`) figuraba a 28,99 € en 28224 y a 33,60 € en 24001 ambos días, sin una promoción indicada. Las capturas se hicieron a horas distintas. Esta muestra no permite estimar la proporción de precios iguales en el catálogo entero.

Las 863 páginas de la lectura completa 229 del 23 de diciembre indicaban 28224. Se cruzaron con las dos lecturas completas de 24001. Se exigió la misma referencia, el mismo nombre, envase, cantidad, unidad y número de paquetes. Se usaron solo productos con precio en las tres lecturas y con disponibilidad confirmada el 29. La captura del 27 aún no distinguía agotados.

| Intervalo | Referencias comparables | Cambios de precio | Variaciones de al menos el 10 % |
| --- | ---: | ---: | ---: |
| 23 a 27 de diciembre, distinto destino | 13.769 | 2.182 | 329 |
| 27 a 29 de diciembre, mismo destino | 13.769 | 51 | 33 |

De los 2.182 cambios del primer intervalo, 2.173 mantenían el nuevo importe el día 29. El primer intervalo es más largo, abarca Navidad y cambia también el lector. Los datos no permiten atribuir el cambio a una sola causa. Entre los 18.784 artículos disponibles en León el día 29 había 4.966 SKU ausentes del catálogo del 23. La aceptación de 28224 para comparar la compra online no demuestra que los surtidos sean intercambiables.

El 1 de enero los 24 precios visibles de la captura 43830 coincidieron con los de esas mismas referencias en el documento de entrada 43829. La garrafa seguía a 28,99 €. Esto distingue la lectura de las tarjetas de un fallo de paginación. Los 28 productos que extrae el analizador del documento incluyen tarjetas ajenas a las 24 del listado. La comparación solo sirve de diagnóstico. No se publicaron precios parciales ni se cambiaron las fechas de la lectura del 29.

En las lecturas 123, 160, 248, 260, 272, 277 y 290 se verificaron las huellas de las 67 respuestas HTTP 403 archivadas. Todas contenían una denegación de acceso y una referencia de soporte. Esa evidencia corresponde a los documentos de aquellas lecturas. El diagnóstico de la petición XHR de la 363 solo acredita su ruta, método, fase y estado. En `data/i30/pairsJan` quedan los cruces reproducibles sobre los archivos privados.

## Lectura diaria por secciones del 31 de diciembre

El proceso mantiene un perfil de invitado. Reutiliza el documento inicial y abre las secciones mediante los enlaces de la tienda. Lee las tarjetas visibles al desplazarse, con el estado del botón de compra. Tras una recarga exige solapamiento con lo ya leído. Cada sección debe recuperar el número anunciado de referencias distintas. Una denegación del catálogo prevalece sobre un tiempo de espera. No se reintenta durante esa tanda.

El archivo conserva el documento inicial y los grupos de tarjetas con fecha, sección y destino. Las lecturas del navegador no reciben un código HTTP inventado. `scripts/check_eci_archive.py --grid-run <id>` permite comprobar sus huellas y reconstruir la lectura. Se conserva la fecha de la primera tarjeta aunque el proceso termine después.

En una reproducción local de las 863 páginas archivadas de la lectura 229, Chromium recuperó las 20.471 referencias con los mismos precios, pesos, unidades y cantidades. Detectó 44 promociones adicionales y descartó seis imágenes genéricas. Una ficha de Lorenzana aparecía agotada en un carrusel y disponible en el listado. Se comprobó el botón del listado. La prueba aislada de `scripts/check_eci_grid.py` también cubre la carga tardía, los elementos repetidos, la pérdida de continuidad y la denegación al navegar o desplazarse.

En otra reproducción de la lectura 316 se recuperaron las 20.771 referencias, 18.784 disponibles, con 21 recargas que conservaron las 24 tarjetas de solapamiento. Las pruebas en Chromium cubren controles y precios ocultos, aparición tardía del aviso de cookies, actualización demorada del destino y cancelación de la navegación pendiente al recibir un rechazo. En un caso de prueba el lector anterior elegía 9,99 € ocultos en lugar de los 1,85 € visibles. Un lote que no se ha podido publicar no cuenta como éxito.

El comprobador de formatos acepta `--eci-html-run 229` para los documentos históricos y `--grid-dir <directorio>` para los grupos de tarjetas de la lectura 316. Ambos modos se eligen expresamente. No se utiliza una fuente como sustituto silencioso de otra. De las 228 referencias con reglas en el corte de esta revisión, la lectura 229 confirma 143, carece de 81 y registra diferencias en Oro Bailén, Yosoy, Smint y unos pañuelos. Esas cuatro diferencias mantienen la salida de error. La lectura 316 confirma 227 y no incluye MAGIC. La referencia de MAGIC aparece en el documento 23438 de la 229 con diez cajas de cuarenta fósforos.

La primera ejecución en vivo se documenta arriba. La última completa sigue siendo la 316 del 29.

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
