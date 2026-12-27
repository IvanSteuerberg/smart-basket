# I28 · Fiabilidad del catálogo de León

**27 de diciembre de 2026 · Iteración 28**

La [I27](i27-repetir-compra.md) llegó a producción desde [la PR 16](https://github.com/IvanSteuerberg/smart-basket/pull/16), en `2b5f91a`. La I28 conserva las doce cadenas. El Corte Inglés sigue en el catálogo, en las preferencias y en el cálculo de las compras. Los cambios de la I28 se han probado en local.

## El Corte Inglés

| Evidencia | Resultado |
| --- | --- |
| Última lectura completa, 23 de diciembre | Las 863 páginas indicaban 28224. El adaptador de entonces guardaba los datos bajo 24001 sin enviar ese código a la web. Se conservan las 20.471 referencias disponibles con su precio de referencia y su fecha. La lectura fue anterior al viaje de la tarde. |
| Ejecución 285, 27 de diciembre a las 06:05 | La página inicial respondió con HTTP 200 para 28224. No se actualizaron precios. |
| Ejecución manual 290 a las 11:25 | La primera página respondió con HTTP 403. Se detuvo la lectura con una respuesta archivada y cero productos. Antes y después había 21.443 precios, 20.471 referencias disponibles y la misma última observación del 23. |
| Comprobación en vivo de la I28 a las 12:41, sin conexión a la base | Con la pantalla del proceso diario, la página de apertura respondió con HTTP 200 y entrega en 28224. El navegador detectó un HTTP 403 del mismo sitio antes de obtener el primer listado para 24001. Se detuvo el ensayo con cero páginas verificadas y cero productos. No se puede atribuir la denegación al formulario de entrega. |
| Pantalla de Chromium | En producción, el proceso diario de la I27 usa Xvfb. La orden manual no heredó la variable `DISPLAY` y arrancó sin pantalla. Con la configuración de Compose de la I28, en un contenedor sin red se comprobó que la orden manual usa la misma pantalla `:99`. Estos datos no permiten atribuir el rechazo a un país ni al modo de ejecución. |
| Selector de entrega | En escritorio se abrió directamente «Cambiar entrega». En la cabecera compacta se mantiene el panel desplegable. La prueba siguió «Continuar sin identificarme», «Envío» y «Entrega planificada». Se comprobó el campo de código postal y se pulsó «Enviar» una vez. |
| Dos rechazos anteriores al cambio de zona | La apertura devolvió HTTP 200 para 28224. Los POST de medición (`/gtgmetrics/gs/ccm/collect`) y anuncios (`/api/food-firefly/retail-media/ads`) recibieron HTTP 403. Ninguno enviaba 24001. Se habían interpretado como un fallo del supermercado. |
| Envío de 24001 a las 12:55, sin base de datos | El navegador hizo `GET /api/food-firefly/set-delivery-cp/`. La dirección contenía la secuencia 24001. Se recibió un HTTP 403 con una página HTML de acceso denegado. No informó de la cobertura ni de la regla que motivó el rechazo. La lectura se detuvo sin solicitar secciones ni registrar precios. |
| Repetición con las correcciones a las 13:22, sin base de datos | La página inicial devolvió HTTP 200 para 28224. El parámetro de la petición de entrega llevaba el valor exacto 24001 y la respuesta fue HTTP 403 con una página de acceso denegado. La cabecera visible no mostraba 24001. Se detuvo la lectura con cero páginas verificadas y cero productos. |

La prueba de las 12:55 dejó sin comprobar el valor exacto del parámetro y el estado de la cabecera tras el envío. El diagnóstico de las 13:22 comparó el campo, el valor completo enviado y el código de la cabecera sin guardar parámetros, cuerpos de respuesta ni direcciones personales. Se consultó al servicio de atención de El Corte Inglés sobre la cobertura, el error del selector y el acceso autorizado al catálogo para uso académico. La primera respuesta solicitó datos de un pedido. Se aclaró que el error ocurre antes de la compra y se solicitó la derivación al equipo técnico de la web. La causa de la respuesta HTTP 403 al proceso automático sigue pendiente.

En una sesión independiente del navegador se seleccionó el envío planificado como invitado. La web pasó de 28224 a «Envío a 24001» y ofreció fechas del 28 al 31 de diciembre y el 2 de enero. Al abrir [Alimentación General](https://www.elcorteingles.es/supermercado/alimentacion-general/) se mantuvo el destino y el listado pasó de 3.575 a 4.210 productos. Esto confirma la entrega en 24001. No se reservó ninguna franja. Los precios guardados el día 23 siguen correspondiendo al listado de 28224.

El [centro de León](https://www.centroscomerciales.elcorteingles.es/centroscomerciales/es/eci/centros/centro-comercial-fray-luis-de-leon) tiene [supermercado](https://www.elcorteingles.es/centroscomerciales/es/eci/centros/centro-comercial-fray-luis-de-leon/departamentos) en la calle Fray Luis de León, 29, 24005. El [24001](https://agenda2030.aytoleon.es/contacto/) es el destino de entrega del piloto. La [guía del supermercado](https://www.elcorteingles.es/supermercado/ayuda/es/envio-y-recogida/opciones-de-entrega/) pide el código del destinatario para confirmar el servicio. Cambiarlo por el de la tienda alteraría la zona del piloto.

Se verificaron las huellas y el contenido de las 5.299 respuestas archivadas de ECI. En 4.353 constaba 28224 en la cabecera. Las 879 de las dos primeras lecturas carecían de una etiqueta que confirmara el destino. Las 67 restantes fueron páginas de acceso denegado con HTTP 403. Ninguna acredita precios para 24001. Se reprodujeron las 863 páginas del día 23 en modo de lectura y se obtuvieron 20.471 productos para 28224. Para 24001 no se aceptó ninguno.

Hubo once respuestas HTTP 403 de secciones en cada una de las lecturas del 1 y el 11 de diciembre (123 y 160), antes del viaje del día 23. Se repitieron el 24, 25 y 26 (248, 260, 272 y 277). El adaptador de esas fechas usaba la zona para guardar los datos y nunca enviaba el código a la tienda. No se puede atribuir todo el historial al viaje ni al código introducido hoy. Tampoco se conoce la ruta concreta de la denegación de las 12:41.

El lector registra por separado los dos POST publicitarios solo cuando coinciden la ruta, el método, el tipo de petición y el estado 403, sin redirecciones. No reenvía ninguna petición. Mantiene la parada ante otros 403 del sitio en documentos, XHR y fetch y ante un 401 o 429. Si falla la entrega o el código de cualquier listado difiere, descarta todas las observaciones pendientes. Para confirmar la recuperación completa falta una lectura con 24001 en las páginas de las once secciones.

## Precio anunciado y precio de tienda

El [índice oficial](https://www.elcorteingles.es/catalogos-digitales/supermercado/) enlaza la [edición general](https://eci.contebio.com/catalogos/2026/eci/gc/ofertivos/supermercado/1216/) del 16 de diciembre de 2026 al 6 de enero de 2027. La portada especifica Península y Baleares y el folleto pide consultar la disponibilidad en tienda. Los enlaces de sus páginas apuntan a departamentos. No identifican referencias concretas.

El lector comprueba la edición, ambas cubiertas y la continuidad de las páginas. De cada bloque con precio por envase y por kilo o litro exige que las dos cantidades cuadren al céntimo. Para asociar un producto compara la marca, el nombre, las unidades del paquete, el peso o volumen y el peso escurrido cuando corresponde. Descarta los resultados ambiguos y no usa el precio antiguo para elegir entre dos candidatos.

- En las 40 páginas se leyeron 48 bloques que cumplían las restricciones. Se identificaron 27 referencias de forma unívoca. Las otras 21 quedaron sin asociar.
- Se reprodujeron las 20.471 referencias en PostgreSQL desechable. Se comprobó el resultado en modo de lectura y se aplicó dos veces en una transacción de prueba. Se verificaron las 27 fichas, su enlace y su caducidad el 7 de enero. El precio anunciado coincidió en las 27 con el último importe guardado. No se alteró ningún precio, fecha de tienda ni promoción. Se revirtió la transacción.
- Ejemplos comprobados en el [visor oficial](https://viewer.ipaper.io/el-corte-ingles/2026/eci/gc/ofertivos/supermercado/1216/ecisupermercado1226q2/) son la pizza Ristorante Prosciutto de 330 g a 3,95 € (página 30) y la garrafa de aceite de oliva virgen extra Carbonell de 5 l a 17,95 € (página 32).
- Cuando el importe coincide, la ficha enlaza la página del folleto y muestra su vigencia una sola vez. Si difiere se distingue el importe anunciado. El folleto no modifica el precio del plan ni la fecha de observación de la tienda.

Con la imagen de I28, `smart-basket-flyers eci URL` comprueba la edición publicada sin escribir. `--apply` guarda la referencia en `flyer` y `flyer_offer`. La lectura diaria es independiente del modelo de visión y solo opera si se configura `ECI_FLYER_URL` con una edición vigente. Hay que sustituir la URL al cambiar la edición. Una edición ya importada se muestra hasta el final de su vigencia aunque se desactive la lectura diaria.

## Imágenes y asignaciones

- Se encontraron siete imágenes blancas de Froiz, una de Alimerka y seis iconos de cámara de El Corte Inglés. Las secciones y los artículos genéricos descartan esos recursos antes de seleccionar una foto. Una ficha concreta nunca toma prestada la de otra referencia.
- No se recuperaron los cuatro originales desaparecidos de Alimerka entre 1.799 archivos históricos. Cuando la API detecta un 404 o 410, evita durante seis horas la redirección al mismo recurso. El estado se conserva en memoria por proceso.
- [La auditoría de asignaciones](../../scripts/check_catalog_reviews.py) distingue las 47 referencias pendientes en la cola y otras 52 pendientes fuera de ella. Entre las 99 hay 43 nombres que podrían agrupar alternativas y 67 casos con atributos desconocidos. Los grupos se solapan. Tres revisiones adicionales cuentan ya con una asignación posterior coincidente. Se comprobaron en modo de lectura y siguen sin cerrar.

## Lectura diaria

La auditoría de las lecturas 278 a 289 con `--current` separa los avisos de la tanda y las observaciones que siguen disponibles en el momento de la consulta. En la base de producción el día 27 había 91.656 referencias disponibles en las doce cadenas. De las 71.185 de las otras once se habían visto ese día 71.174. La fecha del precio se había actualizado en 71.184. Los datos de disponibilidad se refieren a las fuentes configuradas. En particular, los catálogos de Carrefour y Alcampo proceden de RadarSuper y Lidl y E.Leclerc aportan folletos.

| Fuente | Qué se pudo comprobar el 27 de diciembre |
| --- | --- |
| DIA | La categoría de dulces navideños pasó de 44 referencias disponibles en la base a 6 anunciadas y 6 leídas en la tienda. De las 38 ausentes, 37 ya habían dejado de estar disponibles. La [ficha de Hojaldrinas Mata de 400 g](https://www.dia.es/chocolates-y-golosinas/turrones-y-dulces-de-navidad/p/125266) indicaba «Agotado». El producto figuraba en la lectura del día 23 y faltaba en las cuatro siguientes. Se contrastaron 3.395 respuestas archivadas y la tienda en directo para 24001. |
| Carrefour | Se actualizaron los 9.874 precios activos de RadarSuper. En una comprobación independiente, la portada de ofertas respondió con HTTP 200 y el primer listado con HTTP 403. El lector suprime la segunda descarga de la portada y se detiene ante un rechazo. Se verificaron 56 promociones vigentes de los folletos Extra y Vinos para el hipermercado de León. El folleto 3×2 lo excluye. |
| Lidl | De los 335 artículos, 325 aparecieron en la lectura. Los diez restantes conservaban el precio habitual del folleto, nueve vistos el 13 y uno el 16. Al recuperar el precio se actualizaba también la fecha de observación. En la I28 se conserva la fecha original y el plazo de 21 días. |
| Aldi | El catálogo y la consulta semanal se contabilizan por separado. Un error en la segunda genera un aviso. No se repite una consulta rechazada. |

La auditoría comprobó 823 referencias sin URL de imagen original en esas once cadenas, incluidas 335 de Lidl y 202 de E.Leclerc. Ese recuento no mide las fotos visibles de los artículos genéricos, que pueden proceder de otra referencia de la misma ficha.

- [La comprobación de concurrencia](../../scripts/check_parallel_ingest.py) mide intervalos completos por origen y detecta nuevas lecturas tras un rechazo. Las ejecuciones 278 a 289 de la mañana, anteriores al despliegue de la I27, duraron 74 min 48,5 s en serie y completaron 11 de 12 cadenas. La 290 fue manual. La concurrencia real de la nueva versión sigue pendiente de la primera tanda programada.
- [La reproducción de formatos](../../scripts/check_radar_formats.py) verificó el contenido de 141 archivos de Carrefour y 125 de Alcampo. Se pudieron contrastar 7.654 de 10.452 referencias de Carrefour y 8.309 de 15.126 de Alcampo. Faltaban capturas de al menos 41 y 59 páginas enlazadas, respectivamente. Se excluyeron los precios que la fuente marcaba como históricos.

| Comparación con la lectura de la mañana | Carrefour 288 | Alcampo 289 |
| --- | ---: | ---: |
| Precios de venta actuales comprobados | 7.092 | 8.290 |
| Diferencias de precio de venta | 0 | 0 |
| Referencias con distinto formato o medida | 60 | 20 |
| Diferencias de precio por unidad de medida | 37 | 11 |

Las diferencias de medida son coherentes con correcciones de la I27 posteriores a aquella lectura. La siguiente captura completa permitirá comprobarlas sin deducir bajas ni cambios de precio a partir de páginas ausentes.

## Corrección verificada en producción

Tras guardar una copia se marcó como agotada la referencia 125266 de DIA en 24001 y se corrigieron las diez fechas de Lidl en una sola transacción. Cada precio de referencia coincidía con el del folleto y la fecha se confirmó en su respuesta archivada. Nueve procedían de la lectura 186 y uno de la 215. Se conservaron los importes, los intervalos de vigencia, las asociaciones y el historial. La API devolvió las diez fechas originales y la búsqueda de DIA dejó de ofrecer el producto agotado. La categoría de dulces quedó con seis referencias disponibles, todas vistas el día 27.

Después del ajuste había 91.655 referencias disponibles. De las 71.184 ajenas a El Corte Inglés, 71.174 tenían observación y precio del día. Las diez restantes eran los precios habituales retenidos de Lidl. La I28 corrige el adelanto de estas fechas en cada rotación. Para recuperar una ejecución antigua exige que coincidan el precio habitual, la zona, el producto y una única ejecución con respuesta archivada satisfactoria en el instante de la observación.

El servicio diario de Docker en el ordenador ejecuta el paquete instalado en su imagen. En PostgreSQL aislado se reprodujo la rotación del 28 de diciembre sin nuevas observaciones de las diez referencias. Con la imagen activa de la I27 se adelantaron diez fechas de precio y sus identificadores de lectura. Con el código de la I28 se adelantaron cero. Ambas versiones conservaron importes, intervalos e historial. La fecha de la última aparición del producto en la zona controla el plazo de 21 días y se mantuvo en ambas. Al simular el 4 y el 7 de enero sin nuevas apariciones quedaban respectivamente una y cero referencias disponibles.

## Validación local

Tras las correcciones de entrega, promociones y fechas de los folletos pasaron las 5.244 pruebas del servidor con PostgreSQL desechable y las comprobaciones de Ruff en 440 archivos. En la web pasaron la comprobación de tipos, la compilación, 611 pruebas unitarias y 61 recorridos en Chrome con datos simulados. El caso del folleto se comprobó también a 320 píxeles. Sigue pendiente la actualización completa de los precios de ECI por el proceso automático.

Se reprodujeron dos problemas en Chromium sin red. Con HTTP 200 y la misma zona, los espacios exteriores en «Envío a 24001» hacían fallar el selector. Al quitarlos se aceptaba el precio. También se comprobó que la cabecera podía cambiar antes de recibir el resultado de la petición. El lector tolera los espacios exteriores y espera la respuesta pendiente antes de consultar el catálogo.

El [ensayo del selector](../../scripts/check_eci_delivery.py) reproduce seis casos en Chromium sin red. Los dos POST publicitarios fallan en todos. Con HTTP 403 en el cambio de zona, tanto con la cabecera original como con 24001 anticipado, no se pide ninguna sección. Un HTTP 503 se registra como fallo del servicio y se distingue de una discrepancia de zona. Con HTTP 200 y un listado de 28224 se descarta el precio. Con HTTP 200 y un listado de 24001 se acepta tanto si el código se muestra antes de la respuesta como si aparece después. La cobertura se comprobó aparte en la web como invitado.

## Comparación a cualquier hora

El cálculo emplea el día vigente en León para aplicar los precios y descuentos. La lista prescinde del selector de fecha y descarta preferencias antiguas de día de compra. Las cadenas que el usuario elige participan en el plan y en los cambios de producto con independencia de sus horarios. Una compra en curso conserva los tickets al pasar la medianoche.
