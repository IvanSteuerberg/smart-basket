# I28 · Fiabilidad del catálogo de León

**27 a 29 de diciembre de 2026 · Iteración 28**

La [I27](i27-repetir-compra.md) llegó a producción desde [la PR 16](https://github.com/IvanSteuerberg/smart-basket/pull/16), en `2b5f91a`. La I28 conserva las doce cadenas. El Corte Inglés sigue en el catálogo, en las preferencias y en el cálculo de las compras. La I28 se desplegó desde las [PR 17](https://github.com/IvanSteuerberg/smart-basket/pull/17) y [18](https://github.com/IvanSteuerberg/smart-basket/pull/18). La lectura 291 se aplicó en producción desde un proceso temporal. Las [PR 19](https://github.com/IvanSteuerberg/smart-basket/pull/19) y [20](https://github.com/IvanSteuerberg/smart-basket/pull/20) desplegaron el modo temporal, la lectura diaria de capturas y el control de existencias.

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

El lector registra por separado los dos POST publicitarios solo cuando coinciden la ruta, el método, el tipo de petición y el estado 403, sin redirecciones. No reenvía ninguna petición. Mantiene la parada ante otros 403 del sitio en documentos, XHR y fetch y ante un 401 o 429. Si falla la entrega o el código de cualquier listado difiere, descarta todas las observaciones pendientes. Más tarde se completaron las once secciones en el navegador de invitado.

## Ingesta de León del 27 de diciembre

En la misma sesión de invitado que aceptó el 24001 se leyeron los listados visibles de las once secciones. En cada tramo se comprobó la cabecera de entrega y se contrastaron el número anunciado y las referencias distintas. Al reanudar, las últimas 24 referencias coincidieron con las primeras del tramo siguiente. Se guardaron 29 fragmentos de datos de producto sin credenciales ni datos de sesión.

| Sección | Referencias distintas | Páginas |
| --- | ---: | ---: |
| Frescos | 2.588 | 108 |
| Alimentación General | 4.210 | 176 |
| Desayunos, dulces y pan | 3.556 | 149 |
| Lácteos | 809 | 34 |
| Congelados | 510 | 22 |
| Nutrición y bienestar | 1.115 | 47 |
| Bebidas | 2.966 | 124 |
| Bebés | 276 | 12 |
| Cuidado personal y belleza | 1.395 | 59 |
| Droguería y limpieza | 1.307 | 55 |
| Mascotas | 2.159 | 90 |
| **Total por sección** | **20.891** | **876** |

Al eliminar 102 apariciones compartidas entre secciones quedaron 20.789 referencias, todas con precio y sin importes contradictorios para una misma referencia. La ejecución 291 terminó a las 15:01 con cero errores. Se usó como hora común la primera captura, a las 14:20 en León. La operación se hizo desde un proceso temporal con la base y el volumen de producción. El cambio del lector diario está en la rama de trabajo y queda por comprobar su primer recorrido desatendido.

De las 20.471 disponibles el día 23 se repiten 15.204. Entre estas, 12.820 conservan el importe y 2.384 lo cambian. La comparación entre zonas no permite atribuir los cambios al paso del tiempo. Se incorporaron 5.119 referencias nuevas y volvieron 466 antiguas. Las 5.267 ausentes dejaron de ofrecerse sin borrar su historial. Entre ellas estaban las cuatro que acababan de clasificarse. Se iniciaron intervalos de precio de León aun cuando coincidía el importe.

Al terminar la lectura había 15.641 referencias con equivalencia para la comparación y 5.148 por clasificar. La consulta de catálogo en la rama permite encontrar una referencia por nombre o cadena aunque no tenga todavía equivalencia ni sección común. Las alternativas siguen exigiendo correspondencia. De nueve fotos ausentes se recuperaron tres a partir de las fichas de los propios productos. Se recuperaron las 5.571 copias que faltaban en la caché. Las 20.783 referencias que ofrecían URL de imagen tienen copia local y se conservaron las seis sin imagen de origen.

La comprobación posterior cotejó los 20.789 códigos, importes y fechas con los fragmentos. Las 15.670 referencias que ya tenían histórico comenzaron un intervalo de León. El contador de la cadena en producción devuelve 20.789 y el listado instalado, 15.641. Contra la misma base en modo de lectura, la consulta corregida devuelve 20.789, y la ficha de una referencia sin equivalencia devuelve cero alternativas.

Conforme a la decisión 0034, se preparó un lote de clasificación sin recurrir a la API de pago. Una referencia ya tenía una revisión reciente. Las otras 5.147 dieron lugar a 5.141 preguntas distintas de primera ronda. Quedaron reservadas para el libro de respuestas con la marca `offline-queue`, sin asignación, durante el plazo habitual de 14 días si el nombre se mantiene. El proceso de la rama con `--answers` puede leerlas inmediatamente. La reserva de esta lectura se identifica por `37066da2-8b87-4593-8688-d02200970eb7`. Al comprobar ambas colas se encontraron 5.147 referencias en la de trabajo por lotes y cero en la de pago para ECI.

Al generar dos veces las preguntas iniciales variaron 26 de las 5.141 listas de opciones. En 18 cambió el orden y en ocho también el conjunto ofrecido. Se estabilizó la suma de pesos de las palabras y se desempata por el identificador de ficha. Se conserva cada respuesta por la pregunta exacta. Las preguntas que cambian se vuelven a evaluar. Al retirar una reserva, la orden de deshacer debe conservar cualquier clasificación posterior.

En el primer lote, 51 rechazos tenían como explicación el texto de una elección de categoría. Al aparecer una ficha nueva durante la ejecución se reiniciaba la búsqueda de categoría en vez de comparar identidades. La respuesta de categoría no incluía la decisión de unir o crear una ficha. Se reabrieron las 51 revisiones con coincidencia literal y se mantuvieron las asignaciones válidas. En la siguiente simulación, con la misma selección de 418 equivalencias, dejaron de constar como rechazos otras 211 elecciones de categoría. Cada caso debe superar la comparación con la ficha nueva.

En siete fichas nuevas, la única referencia se vendía por envase sin indicar peso ni volumen. La ficha heredaba el kilo o el litro de la categoría, incluso en accesorios de acuario. Se corrigieron las siete unidades y la inicialización de fichas nuevas. En la prueba del recomendador, una bandeja para gato, un termocalentador y un faro decorativo se cubrieron con un envase de cada uno por 115,55 euros.

El libro de respuestas local compartía el transporte de la API. El registro de uso anotaba tanto consultas resueltas localmente como preguntas pendientes. Se apartaron en una copia verificable las 105.733 anotaciones generadas por este lote, todas con cero tokens. En la vista de BI del día 27 quedaron las 299 peticiones de Haiku y 12 de Opus realizadas para la entrada de catálogo antes de las 06:32. Se conservaron los 1.054.639 tokens de entrada, 189.305 de salida y 0,652926 dólares de coste estimado. El transporte distingue ahora el libro local de las peticiones a un proveedor.

La captura de León se fechó a las 14:20:40 y su importación empezó a las 14:59:03. Las 20.789 observaciones preceden al proceso que las guardó. Para comprobar bajas y ofertas vencidas también se tienen en cuenta la zona y el identificador de la lectura. Al comparar ambas versiones en modo de lectura, el vigilante instalado proponía cuatro bajadas, tres subidas y 25 posibles reducciones de contenido. Todas comparaban con la zona anterior. El de la rama dejó esas comparaciones fuera y conservó el histórico.

El 28 se cerraron las 415 revisiones que faltaban. Se asignaron 163 referencias a fichas existentes, se crearon 249 y tres quedaron sin asignar. La ejecución final `0b6f7336-69fe-4f65-929b-955c4f96d01c` terminó sin errores. Al descontar las revisiones repetidas, el libro reunió 5.145 decisiones finales, 3.887 asignaciones y 1.258 casos sin asociación. Otros tres artículos se habían revisado por separado. De los 5.148 iniciales se incorporaron 3.890. Quedaron 1.019 con datos insuficientes y 239 sin una unión segura. Se verificaron ambas colas de ECI vacías. Los casos sin asignación conservan la revisión y el plazo habitual si el nombre sigue igual.

En producción, 19.531 de las 20.789 referencias de León tienen equivalencia. La versión instalada solo lista esas 19.531. Con la misma base, la rama muestra las 20.789 al ordenar por nombre, popularidad o precio. La búsqueda de «Hummus paté de garbanzos LA CUNA» devolvió su ficha por 5,90 euros sin ofrecer sustitutos. Los 20.789 códigos y precios y las fechas siguen coincidiendo con la captura.

En el lote aparecieron cuatro botellas de caldo que el supermercado anunciaba como «950 cl». El fabricante indica 950 ml en los caldos de [ave con sofrito](https://elpaeller.com/products/caldo-de-ave-a-lena-con-sofrito), [pollo y verduras](https://elpaeller.com/products/caldo-de-pollo-y-verduras-a-lena), [verduras](https://elpaeller.com/products/caldo-de-verduras-a-lena-con-sofrito) y [buey](https://elpaeller.com/products/caldo-de-buey-a-lena-caja-6-uds-copia). Al comparar las dos versiones del lector sobre el catálogo archivado cambiaron únicamente las cuatro botellas. Se ajustaron la cantidad y el precio por litro en producción. Se mantuvieron el texto de la tienda, los importes de venta de 4,35 y 7,19 euros y la fecha de la lectura.

Se contrastó el tamaño leído con el precio por kilo o litro del listado. Algunas ratios extremas provenían de errores en el precio unitario publicado. Se conservaron las cantidades de los envases cuando deducirlas del precio unitario habría supuesto centenares de kilos. Se repararon once formatos adicionales en producción. Cuatro batidos indicaban 17 o 35 g de proteína y sus botellas contenían 250 o 500 ml. En dos tartares se tomó el peso de la carne (160 y 170 g) que aparecía antes de los complementos. En el [tarrito de mango de Hero](https://latiendahero.es/products/tarrito-hero-solo-bio-multifrutas-con-mango) se confirmaron los 120 g del fabricante con el precio unitario del listado. Otras cuatro referencias recuperaron el peso impreso en el envase. El ensayo sobre las 20.789 referencias limitó los efectos de este segundo ajuste a las once previstas. Se conservaron los precios de venta y las fechas de las once observaciones actuales y los siete intervalos anteriores. Se recalculó el precio por unidad de medida de seis intervalos y el séptimo ya era correcto.

En la prueba de compra se pidió un paquete de nueve latas de 33 cl y una bandeja de alcachofas de 190 g. La ficha de [Coca-Cola Light](https://www.elcorteingles.es/supermercado/B001018622500991-coca-cola-light-refresco-de-cola-sin-azucar-sin-calorias-pack-9-latas-33-cl/) indicaba 8,65 € por litro. Al añadir el paquete, la cesta vacía pasó a 8,65 € y volvió a cero al retirarlo. El recomendador calculó 8,65 € por 2,97 litros y 3,75 € por las [alcachofas](https://www.elcorteingles.es/supermercado/B001018021801289-alsur-alcachofas-a-la-parrilla-en-mitades-bandeja-190-g-neto-escurrido/). El plan de prueba costó 12,40 € en una tienda y no dejó líneas sin cubrir. No se cursó un pedido ni se registró una compra.

Al comprobar las asignaciones se detectó una correa cuyo peso correspondía al límite del perro y siete collares que declaraban la cantidad de un componente. Se revisó la lectura por unidad. En producción cinco ya se comparaban por pieza y en los otros tres cambió el precio unitario. Las ocho referencias dejaron de ofrecer el peso como medida alternativa. La comparación de la última versión con la de los caldos encontró únicamente los once ajustes anteriores y estos ocho accesorios.

En otra comprobación se encontraron 16 accesorios para mascotas vendidos por unidad. Los comederos, platos, tolvas y bebederos indicaban su capacidad. El palo de juego Super Flexi indicaba «27,50 cl» y las otras dos variantes, 27,50 cm. Las 16 direcciones de producto terminaban en `-1-unidad/`. La comparación de lecturas difirió solo en esas 16 referencias. Se repararon sus medidas y el precio por unidad de venta y se actualizaron cuatro fichas exclusivas de ECI. Los precios de venta y las fechas permanecieron iguales. Una prueba con el juguete, el bebedero de 100 ml y la tolva de 1,6 l devolvió una pieza de cada por 20,00 euros.

El reconciliador cerró 36 revisiones verificadas con su registro de deshacer. De las 33 de ECI, 31 ya contaban con asignación e historial concordante. Las dos restantes se resolvieron al comprobar las presentaciones. El [panettone Lindt](https://www.elcorteingles.es/supermercado/B001020677002873-lindt-panettone-de-chocolate-estuche-1-kg/) declara 1 kg en el envase y 1.000 g netos en la ficha. El precio unitario mostrado implicaba 750 g. Las copitas de mojito de Nordwik se venden en estuches de cuatro, con 380 ml en ECI y [4 × 70 g en Alcampo](https://www.compraonline.alcampo.es/products/nordwik-copitas-de-sorbete-de-helado-de-mojito-4-x-70-g/741648). Se conservan las medidas originales y se compara por número de copitas. Al solicitar cuatro, la API devolvió un estuche por 4,15 euros en ECI y otro por 3,99 en Alcampo en dos pruebas separadas. Además se corrigió el nombre de la ficha exclusiva de los [polvorones con pepitas de chocolate](https://www.elcorteingles.es/supermercado/B001020619400623-dona-jimena-polvorones-con-pepitas-de-chocolate-estuche-250-g/). La almendra aparecía entre las posibles trazas. Las otras tres revisiones cerradas eran dos quesos de Aldi y un pan de Alcampo.

Tras el ajuste de las medidas se pidió un litro de batido de chocolate y 320 g de tartar en el modo de prueba. El recomendador seleccionó dos botellas de 500 ml por 8,30 euros y dos bandejas de 160 g por 22,43 euros. Aplicó la segunda bandeja a 7,48 euros. La cesta sumó 30,73 euros en una tienda y cubrió las cantidades exactas.

Tras los cambios de ingesta, cola de clasificación y búsqueda pasaron las 5.294 pruebas del servidor, las verificaciones de Ruff y los ocho casos de Chromium sin red.

El proceso diario arranca a las 05:07 de Madrid. Con la rama de trabajo y la escritura desactivada, el proceso leyó las 20.789 referencias de los 29 fragmentos del día sin contactar con la tienda. Si no existen capturas del día, se abre el navegador de invitado. La prueba con archivos no verifica la próxima selección del código postal en una sesión nueva.

El 28 se ensayó la preparación de una lectura mediante `--stage-captures` (instrucciones en el [README](../../README.md)). La orden valida una copia en el volumen del proceso diario y la deja disponible con un cambio de nombre del directorio. Se reprodujo el día 27 en un contenedor sin red ni base de datos. El proceso recibió las 20.789 referencias con la hora de la primera observación y rechazó una segunda carga. Con el reloj del día 28 rechazó los mismos archivos por antigüedad. La obtención de esos archivos desde una sesión de invitado sigue siendo independiente de la tarea programada.

Los dos lectores conservan una foto que falte en la primera aparición de un producto y esté en la segunda. Ambos interrumpen la lectura completa ante dos precios de venta diferentes para la misma referencia.

Hay dos problemas independientes. El proceso automático recibió el 403 durante la selección del destino, antes de pedir el catálogo. En una lectura aceptada, el límite de 160 páginas habría omitido los últimos 370 productos de Alimentación General. El nuevo lector recorre las páginas anunciadas dentro de un límite de seguridad de 500, navega por los documentos de la tienda y descarta la lectura completa si falla una sección. La web y el proceso automático partieron de sesiones distintas. Falta evidencia para explicar por qué el servidor trató de forma distinta la selección de entrega.

## Comprobaciones del 28 de diciembre

### Marca Bebé y selección por etiqueta

Se corrigieron en producción ocho referencias agrupadas en seis fichas que figuraban en alimentación infantil. Siete fotos confirmaron la marca de los tarros de fruta para untar de 230 g. La octava referencia es el surtido de E.Leclerc y conserva «Mermelada 0% (varias variedades)» sin elegir una fruta. Se revisó el uso del producto en la familia de destino y se recalcularon sus filtros. Se comprobó primero la reversión de la operación. Tras aplicarla se compararon las filas de precios y de asignación con la copia previa. Se mantuvieron los importes, las fechas y las equivalencias de producto.

Al revisar las etiquetas se encontró que la extracción agrupaba «sin azúcar» y «sin azúcares añadidos». La [Comisión Europea](https://food.ec.europa.eu/food-safety/labelling-and-nutrition/nutrition-and-health-claims/nutrition-claims_en) distingue esas dos declaraciones. En la lectura previa a la corrección de los tarros había 1.531 referencias disponibles de once cadenas con la segunda indicación etiquetadas como la primera. El recuento corresponde al campo de la base de datos. El filtro general de la interfaz ofrece otras opciones.

En la rama se distinguen ambas declaraciones en la ingesta, las variantes de la lista, la comprobación de fusiones de fichas y la elección de artículos. Para los requisitos explícitos de azúcar, gluten o lactosa, se vuelve a revisar el nombre o envase que declara la tienda antes de aceptar una propuesta guardada. Un nombre genérico de la ficha no demuestra que todos sus productos lo declaren.

Se reprodujeron 110 peticiones con las 12 zonas y 11 categorías de la base real, sin guardar compras. Las 33 comparaciones entre frases equivalentes devolvieron los mismos identificadores. «Jamón cocido (mirar q no lleve lactosa)» recuperó los mismos 50 nombres que «jamón cocido sin lactosa» y «sin gluten ni lactosa» recuperó siete. Para mermelada, de 99 nombres que antes podían responder a «sin azúcar», cinco llevaban esa declaración. «Sin azúcares añadidos» recuperó otros 53. Estos recuentos se refieren a los nombres de las opciones, sin inferir propiedades nutricionales de los productos. Los cambios de código se ensayaron en local.

### Coste de las consultas y fiabilidad del lector

La [comparación de modelos](../../experiments/llm-benchmark/README.md) reproduce las respuestas de las suscripciones y calcula distintos consumos. El lector de estanterías está activo en la API y consulta primero las lecturas anteriores. En una hora de pruebas del 25 de diciembre coincidieron 48 líneas nuevas con 13 llamadas para interpretarlas, 120 para valorar los productos y 58 para comprobar la selección. La simulación permite separar esas lecturas de las que ya están guardadas y de la vía de interpretación anterior.

### Envases de El Corte Inglés y orden de las alternativas

En la segunda revisión se cotejaron 57 diferencias de unidad con el texto del envase. Diez referencias tenían datos suficientes para pedir otra valoración de la asociación y dos quedaron pendientes por diferencias de formato o composición. Se ensayó la reversión antes de asociar las otras ocho en producción. Los importes de venta y sus fechas no cambiaron. Los seis huevos de 6,90 € se comparan a 1,15 € por unidad y los 15 empapadores de 6,79 € a 0,4527 € por unidad. Así, en la lectura 291 se pudieron asociar 3.898 de las 5.148 referencias iniciales. De las 20.789 en venta, 19.539 tenían ficha y 1.250 seguían sin equivalencia fiable.

En el lector de la rama se corrigió el cálculo que ordena productos antes de enviarlos a valorar. Se dividía el precio del paquete por la cantidad de una sola pieza. Doce latas de 33 cl por 10,80 € pasaron de 32,73 a 2,73 €/l. Se comprobó el cálculo para los 7.229 paquetes de las doce cadenas sobre 90.493 referencias. En 7.206 el precio unitario publicado y el calculado coinciden al admitir el redondeo a céntimos. En los otros 23 la diferencia máxima fue del 2,87 %. Se conservaron los precios publicados. En 13 de 14 búsquedas varió el conjunto de candidatos. Este recuento no determina qué cesta fue mejor.

Al repetir la prueba con las mismas 1.026 opciones y sus nuevos formatos, cambiaron 21 de los 29 grupos de entrada. Tras la comprobación de etiquetas y una última revisión de Terra, la media de las 16 líneas fue 0,9643 con Terra y 0,9370 con Luna. La comparación incluye la variabilidad de una lectura nueva. La versión local diferencia el texto ya interpretado de las notas de sus productos. Así se pueden renovar las notas la próxima vez que se pida un artículo sin repetir la lectura de la línea.

### Comparación de precios y promociones

A las 04:20, antes de la lectura de la mañana, se reprodujeron los mismos 134 saltos de precio con las dos versiones del vigilante. La comparación de precios y movimientos exige ahora la misma ficha, unidad y cantidad total. Se descartan las zonas sin disponibilidad y se cuenta también a las cadenas que mantuvieron el precio. En el paquete de doce latas de Heineken de 33 cl por 10,89 €, la mediana de referencia pasó de 1,85 € a 9,35 € al comparar solo los 3,96 litros. Las cadenas con movimientos en la misma dirección pasaron de cuatro a una.

Cambiaron los indicios en 104 de los 134 casos. En quince desapareció la opción de alertar. En las 104 parejas, Terra pasó de proponer 52 alertas a 40 y Luna de 53 a 40. También se retiraron once atribuciones de promoción al precio anterior que se basaban en el solapamiento de fechas pese a que el importe anunciado era otro. En 27 descuentos se confirmaron los dos precios con una promoción del mismo producto y zona, vigente tanto en la fecha de observación como en la de comprobación.

Con estas últimas pruebas, Terra y Luna propusieron las mismas 48 alertas, 71 revisiones y quince descartes en los 134 casos. Se modificaron las pruebas disponibles tras ver los primeros resultados. La coincidencia en esta muestra no mide los aciertos en casos nuevos. No se publicaron alertas. La [simulación](../../experiments/llm-benchmark/README.md) separa ahora las consultas escritas del antiguo menú de acciones y permite sustituir los consumos de las mañanas con una consulta de solo lectura.

## Comprobaciones del 29 de diciembre

### Resultado de las ofertas anunciadas

Se cotejó la [lista publicada el 24](../prediccion-precios/2026-12-24.csv) con las referencias, precios, fechas y proporciones esperadas de la base. Coincidieron las 1.473 filas. De las que vencían el día 27 se compararon los siguientes precios. El criterio publicado exige una subida de al menos el 5 %.

| Cadena | Publicadas | Comparables | Subieron | Sin cambio relevante | Retiradas o con formato distinto |
| --- | ---: | ---: | ---: | ---: | ---: |
| Aldi | 102 | 34 | 27 | 7 | 68 |
| Froiz | 12 | 12 | 0 | 12 | 0 |
| Gadis | 2 | 1 | 1 | 0 | 1 |

En Aldi subió el 79,4 % de las comparables, frente al 74,6 % previsto. En Froiz el resultado quedó por debajo del umbral de fallo del 50 %. La muestra de doce no alcanza el mínimo de 30 para silenciar los avisos de una cadena. En Gadis una sola comparación no permite generalizar. Las cuatro ofertas de Gadis posteriores a la publicación suman tres subidas y un precio estable y se dejan fuera del recuento anterior.

### Precios temporales y rebajas

Al vencer la oferta, el calendario restablece el precio habitual sin renovar la fecha de observación. En 76 de las 120 previsiones que vencían el día 27 había ocurrido así antes de la primera lectura. El aguacate Dole de Froiz se vio a 3,99 € antes y después. Entre medianoche y las 05:23 constó el precio de referencia de 5,49 €. La API anterior mostraba una rebaja de 5,49 a 3,99 €.

En la versión local, una referencia de medianoche que sustituye la primera lectura de la zona se conserva en el historial y queda fuera de las comparaciones. Para los periodos antiguos, la comprobación de lecturas intermedias se hace por cadena y zona. En 63 fichas de la muestra se pasó de 27 señales de rebaja a cinco. En 19 de las 22 retiradas coincidían los importes observados antes y después. En el vigilante, el filtro de vigencia y disponibilidad también retiró el supuesto salto del rulo de queso fresco con papaya de Lidl y dos anomalías de precio por unidad antes de la ingesta.

### Proceso diario

El día 28 terminaron once de las doce lecturas. El Corte Inglés devolvió HTTP 403 durante la carga inicial y se mantuvo el catálogo de León de la ejecución 291. Carrefour incorporó 10.453 referencias, con un HTTP 403 en las ofertas y un producto omitido por nombre o precio no válido. El proceso terminó a las 06:28. La mañana del 29 el servicio seguía vivo, pero faltaba la ejecución prevista. Tras comprobar la marca y la base de datos se reinició únicamente el trabajador a las 09:46. El código local limita la espera del programador entre comprobaciones del reloj. Se mantiene la hora programada y el margen de doce horas.

### Rutas desde el centro de León

Desde el punto de prueba (42,5987, −5,5703) la matriz de Valhalla en coche daba catorce regresos y ninguna salida. Al pedir los trayectos por separado se obtenían las catorce salidas. En la rama local, cuando falta un sentido entero, se repite la consulta de la matriz ampliando a 75 m la búsqueda de vías en ese extremo del origen. Solo se rellenan los tiempos ausentes que devuelve el motor. Se recuperaron las catorce salidas y se conservaron los regresos, los trayectos entre tiendas y las rutas a pie. La prueba de compra con cuatro referencias sumó 28,48 € en El Corte Inglés, Froiz y Alcampo.

### Segunda página de DIA

En la lectura 304 la categoría L2229 declaró 22 productos. La segunda página devolvió HTTP 200 con el mismo contenido de la primera, incluida su numeración. Las dos referencias esperadas también figuraban en otras categorías y se actualizaron por esa vía. La lectura quedó parcial con 5.320 productos y ocho referencias anteriores conservadas.

El adaptador local permite una única repetición de la petición a la misma URL si coinciden categoría, código postal y contenido de la página HTML anterior. La reproducción con los datos del 29 señaló la página equivocada y mantuvo 20 de 22. Con una segunda página válida de control se recuperaron los 22. Un rechazo HTTP detiene la lectura de la categoría.

### Fallo de ECI antes del formulario

Las ejecuciones 299 y 311 registraron un HTTP 403 en una petición XHR durante la preparación de la página, antes de abrir el selector. El 24001 del error guardado corresponde al destino de la tarea. En estas dos ejecuciones el lector aún no había enviado el código. Los mensajes de producción no permiten recuperar la ruta rechazada. El rechazo del 27 tras enviar el código fue distinto y sí identificó la petición de entrega.

El 29 a las 13 h se repitió la prueba de 24001 con Chromium y el código de la rama en un contenedor aislado de la base de datos. La portada devolvió HTTP 200 para 28224. El lector separó dos POST publicitarios fallidos y registró HTTP 403 en el GET de `/api/food-firefly/set-delivery-cp/` durante la confirmación. Se recogieron cero productos. La prueba identifica la petición rechazada, pero no la causa de la respuesta ni el motivo de los fallos anteriores.

El diagnóstico local registra el método, la fase, el tipo de petición y si hubo redirección. Usa nombres fijos para las rutas conocidas y agrupa el resto por servicio. Omite direcciones, parámetros y cuerpos. No se amplían las excepciones para publicidad ni se reintentan denegaciones. La segunda respuesta de atención al cliente se refería a una aplicación móvil. Sigue sin haber una explicación técnica de la web.

### Comprobación independiente de la vigilancia

Se cerraron los criterios antes de la comparación. Al acabar las doce lecturas quedaban 139 movimientos en la ventana del detector y once precios recién cambiados. Se excluyó una referencia ya examinada. Las diez restantes se presentaron por separado a Terra y Luna, con el texto del vigilante y sin decisiones anteriores. Hubo nueve subidas y una bajada.

Ambos propusieron cuatro alertas y seis revisiones. Las cuatro alertas se refieren a merluza. Se cotejaron los diez precios con sus intervalos anteriores y el respaldo de cada alerta con los movimientos de otras cadenas. Dos alertas proceden de una misma pareja de artículos de Gadis y Froiz. La muestra no incluye una rebaja respaldada por ambos precios de la promoción. La coincidencia no acredita la precisión y el ensayo no publicó avisos.

### Presupuesto y fallo de saldo

El proveedor de producción rechazó las 74 peticiones iniciales de catálogo por falta de saldo. No se contabiliza la mañana como ejecución gratuita ni se usa para rebajar la estimación. El cliente de la rama recuerda el rechazo durante cinco minutos. Las peticiones que ya estaban en curso pueden terminar y las que aún no salieron fallan localmente, sin registrar llamadas ficticias. Cada cliente nuevo parte sin ese estado.

Las cuatro mañanas completas anteriores sumaron 332 decisiones de catálogo. En el [simulador](../../experiments/llm-benchmark/README.md) se sustituyó el trabajo de catálogo de cada día por una cantidad fija de productos, usando el mayor coste medio por producto de esas mañanas. El escenario a 31 días mantiene 25 peticiones escritas y 25 líneas nuevas al día, 100 renovaciones en el mes, margen del 10 % en entrada y del 25 % en salida. Luna se ocupa de variaciones de precio y Terra del resto. Con el máximo diario observado para las demás tareas y una ejecución extra del vigilante, 74 productos diarios supondrían 124,47 USD y 25 supondrían 83,63 USD. El límite de 90 USD del ensayo se alcanza entre 32 y 33. Se trata de una simulación sin cambios de proveedor ni activación de crédito.

### Ensayo local de las 74 referencias

Las 74 propuestas que el proveedor no llegó a procesar se reprodujeron con el libro de respuestas de la decisión 0034. Las rondas de clasificación y revisión con Astra 6.3 reunieron 224 respuestas, incluidas las preguntas iniciales y las que cambiaron al aparecer nuevas fichas o ajustar el formato. Las escrituras del ensayo se limitaron a tablas temporales y se deshicieron. De los 74 productos, 37 encajaron en fichas existentes y 19 dieron lugar a propuestas de ficha nueva. Diecisiete quedaron sin un atributo necesario y una paleta ibérica se vendía por peso mientras la ficha comparaba unidades. El resultado es una propuesta para revisión y no se incorporó al catálogo activo.

En Alimerka la etiqueta de un café indicaba 16 cápsulas por caja y tres cajas. Antes se dividían 10,99 € entre tres y la oferta se descartaba por la diferencia con el precio habitual de una cápsula. Tras dividir entre 48 se obtuvo 0,2290 € por cápsula y se recuperó la equivalencia del espresso intenso. Se conserva el precio del lote.

### Ritmo de lectura de folletos

En la mañana del día 28 el mismo proveedor sirvió 103 documentos en 39 minutos con 33 respuestas HTTP 429. Las 101 imágenes se descargaron sin ese aviso. La versión local deja al menos 25 segundos entre documentos tras detectar el límite en la misma sesión, incluso al cambiar de cadena. Se descuenta el tiempo consumido en la imagen y en otras tareas. Se mantuvieron los controles de vigencia y los reintentos acotados del lector. Es una medida ensayada con respuestas simuladas, pendiente de verificar en uso diario.

### Cierre de la mañana del día 29

El proceso recuperado acabó a las 11:29 de Madrid. La auditoría de las lecturas 304 a 315 registró tres fuentes en paralelo como máximo, sin repeticiones. En 38 minutos y 46 segundos se completaron diez catálogos, DIA quedó parcial y ECI falló. Carrefour completó el listado con dos incidencias. Se omitió un precio o nombre inválido y su consulta de ofertas devolvió HTTP 403. Se revisaron 19 folletos y se conservaron 87 páginas con la misma imagen. Un folleto de Carrefour y otro de Alcampo no se pudieron completar por HTTP 429. Se cotejaron tres previsiones del día 28 y se anotaron trece nuevas. Subió la de Froiz y una de las dos de Gadis.

Al cierre había 91.843 referencias disponibles con precio. De ellas 70.798 se habían observado en el catálogo, 105 procedían de folletos con fecha del día y 20.940 conservaban una fecha anterior, incluidas las 20.789 de ECI. Había 90.421 referencias con ficha y 1.422 sin ella. De estas últimas, 74 estaban listas para clasificación y 1.348 en espera de revisión posterior. En la cola de revisión específica figuraban 33 casos, nueve ya concordantes y 24 sin resolver. Se verificaron 88.306 copias locales de imágenes, 2.774 enlaces externos, 759 referencias sin origen y cuatro sin copia en Alimerka.

La falta de saldo también afectó a las 200 decisiones del vigilante. Las reglas de respaldo propusieron 191 revisiones, ocho posibles errores de promoción y una alerta de ingesta. No se repitió la ejecución. La alerta comparaba los productos leídos con una mediana de lecturas y los llamaba productos activos. La versión local identifica la lectura fallida sin presentar el catálogo conservado como una baja del 100 %.

Siete descuentos sospechosos de ECI pertenecían a artículos retirados. La versión local exige que el artículo siga activo y descarta ofertas que solo afecten a zonas donde conste que ya no está disponible. Queda el saco de pienso Eukanuba de 12 kg. El fragmento de mascotas del día 27 recoge 10,15 €, precio anterior de 49,99 € y 0,85 €/kg. Los importes son coherentes entre sí y se mantienen con su fecha original. La exportación del catálogo activo coincidió en 104.919 asignaciones y 961.310 valores de características, incluido el surtido retirado.

## Funcionamiento temporal sin la API de Anthropic

Se preparó [una configuración opcional](../../compose.rules.yaml) para interpretar listas y vigilar precios mediante reglas mientras se espera la clave de OpenAI. Se ensayó la lectura de leche, arroz, huevos y manzanas con sus cantidades. Las ediciones conversacionales, la selección de productos mediante un modelo y la lectura visual de folletos pierden esa asistencia. El cálculo de la cesta y el lector independiente del folleto de El Corte Inglés se mantienen.

Después de la ingesta, esta configuración genera un lote de preguntas sobre las referencias que siguen sin clasificar. La suscripción se usa en una sesión local supervisada. La prueba en modo de solo lectura recuperó las 74 preguntas iniciales del día 29 y las 74 coincidieron con respuestas guardadas. Se comprobó que la repetición conserva la revisión en curso. El [procedimiento](../../README.md#run-without-anthropic) permite revisar el resultado antes de aplicar cambios. El 29 de diciembre se activó en producción. La API y el proceso diario arrancan con reglas y sin clave de Anthropic.

## Comparación con DeepSeek Flash en Go 2

En las 16 líneas de compra y 1.026 opciones del ensayo de selección, con los envases corregidos y la revisión final de Terra, la puntuación media por línea fue 0,9643 con Terra, 0,9370 con Luna y 0,8948 con DeepSeek. Este último aceptó 14 opciones rechazadas por la referencia, frente a ocho en cada una de las otras dos rutas. La medida compara las mejores opciones por cadena y da crédito parcial en los empates. El ensayo conserva los mismos candidatos y no mide la recuperación de productos.

En la [prueba de precios](../../experiments/llm-benchmark/README.md) los tres modelos propusieron las mismas cuatro alertas. DeepSeek descartó la subida de las sardinillas de Alcampo como probable fin de promoción, sin confirmación documental. Terra y Luna la remitieron a revisión. El ensayo se hizo fuera de producción.

## Disponibilidad de ECI en el 24001 el 29 de diciembre

La sesión de invitado conserva el destino dos días después. La sesión nueva recibe un 403 al cambiarlo. En el control para 28001 falló la apertura del selector antes de enviar el código. El 28224 de inicio no requiere el cambio. La ficha de un agotado conserva su precio. El lector conserva esa referencia en el recuento y excluye la oferta de la compra. Si dos apariciones discrepan, prevalece la falta de existencias.

La lectura 316 usó 32 fragmentos del día, recogidos entre las 13:48 y las 14:12 de Madrid. Las 875 páginas de las once secciones reunieron 20.873 referencias antes de descontar las compartidas entre secciones. El ensayo y la importación terminaron sin errores. Se registraron 92 cambios de precio en 20.771 referencias únicas. Las 18.784 disponibles tienen el precio observado en la lectura. Ninguna de las 1.987 agotadas renovó el precio. En doce casos la ficha repetida discrepaba en las existencias.

El [receptor local](../../scripts/eci_guest_inbox.md) admite signos de comparación en las etiquetas de peso para perros y comprueba la cobertura global. Tres fichas de detalle aportaron fotos que el listado omitía. Se verificaron 18.778 copias locales. En otras cinco fichas la propia tienda muestra una imagen genérica y una sexta devuelve una página de error. Se conserva la foto conocida cuando el nombre, el enlace y el formato siguen siendo idénticos para la misma referencia.

La revisión del primer lote de 74 referencias dejó 44 asignaciones confirmadas, doce a fichas nuevas. Se cerraron diez revisiones que ya concordaban con el catálogo, con registro para revertirlas. El lote de tres cajas de 16 cápsulas mantiene los 10,99 € observados y se compara por 48 cápsulas. El vigilante ejecutó 200 decisiones por reglas tras la lectura de León. Se actualizaron los indicadores de los tres últimos días.

### Revisión del catálogo tras la lectura 316

Se reprodujeron las 52 referencias de la cola diaria con la suscripción. Las 35 propuestas pasaron por una revisión de etiqueta, unidad de venta y precios comparables. Se aplicaron 15 equivalencias, trece de ECI y dos de otras cadenas. Ocho requirieron una ficha nueva. Se comprobaron en la base las 59 asignaciones de los dos lotes.

Al terminar había 89.838 referencias disponibles con precio en las doce cadenas. En 89.687 constaba la observación del día y 88.584 tenían ficha común. De las 1.254 sin equivalencia, 37 seguían en la cola inmediata y 1.217 contaban con una revisión reciente sin asignación. La cola específica de 23 revisiones se solapa con estos grupos. Ninguna de las 23 tenía una coincidencia posterior que permitiera cerrarla automáticamente.

### Qué quedó sin equivalencia y por qué

La prueba aislada desde la portada del supermercado devolvió HTTP 200 con 28224 y, al confirmar el valor exacto 24001, HTTP 403 en el GET de entrega. La cabecera no cambió. Se descartó la entrada por la sección de alimentación como causa suficiente. Se reprodujo el paso de los 32 fragmentos reales por el receptor local en una carpeta temporal y se obtuvo el mismo catálogo.

Se revisaron las referencias con otra presentación de igual nombre, los formatos de campañas anteriores y los casos apartados por un filtro de tres veces la mediana añadido en el ensayo. La regla del catálogo permite un factor de seis. Se aplicó la regla existente junto con la comprobación de la etiqueta, el envase y la unidad. Se recuperaron 31 correspondencias, 21 de ECI. Se verificaron las 105.009 asignaciones de la copia exportada.

De 89.838 referencias disponibles, 88.615 tienen ficha común. De las 1.223 sin ella, 27 están en la cola inmediata y 1.196 tienen un intento sin asignación en los últimos 14 días para el mismo nombre. En 962 de estos intentos faltaba al menos un atributo diferenciador. La categoría propuesta también puede ser errónea, como en unas brocas de Aldi para las que se pedía fragancia. De las 23 revisiones específicas, 16 no contienen candidatos. Las 23 ya están incluidas en las 1.223 sin equivalencia.

## Perfil de invitado de ECI en el proceso diario

El worker conserva un perfil de Chromium por código postal en un volumen privado de Docker. En el ciclo de las 05:07 de Madrid abre la tienda como invitado y comprueba el destino de cada listado. Si ha caducado la selección, usa el formulario público una vez. Las capturas completas del mismo día siguen siendo una entrada opcional. Para probar una sección directamente sin leer capturas ni escribir en la base se usa `docker compose exec -T worker smart-basket-ingest elcorteingles --zone 24001 --check-eci-profile`.

En la [prueba local](../../scripts/check_eci_profile.py) el primer arranque seleccionó 24001, el segundo lo recuperó sin enviar el formulario y el tercero volvió a elegirlo tras simular la caducidad. En producción, tras sustituir el contenedor se conservó el directorio con permisos 0700 y Chromium pudo reabrirlo sin conexión. La API carece del volumen.

A las 15:16 del 29 de diciembre la comprobación directa se detuvo durante la carga inicial. Una petición GET de la familia `/api/food-firefly/` recibió HTTP 403 antes de que el lector introdujera 24001. El diagnóstico no identifica la ruta completa ni la causa. Esta vez no se llegó a la petición de cambio de destino. El perfil quedó creado sin una selección de León verificada. Se mantuvo la lectura 316 y la última observación de precios de las 13:48. La programación funciona de forma independiente de Codex. Sigue pendiente obtener una lectura completa directamente desde ese perfil.

## Comparación de la misma página en el navegador y en producción

La prueba del 29 de diciembre sobre `GET /supermercado/alimentacion-general/` devolvió 403 en el documento inicial del perfil del worker. La sesión de invitado independiente, que ya tenía seleccionado el 24001, mostró 4.219 productos. Coinciden con las 4.219 referencias distintas de esa sección en la lectura 316. Desde la portada, `GET /supermercado/` recibió también 403 en el worker. La respuesta fue una página de acceso denegado con referencia de soporte. En ambas pruebas el fallo precedió a la introducción del destino.

Las 67 respuestas 403 conservadas pasaron la comprobación de integridad. Todas contenían el aviso de acceso denegado y una referencia. Ninguna contenía productos ni una etiqueta de destino. El mismo analizador extrajo 28 fichas de cada página de apertura de las lecturas 299 y 311, ambas del 28224. Al volver a leer los fragmentos de León se recuperaron las 20.771 referencias sin errores.

La petición de carga de las 15:16 solo quedó identificada como GET de la familia `/api/food-firefly/`. El diagnóstico anterior descartó la ruta y el archivo de respuestas no contenía esa petición. No se puede equiparar ese fallo al que sí se identificó antes en `GET /api/food-firefly/set-delivery-cp/`. La regla que diferencia las sesiones sigue sin conocerse. El adaptador conserva la ruta de los listados y operaciones reconocidas en el historial de errores, excluye parámetros e identificadores y distingue las páginas de denegación. El [ensayo sin red](../../scripts/check_eci_profile.py) usa una operación ficticia para reproducir el fallo de carga.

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

- [La comprobación de concurrencia](../../scripts/check_parallel_ingest.py) mide intervalos completos por origen y detecta nuevas lecturas tras un rechazo. Las ejecuciones 278 a 289 de la mañana, anteriores al despliegue de la I27, duraron 74 min 48,5 s en serie y completaron 11 de 12 cadenas. La 290 fue manual. En las lecturas 304 a 315 del día 29 se observaron hasta tres fuentes simultáneas.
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

Tras las correcciones de entrega, promociones y fechas de los folletos pasaron las 5.244 pruebas del servidor con PostgreSQL desechable y las comprobaciones de Ruff en 440 archivos. En la web pasaron la comprobación de tipos, la compilación, 611 pruebas unitarias y 61 recorridos en Chrome con datos simulados. El caso del folleto se comprobó también a 320 píxeles. La lectura 316 verificó la importación de capturas. La recogida en una sesión nueva sigue dependiendo del selector de entrega.

Se reprodujeron dos problemas en Chromium sin red. Con HTTP 200 y la misma zona, los espacios exteriores en «Envío a 24001» hacían fallar el selector. Al quitarlos se aceptaba el precio. También se comprobó que la cabecera podía cambiar antes de recibir el resultado de la petición. El lector tolera los espacios exteriores y espera la respuesta pendiente antes de consultar el catálogo.

El [ensayo del selector](../../scripts/check_eci_delivery.py) reproduce ocho casos en Chromium sin red. Incluye la vuelta a la portada del supermercado y la discrepancia entre el código del campo y el de la petición. Los dos POST publicitarios fallan en todos. Con HTTP 403 en el cambio de zona, tanto con la cabecera original como con 24001 anticipado, no se pide ninguna sección. Un HTTP 503 se registra como fallo del servicio y se distingue de una discrepancia de zona. Con HTTP 200 y un listado de 28224 se descarta el precio. Con HTTP 200 y un listado de 24001 se acepta tanto si el código se muestra antes de la respuesta como si aparece después. La cobertura se comprobó aparte en la web como invitado.

## Comparación a cualquier hora

El cálculo emplea el día vigente en León para aplicar los precios y descuentos. La lista prescinde del selector de fecha y descarta preferencias antiguas de día de compra. Las cadenas que el usuario elige participan en el plan y en los cambios de producto con independencia de sus horarios. Una compra en curso conserva los tickets al pasar la medianoche.
