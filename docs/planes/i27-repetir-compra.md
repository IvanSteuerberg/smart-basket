# I27 · Repetir una compra

**27 de diciembre de 2026 · León · Rama de desarrollo `feat/i27-repetir-compra`**

La [I26](i26-compra-en-tienda.md) llegó a `main` en [la PR 15](https://github.com/IvanSteuerberg/smart-basket/pull/15). La I27 parte de `0e58407`. El objetivo es que la siguiente compra aproveche lo que se compró y que el usuario pueda comprobar qué producto y qué precio está viendo.

## Del historial a una lista editable

1. Abrir una compra finalizada y elegir «Repetir lo comprado». Solo se copian las líneas marcadas en caja. Si se pidieron 500 g y se propuso un envase de 600 g, se vuelven a pedir 500 g. La selección de variantes y las referencias fijadas se conservan.
2. «Ver lista para repetir» permite contrastar cada línea con la cantidad pedida antes de sustituir un borrador. Si hay una lista o texto pendiente, se ofrece cancelar o sustituirlos. Una compra en curso bloquea esta operación. Se descarta la fecha anterior y se mantienen las preferencias actuales.
3. La lista se puede preparar sin conexión. Al calcular, la aplicación pide una recomendación nueva. El importe del ticket, las tiendas, la ruta y las fechas del historial se quedan en el dispositivo.
4. Los tickets antiguos o con líneas que no se pueden reconstruir de forma fiable siguen disponibles para ver y corregir importes. La aplicación no inventa su contenido.

Se comprobó la entrada «,5» y la conservación de «0,0625 kg» sin redondeo en la vista previa. Se descartan para repetición las cantidades fraccionarias en unidades indivisibles y las líneas que fijan una referencia pero registran identificadores contradictorios.

## Cambios de precio y referencias retiradas

Se reprodujo en Chrome una compra de prueba con dos precios históricos de Mercadona del 23 de diciembre. La réplica recuperó esos importes dentro de transacciones que se revirtieron. Al repetir la compra se usaron los últimos precios observados el día 26 para preparar un plan orientativo para el 28.

| Referencia fijada | Envases | Precio por envase el 23 | Último precio observado | Nuevo importe |
|---|---:|---:|---:|---:|
| Huevo hilado (106831) | 2 | 3,60 € | 2,90 € | 5,80 € |
| Salsa Original Ligeresa (87) | 1 | 2,15 € | 2,50 € | 2,50 € |

El ticket de prueba de 9,35 € se conservó intacto. La lista se volvió a calcular por 8,30 €, manteniendo las dos referencias y las cantidades originales.

En el catálogo había 9.644 referencias inactivas. Si una lista guardada contenía una de ellas, la API devolvía «Producto desconocido» (422) y se perdía el cálculo de las demás. El recomendador recupera la medida y la ficha de una referencia retirada y solo ofrece productos activos y disponibles. Si se fijó el producto o su categoría requiere una referencia exacta, queda sin cubrir. Si el usuario admite equivalentes, conserva la cantidad solicitada. Un identificador inexistente sigue devolviendo 422.

En otro recorrido se incorporaron las albóndigas guisadas (4060), a 2,65 € antes de su retirada. La compra original ascendió a 12,00 €. El nuevo plan cubrió dos de los tres productos por 8,30 € y dejó las albóndigas fuera. La diferencia entre esas dos cestas con distinta cobertura no representa un ahorro.

En un tercer recorrido se repitió únicamente la referencia retirada. La web avisó de que no había productos disponibles y permitió volver a la lista sin perder la elección original. Se comprobó a 375 píxeles de ancho que no apareciera un presupuesto de 0,00 € ni una ruta vacía. Tras cerrar el servidor temporal, se verificó que las tres referencias de la réplica conservaban su disponibilidad y precios originales.

### Vuelta a la venta el 27 de diciembre

Las albóndigas volvieron al catálogo de Mercadona a las 05:11. En Chrome a 375 px se repitió la misma compra para el día 28. Con el catálogo anterior, la web de la I27 presupuestó 8,30 € para dos productos y señaló el que faltaba. Con una petición de prueba a la API de la I26 después de la ingesta, los tres productos volvieron a estar disponibles por 10,95 €. Las dos unidades de huevo hilado costaban 5,80 €, la salsa 2,50 € y las albóndigas 2,65 €. Se verificaron los identificadores, las cantidades, la selección exacta y el ticket guardado de 12,00 €. El contador de recomendaciones en producción se mantuvo en 1.585.

### Cuando la alternativa trae menos

Se reprodujeron en la réplica las 212 bajas de Dia del día 27 y se probaron en nueve listas, cada una con otra referencia disponible. Con selección exacta, las 212 faltas quedaron identificadas y todas las listas conservaron el caldo de control a 0,75 €. Al admitir equivalentes de la misma cadena, 160 referencias quedaron sin alternativa y 52 encontraron una dentro de su ficha genérica. De esas 52, 21 mantuvieron la cantidad, 26 ofrecieron más y cinco ofrecieron menos.

La [decisión 0010](../../knowledge/decisions/0010-covering-quantities-with-packs.md) permite que compitan formatos desde el 80 % hasta el 150 % de la cantidad pedida. Antes, la cesta podía repetir el texto original de 600 ml bajo una crema de 500 ml. Ahora indica el número de envases y compara ambos contenidos. Destaca las cantidades inferiores en el plan y durante la compra. La vista previa del cambio también muestra la diferencia. Se omite la comparación si el peso se estimó al traducir unidades a kilos o si el plan antiguo carece de ese dato.

Se verificaron los cinco casos de menor contenido en Chrome a 375 px con el plan calculado en la réplica. Se mostraron las diferencias de 25 a 20 bolsitas de infusión, 600 a 500 ml de crema de calabaza, 405 a 400 g de pizza, 120 a 110 g de puré de fruta y 1,2 a 1 l de bebida. El total fue de 8,94 €. Los avisos se conservaron al marcar un producto y recargar la compra. La simulación se revirtió.

### Cuando hacen falta dos formatos para una línea

Para comprar un kilo de bizcochos en Dia, el plan mostraba los dos nombres, la foto de la primera referencia y «3 envases». No indicaba cuántos coger de cada uno. La [decisión 0013](../../knowledge/decisions/0013-basket-optimizer-rules.md) permite que el optimizador combine dos productos. La API conserva ahora el reparto en `pack_details`. El plan, la compra y la vista previa de un cambio muestran la foto y el subtotal de cada referencia.

| Referencia de la réplica | Envases | Contenido total | Importe |
|---|---:|---:|---:|
| 14813 · Dia Galleteca de 400 g | 1 | 400 g | 1,80 € |
| 14826 · Sancho Panza de 300 g | 2 | 600 g | 2,78 € |
| **Línea completa** | **3** | **1 kg** | **4,58 €** |

Se marca la línea completa una vez. Si el reparto cambia, se retiran la marca y el ticket de esa tienda, incluso si se mantiene el número total de envases. Cada referencia se puede señalar por separado como ausente. Si un plan antiguo carece de desglose o las sumas no coinciden, se conserva el total sin deducir el reparto.

En Chrome a 375 px se inició la compra anterior, se cortó la conexión, se recargó la página y se comprobaron las dos fotos. Se finalizó con un ticket de 4,58 €. Al repetir se pidió de nuevo un kilo. Con la selección abierta a las demás cadenas, el plan ofreció 1,2 kg en Froiz por 4,00 €. El ticket y la composición anterior no formaban parte de la nueva petición.

La prueba del optimizador usó precios de la réplica sin promociones ni rutas. De 14.785 combinaciones de cantidad, ficha y cadena entre las seleccionadas, 1.290 mezclaron dos referencias y 748 necesitaron cantidades distintas de cada una. Se eligieron 26 casos de ese último grupo para probar la API completa. En 22 se mantuvieron los dos formatos. Las 26 selecciones conservaron sus cantidades y precios con el cambio de API. En los 22 desgloses se comprobaron los importes, el contenido y el número de envases. Chrome a 360 px mostró las 44 fotos (40 archivos distintos) sin desbordamientos.

En 148 de las 1.290 combinaciones mixtas se podía comprar una sola referencia con el mismo importe, contenido y número de envases. Por ejemplo, el plan para tres kilos de azúcar blanco de Alcampo combinaba una bolsa de Azucarera y dos de marca propia, todas de 1 kg a 0,85 €. El desempate final comparaba los identificadores y las cantidades antes de considerar cuántas referencias distintas debía buscar el comprador.

La versión local `basket-engine/1.4.0` prefiere menos referencias cuando coinciden la distancia a la cantidad pedida, el importe y el número de envases. Las 148 selecciones se simplificaron manteniendo los tres valores. En las 26 líneas probadas con la API desaparecieron las mezclas de azúcar y de quitagrasas, a 2,55 € y 6,00 € respectivamente. Ninguna de las 26 cambió de importe o contenido. Las 40 fotos de las otras 20 mezclas se mostraron correctamente en Chrome a 360 px.

### Dos envases exactos y los decimales del catálogo

El motor anterior redondeaba cada envase al gramo o mililitro antes de calcular cuántos hacían falta. Dos papayones de 850,4 g sumaban 1.700,8 g. Al dividir 1.701 entre 850 y redondear hacia arriba, el plan compraba tres. El motor local conserva los cuatro decimales del catálogo y la precisión del pedido. En la réplica se pidieron dos envases de cada una de las siete referencias de Alcampo cuyo peso cambió por la mañana. Se corrigieron el papayón y el tomate corazón de buey, de 501,3 g. El coste pasó de 64,05 € a 55,06 €. Se comprobaron los siete renglones en el móvil y se revirtió la prueba.

En el catálogo de la mañana había 727 productos disponibles con fracciones de gramo o mililitro por envase. El ensayo del optimizador usó un precio por producto, sin promociones, con pedidos de 1, 2, 3, 6, 10, 20, 50 y 100 envases. En 313 productos el cálculo anterior falló para al menos una cantidad. En la I27 coincidieron el número de envases, la cantidad y el coste en las 5.816 pruebas. Son peticiones simuladas, sin consultar historiales personales.

Al pedir dos envases exactos se detectaron 97 referencias afectadas de nueve cadenas. Se reprodujeron las 97 líneas a través del servicio de recomendaciones con los datos del 27 en modo de solo lectura y fecha de compra del 28. La I26 devolvió envases de más en 74 líneas y de menos en 23. La I27 local acertó el recuento y la cantidad en las 97. La simulación no guarda compras ni recomendaciones.

En las 14.785 combinaciones genéricas también se observaron 120 cambios solo en el coste comparable, cuatro ajustes de peso con el mismo importe y cinco importes superiores. Los cinco cruzaban el umbral del 80 % o la cantidad solicitada por fracciones que antes se redondeaban por envase. Por ejemplo, cuatro paquetes de 124,5 g de barritas suman 498 g. Para 500 g, a igual precio por kilo, la regla de cobertura pide cinco. En las tarjetas sin formato se conserva el peso calculado a partir del precio por kilo según la decisión 0016. Cerca de los umbrales, el redondeo de la tarifa puede cambiar la selección. El ajo morado 85313 anuncia 500 g, pero 3,39 € a 8,48 €/kg dan 399,8 g.

### Cambiar de formato antes de ir a la tienda

«Cambiar» calculaba el pedido con el número de envases de la compra anterior. Para un kilo de bizcochos proponía cuatro lotes de Froiz de 3 × 100 g. Al elegir el bizcocho de Lupa de 1,7 kg se habrían pedido 6,8 kg. Ahora se pide un envase por 6,65 €. El catálogo expone el contenido completo del lote en `pack_quantity`. La vista previa muestra los envases, el contenido y el importe de catálogo antes de recalcular las ofertas y la ruta. Si las unidades son incompatibles o falta el formato, se avisa de que se conserva el recuento.

Al probar varios cambios seguidos, 15 lecturas simultáneas de las secciones ocuparon todas las conexiones disponibles de la réplica. El plan de PostgreSQL cruzaba los productos con las secciones antes de resolver su categoría. Se separó la relación de categorías por sección y se comparte una carga de caché entre las peticiones concurrentes. Tras el cambio, 20 aperturas simultáneas en frío tardaron 1,13 s en conjunto y las diez siguientes 20 ms. Coincidieron las 13 fotos y el reparto de 28.855 fichas con un cálculo independiente que materializaba los precios.

En Chrome, con 360 píxeles de ancho y la réplica de León, se pidió un kilo de bizcocho para el domingo 27. Cambiar los cuatro envases de Froiz (4,00 €) por los de Gadis vaciaba el plan. La única tienda activa de Gadis tenía registrado un horario de lunes a sábado. Ahora el servidor comprueba que el cambio conserve todas las líneas resueltas antes de grabarlo. Si pierde alguna, responde con 409 y la aplicación conserva el plan, la lista y la conversación. Para el lunes 28, la misma elección sí dio tres envases de 4 × 100 g por 5,40 €. No se comprobó ninguna apertura excepcional de festivo.

Coincidieron los envases, el contenido y el importe de los otros cuatro cambios en ambas fechas. El domingo se completó además una compra de dos bolsas de caqui de Alcampo de un kilo, se guardó un ticket de 3,98 € y se repitió la compra desde el historial. Tras confirmar que se podía sustituir el borrador, se recuperaron los dos envases y se recalculó el mismo importe.

El selector consulta el horario habitual de las sucursales activas. Si todas dan cierre para el día de la compra, la opción queda desactivada con el motivo en las dos pestañas. Entre las 57 tiendas de la réplica, solo Aldi y Gadis cumplían esa condición el domingo. Una tienda sin horario mantiene la opción disponible. Se volvieron a probar los cinco cambios tanto el domingo como el lunes.

### Cajas, piezas y docenas

Al pedir doce huevos camperos, el cambio de dos medias docenas a una caja de doce conservaba dos envases y compraba 24 huevos por 7,66 €. El cambio inverso dejaba seis por 2,57 €. La vista previa y el cálculo conservan las doce piezas cuando la respuesta del motor confirma esa unidad. En Chrome se comprobaron los dos sentidos con una caja de doce por 3,83 € y dos de seis por 5,14 €. También se cerró y repitió la segunda compra. Cuando se elige un producto concreto desde el catálogo, la cantidad sigue contando envases.

Una segunda prueba reprodujo el error inverso al escribir «2 cajas de huevos» o «dos paquetes de pañales talla 4». De 15 peticiones que se resolvieron en unidades, 14 recibían menos envases de los solicitados. Las 15 recuperaron el número de envases escrito. El motor 1.5.0 distingue el recipiente de su contenido y exige el tamaño declarado cuando se indica el número de piezas por caja. Dos cajas de doce huevos dieron 24 piezas y dos paquetes de cien servilletas dieron 200. Al pedir una presentación sin coincidencias, como seis huevos de codorniz por caja, la línea aparece pendiente.

En un móvil simulado de 360 px se escribió una lista de dos cajas de doce huevos, dos paquetes de servilletas y dos packs de pilas AA. Tanto la primera compra como la repetición desde el ticket dieron 24 huevos, 140 servilletas y 16 pilas, por 9,12 €. La prueba usó el catálogo de León de la réplica y precios sin cambios entre los dos cálculos.

Al pedir dos packs de cerveza sin especificar el número de latas, el plan ofrecía cuatro latas sueltas de medio litro. Ahora ofrece dos packs de seis latas de 25 cl por 3,90 €. Cuando se especificaron seis latas por pack, coincidieron la referencia y el total.

La revisión de 130 fichas de huevos de nueve cadenas encontró una docena de Lupa (36612) que terminaba en «Docen». Su URL también indicaba «doc». Se volvió a procesar el tamaño de las doce referencias de Lupa. Solo cambió esa ficha. El envase seguía costando 4,30 € y el precio de comparación pasó de 4,30 €/ud a 0,3583 €/ud. Se verificó en lectura local, sin actualizar la base de producción.

### Cantidad por envase

Se comprobaron ocho peticiones que perdían el número de piezas por caja al leer la medida de cada pieza. Dos cajas de seis botellas de litro y medio pasaron de 3 a 18 litros. Dos paquetes de cuatro yogures de 125 g pasaron de 250 g a un kilo. Además, «pack de 6 huevos» daba 36 huevos al multiplicar dos veces. En Chrome a 360 px se compraron las tres líneas por 6,60 € en la réplica. Al repetir el ticket se conservaron los dos paquetes de agua, los dos de yogur y la media docena.

El motor comprueba el número de piezas y la medida declarada. Dos packs de cuatro latas de atún de 80 g quedaron pendientes al faltar ese formato. El peso de un huevo puede indicar el calibre y no sustituye al número de huevos. Si la etiqueta y el formato se contradicen, el selector evita deducir cuántas piezas contiene el envase. El flujo con lector se probó con respuestas simuladas. El navegador usó las reglas locales.

Al cambiar ocho yogures naturales por la referencia 17614, la vista previa mostró dos envases, un kilo y ocho unidades por 1,56 €. El cálculo, el ticket y la repetición coincidieron. Cuando el pedido fija el número de cajas y el cambio altera su contenido, la aplicación avisa de la diferencia antes de recalcular.

Al revisar 92.603 fichas activas de la réplica, se encontraron 216 formatos promocionales reconocibles por el analizador. En la referencia 93490, dos cajas de 198 g y una de regalo de 187 g sumaban 594 g al tratar las tres como idénticas. Tras repetir la ingesta en memoria, los 13,48 € compraban 583 g y el precio de comparación pasaba de 22,6936 a 23,1218 €/kg. Fue el único cambio de peso entre las 216. También se comprobó el recuento de las unidades de regalo de las referencias 13993, 13999 y 93489. Las cuatro conservaron su importe de venta.

### Formatos variables y contrastes con el catálogo

De 394 etiquetas con intervalos de piezas, 186 fichas de la réplica daban como seguro el extremo superior. En 179 productos por peso se eliminó ese recuento o se recuperó el del embalaje indicado por separado. Las siete bandejas restantes eran de Alcampo. Las siete tarjetas archivadas de la ingesta 289 copiaban el máximo en su campo de unidades y carecían de otra medida. «14-18 uds» identifica una bandeja de alas de pollo. No garantiza 18 piezas.

Se repitieron 125 páginas conservadas de esa ingesta. Entre las 8.312 referencias distintas aparecieron 149 diferencias de tamaño frente al catálogo. La conversión a la unidad de la ficha común explicaba 138. Quedaron las siete bandejas, tres lotes de jamón o paleta y el café de 48 cápsulas. Se conservaron los precios de venta y la disponibilidad. El pulpo de 2 a 3 kg (99734) siguió en 3 kg porque la tarjeta indicaba 72,42 € y 24,14 €/kg.

Las once tarjetas distintas y la de pulpo pasaron dos veces por la ingesta en la réplica. Se conservaron las doce fotos, la disponibilidad y los importes. La primera pasada abrió once intervalos por cambio de contenido. Ninguno se interpretó como bajada ni mínimo histórico. La segunda no abrió intervalos. En el plan con café y alas de pollo, las 48 cápsulas quedaron cubiertas por 11,95 € y las dieciocho alas por bandeja quedaron pendientes. Se revirtió la prueba.

En El Corte Inglés se usaron las etiquetas, los formatos y los precios ya guardados. La caja que indica a la vez 20 × 14 g y 280 g no debe pasar a 322 g al recalcular desde una tarifa incompatible. Las dos referencias afectadas pasaron a 53,5357 €/kg, con los mismos 14,99 € por caja. En catorce surtidos, el número de sobres junto a un sabor solo describía una parte del paquete. Se comprobó que la suma de sabores coincide con el número de sobres y que el peso unitario coincide con el del envase.

Se ejecutaron las reparaciones de intervalos y envases en una transacción de la réplica. Las dos operaciones cambiaron 13 formatos principales y la sincronización revisó 206 conjuntos de medidas. Ninguna referencia cambió de precio de venta ni de ficha común. La segunda ejecución produjo cero cambios y se revirtió la transacción. En la primera prueba el reparador de intervalos también restaba el kilo de regalo de dos mallas de patatas y vaciaba seis pesos de Alcampo sin consultar la tarjeta original. Se corrigieron ambos casos y se volvió a probar.

Se compararon siete planes antes y después. Para 240 g de tortitas en Lupa se pasó de un envase de 60 g anunciado como 240 g por 1 € a cuatro envases con 250 g por 4 €. Para 500 g de magdalenas se pasó de una bolsa a dos de 336 g por 3,98 €. Dos paquetes de ocho tortitas y dos de cuatro sobres ya encontraron su formato. Las peticiones de exactamente doce espárragos o dieciocho alas por envase quedaron pendientes. Para 300 g de snacks siguió entrando la caja de 280 g según la banda de cobertura de la decisión 0010.

### El mismo ticket con otro contenido por envase

Se probaron dos compras de Alcampo en Chrome a 360 px con las respuestas de la réplica antes y después de corregir las tarjetas de la ingesta 289. Se simuló el 28 de diciembre. Los dos tickets conservaron sus importes y se volvieron a pedir las cantidades originales.

| Compra de prueba | Ticket | Resultado al repetir |
|---|---:|---|
| Cuatro referencias fijadas | 208,71 € | Mismo total y tres avisos. El café pasó de 16 a 48 cápsulas. Dejaron de constar las 18 alas y los 5 kg de paleta como cantidades garantizadas. Se mantuvieron los 3 kg de pulpo. |
| 48 cápsulas y dos bandejas de 18 alas | 24,82 € | Se cubrieron las 48 cápsulas por 11,95 €. Quedaron pendientes las dos bandejas. La pantalla indicó que el total cubría uno de los dos productos. |

El historial y la lista recuperada mostraron las siete miniaturas locales, incluidas las dos cajas distintas que sumaban 50 cápsulas en la compra anterior. Al recargar se conservaron las fotos y los avisos. La comparación usa el contenido por envase de la misma referencia fijada, de modo que comprar más envases no activa un aviso. Las fotos y cantidades anteriores se consultan en el ticket del dispositivo y se dejan de mostrar al eliminarlo. El nuevo cálculo no recibe esos datos.

### Cuando las ofertas cambian a medianoche

Las fichas podían conservar el precio del día anterior por la caché del navegador, la memoria de la API o la copia de respuestas que se carga al arrancar. La fecha comercial se calcula en la zona de Madrid. Al cambiar de día se invalidan las respuestas antiguas, incluidas las lecturas iniciadas antes del cambio de fecha. Durante los dos últimos minutos se revalida cada respuesta para que el minuto de caché y el de renovación en segundo plano no se solapen con las ofertas del día siguiente. Una ingesta en marcha ya no retrasa este cambio.

### Diferencias al comparar planes

Dos opciones pueden cubrir todas las líneas de la lista con cantidades distintas. El recomendador compara el contenido de todos los envases de cada línea antes de sugerir un cambio de marca, otra ruta, una tarjeta, otra fecha o la compra en una tienda. La web muestra qué cantidad llevaría el comprador con cada opción y cuánto pagaría de menos. Si cambian varias cantidades, resume cuántas bajan y permite desplegar el detalle antes de elegir. Se conservan el criterio de selección y los totales de caja. El historial local excluye las comparaciones de cantidades distintas del ahorro acumulado y de la diferencia con el ticket.

En una prueba con dos productos de Gadis, la selección exacta costaba 174,00 € y la alternativa 100,50 €. La cantidad de jamón subía de 8,5 a 9 kg y la de panettone bajaba de 1 kg a 900 g. Las dos diferencias comunicadas coincidieron con el recálculo.

### Cuando las tiendas usan medidas diferentes

Al repetir una referencia concreta de 32 lavados (84274) aceptando equivalentes solo en Mercadona, el recomendador pedía 32 botellas de 576 ml. El cálculo de 145,60 € trataba cada lavado como un envase completo. Ahora se exige una medida común declarada en ambas fichas, conforme a la [decisión 0029](../../knowledge/decisions/0029-comparable-unit-and-product-measures.md). Si falta, se explica por qué se dejó fuera esa línea. Una petición genérica de dos envases conserva su significado.

Con el gel de Dia de 36 lavados y 648 ml (13699) sí se puede comparar por volumen. En Chrome a 375 px se comprobó la compra en Mercadona de una botella de 576 ml por 4,55 € con la diferencia visible. Antes se elegían 36 botellas por 163,80 €. En sentido contrario, la alternativa de Dia indica los 648 ml y cuesta 4,09 €. La elección concreta sin sustituciones permanece intacta.

Se ensayaron 3.551 combinaciones de referencia y zona para 2.146 productos con varias unidades en 300 fichas genéricas. La zona de destino solo tenía formatos por peso o volumen. Se encontraron 1.108 alternativas con una medida común, 557 por unidades, 419 por peso y 132 por volumen. Se descartaron 2.443 combinaciones sin medida comparable fiable. Es una prueba de cobertura en la réplica, sin promociones ni desplazamientos. Se comprobaron por separado las rutas de seis ejemplos con el motor de recomendaciones.

Cinco combinaciones atribuían al paquete completo un peso repetido por cada pieza, como en «20 uds x 104 g» de cápsulas. Para esas medidas secundarias se aplica el límite existente de ocho envases por cada uno pedido. Los cuatro casos restantes que superaban ocho correspondían a diez caramelos de 12 g vendidos por separado para cubrir 120 g.

## Fotos y procedencia

Antes de la ingesta del 27 había 91.764 referencias disponibles con precio en las zonas elegidas para León. De ellas, 65 no tenían categoría y no se podía abrir su ficha. Esta distinción afecta a los recuentos de imágenes.

| Ámbito | Con miniatura local | Externa de Aldi | Sin URL | Falta la copia | Total |
|---|---:|---:|---:|---:|---:|
| Con precio y disponibilidad | 88.277 | 2.756 | 727 | 4 | 91.764 |
| Con ficha accesible | 88.260 | 2.731 | 704 | 4 | 91.699 |

Todas las miniaturas locales se pudieron decodificar. Tener una URL externa no demuestra que la foto cargue. Las cuatro imágenes que faltan en Alimerka devolvían HTTP 404. Ninguna de las 24 direcciones históricas de esas cuatro referencias tenía una copia guardada.

Al seleccionar una cadena, la foto de la ficha genérica debe proceder de una opción que cumpla el filtro. Antes, 1.787 de 59.528 combinaciones de ficha y cadena mostraban otra procedencia. Si la foto corresponde a otra opción que el producto que marca el mejor precio por unidad, se indica en la ficha. La lista de vendedores puede seguir incluyendo otras cadenas.

La aplicación distingue «Sin foto» y «No se pudo cargar la foto». Si falla la miniatura pero se abre la foto original, se mantiene esa foto. Al volver la conexión se reintentan las cargas fallidas. El proceso de copia diario registra el número de fallos por servidor.

De las 704 fichas sin foto, 650 proceden de folletos. La ficha de producto puede enlazar la página concreta de Carrefour o Alcampo si sigue vigente. En Lidl y E.Leclerc puede enlazar el folleto oficial si hay una oferta del mismo SKU, zona e ingesta y con fin conocido. Antes de la ingesta del 27 cumplían los requisitos de fecha y procedencia 226 fichas de Carrefour y 229 de Lidl. Los enlaces se abren a petición del usuario.

Las otras 54 referencias son 22 de Alimerka y 11 de Lupa con imágenes genéricas, 20 de Froiz sin identificador ni URL y una de Gadis con una URL antigua que ya no aparece en las capturas recientes. El lector de Froiz descarta las rutas sin identificador. En la reproducción histórica quedan fuera 91 observaciones defectuosas y se conservan 56.896 válidas.

### Cuando la URL existe pero la copia falta

Después de la ingesta del 27 se decodificaron las miniaturas de las 88.048 fichas visibles de producción con copia local, sin errores. Eso deja fuera las imágenes externas y las cuatro de Alimerka sin copia. Las 773 fichas sin URL incluyen 719 de folletos y 54 de catálogos ordinarios.

La I27 comprueba si la miniatura existe cuando la ficha genérica tiene varias fotos candidatas. Se prefiere la primera copia local en el orden de precios de las opciones que pasan el filtro. Si aún no se ha copiado ninguna se conserva la carga bajo demanda. La ficha de un producto concreto nunca adopta la foto de otro.

En la réplica se comprobaron 28.855 fichas genéricas y 59.515 combinaciones de ficha y cadena con precio elegible. El lambrusco de Alimerka (18813) siguió marcando 2,53 €/l y la ilustración genérica pasó a una foto disponible de Alcampo (102565) con el aviso «Foto de otra opción». Al filtrar por Alimerka esa foto se excluye. Con ese filtro, las frutinas (16950) disponen de la imagen de otra opción de Alimerka (16986). La ventresca (20254) no tiene alternativa con foto.

Si faltan las dos versiones de la foto, la ficha individual ofrece abrir la página del artículo en la web del supermercado. Se verificaron los enlaces de 57 de las 58 referencias afectadas contra el catálogo de la réplica, sin contactar con las tiendas. Se excluyó una referencia de mantecado de Lupa porque su dirección anunciaba manzanas pese a coincidir el identificador. Se indica que la tienda de Lupa es la de Santander. La comprobación no acredita que una web externa responda ni que tenga una foto.

Un HTTP 404 afecta a esa imagen. Ante un 401, 403 o 429, se detiene la copia automática de ese servidor, incluidas las peticiones pendientes. El proceso que detecta el rechazo lo recuerda durante seis horas. El resto de los servidores sigue su curso. Las pruebas simularon estas respuestas sin conectarse a tiendas.

### Fotos de la compra sin conexión

Cerrar la pestaña en cuanto aparecía la lista de 30 productos dejó solo 21 fotos guardadas en una de las pruebas. Las demás no se pudieron mostrar al reabrir sin red. La compra ahora indica cuándo se están guardando las fotos y cuántas han terminado de guardarse. Cuenta las miniaturas locales distintas del plan, incluidas las de envases combinados. Las fotos externas quedan fuera. Marcar los productos y terminar la compra sigue siendo posible durante la descarga.

En Chrome a 360 px se simuló la ausencia de una foto. El indicador quedó en 29 de 30 y se pudo seguir marcando la lista. Al reconectar llegó a 30 de 30. Tras cerrar y volver a abrir sin red, las 30 fotos se decodificaron desde la caché. Los dos tickets sumaron 47,79 € entre Alcampo y Alimerka. Al terminar se borró la caché de esa compra. Tras repetirla con conexión se obtuvo otro identificador, con las mismas referencias y precios de la réplica y el ticket anterior intacto.

### Fotos de la lista antes de elegir tienda

Al revisar CARMENCITA se detectó que diez peticiones distintas de sazonador mostraban la misma bolsa de sal para preparar salmón (95359). La lista tomaba la foto del producto más barato de la categoría. El cálculo del plan sí distinguía las variedades.

La I27 compara la marca, las palabras que distinguen el producto, sus variantes y los números que expresan una talla o un formato con las etiquetas de las opciones disponibles. Si se piden cajas con un número de piezas y una medida por pieza, también comprueba ambos datos. Se guarda la selección de cada línea por separado para que una petición no cambie las demás ni el precio de referencia de la categoría.

De los diez sazonadores, nueve tenían una referencia ilustrada con el uso indicado y la décima petición, «verduras air fryer», quedó sin resolver y sin la imagen de sal. Al pedir leche entera Pascual se obtuvo la referencia 90679. El atún en oliva pasó de la foto de girasol (34869) a la de oliva (1924). El pan sin corteza pasó de 89399 con corteza a 76436 sin ella. Chrome a 360 px mostró y decodificó las diez imágenes de la lista de prueba, de nuevo tras recargar, sin desbordamiento.

En las cajas de seis botellas de 1,5 litros, la foto de una garrafa de ocho litros dio paso a la referencia 144. Las cajas de seis briks de leche de un litro mostraron la 90587. Para cuatro latas de atún de 80 g se descartó la foto de seis latas al no encontrar un formato compatible. La ilustración se confirma con el producto que el plan elige al calcular la compra.

### Pañales de talla 5 y 5+

En la réplica, «pañales talla 0» coincidía con un alias de la talla 3. La talla 4 también tenía entre sus alias «pañales talla 5+». Al separar las palabras se perdía el signo y la lista mostraba una talla 4 para la 5. El plan para 4+ y 5+ ofrecía las tallas sin el signo.

La I27 lee la talla del texto original, da prioridad al nombre de la categoría sobre los alias y comprueba la etiqueta tanto en la foto como en la oferta. «T7 +15 kg» sigue siendo una talla 7 y «T5/6» es un intervalo. En una lista de 17 peticiones para Carrefour se cubrieron 14 con la talla correcta. «T4+» y «talla 4+» recuperaron la referencia 83811 por 32,80 €. La talla 4 dio la 83823 por 13,99 €. Quedaron pendientes 8, 9 y 9+. La talla 8 sí se encontró al admitir Alimerka.

### Talla impresa y alternativas al cambiar

De 292 referencias activas, tres omitían el signo + de la talla en su nombre. Las fotos de los paquetes confirmaron T4+ para 28878 y T6+ para 21612 y 132791. La corrección de lectura exige que coincidan el nombre original, la foto y el formato. En 19 fichas de Carrefour el intervalo de peso del bebé se había guardado también como peso del paquete. Al reprocesarlas se mantuvieron las unidades y el precio sin atribuirles esos kilos.

En Chrome a 360 px, «Otras opciones parecidas» ofrecía 24 referencias de otras tallas antes de llegar a una T4+. Ahora busca en las páginas siguientes y separa las tallas diferentes o sin confirmar en un bloque plegado. Sin restringir cadenas se encontraron dos T4+ y quedaron 22 alternativas con aviso. Con Carrefour las 24 quedaron bajo el aviso. En una compra de prueba para el 28 de diciembre, al repetir las tallas 4, 4+, 5 y 5+ se recuperaron los cuatro paquetes de Alimerka y Carrefour por 77,58 € y se conservó el recibo original.

En ese recorrido también se detectó una diferencia de −0,01 min al recalcular una parada adicional. La API acota a cero el tiempo extra y la explicación distingue un trayecto sin aumento de uno que añade menos de un minuto.

En otras cuatro referencias, la ficha genérica indicaba una talla numérica que faltaba en el texto del supermercado. Se pudo leer en el envase de 28881 (5–6, 19 unidades), 67987 (5, 66 unidades) y 68019 (5+, 88 unidades). La foto de 807 solo confirma un intervalo de peso y edad. Se mantiene sin talla numérica. Las dos pestañas de «Cambiar» separan las tallas sin confirmar incluso si la respuesta de una opción omite su categoría.

### Leche, abreviaturas y orden de las palabras

El lector entendía «desn», pero el cálculo volvía a consultar el texto original y ofrecía leche entera en las nueve cadenas ensayadas. «Leche Asturiana semidesnatada» pedía aclaración, aunque «leche semidesnatada Asturiana» sí se reconocía. Se conserva el texto de la lista y se expanden «semi», «semidesn» y «desn» para comparar tanto las fotos como los productos. En leche, la palabra «Asturiana» se conserva al contrastar la etiqueta corta y la de Central Lechera Asturiana. «Leche Asturiana» a secas sigue ofreciendo los tipos de leche. La regla no cambia «fabada asturiana».

Se probaron 15 peticiones por separado en cada una de nueve cadenas con el catálogo de la réplica, el lector de modelos desactivado y fecha de compra del 28 de diciembre. Antes hubo 26 faltas, 15 elecciones de entera en lugar de desnatada y una semidesnatada sin lactosa para una petición ordinaria. Después se recuperaron las 135 líneas con el tipo pedido. Los 54 grupos de expresiones equivalentes devolvieron la misma referencia dentro de su cadena, frente a 21 antes. Esto comprueba las etiquetas y la selección, sin acreditar la zona de ECI.

En Chrome a 360 px se compraron y repitieron cuatro litros en Alimerka por 4,08 €. El recibo conservó los 0,81 € de la desnatada, 1,09 € de la Asturiana semidesnatada, 1,24 € de la Asturiana entera y 0,94 € de la semidesnatada sin lactosa.

### Plátano, banana y plátano para freír

En Alimerka la petición «2 kg de plátanos» escogía el plátano macho a 2,35 €/kg en vez de la fruta de mesa a 2,49 €/kg. En Mercadona, Lupa, Froiz y ECI ocurría lo contrario con «plátano para freír». El criterio que permite relajar «para freír» en las patatas también se aplicaba al plátano. Además, la foto inicial de los plátanos era la de una banana.

El lector reconoce «de freír», «para freír» y «para cocinar» como plátano macho. El cálculo comprueba el uso tanto en las listas nuevas como en las guardadas con la categoría anterior. La banana y el plátano americano se distinguen del plátano de mesa. «De Canarias» y «canario» indican el origen en esta categoría, incluso en compras anteriores que habían guardado «Canarias» como marca. Una valoración anterior del lector puede ordenar los candidatos del tipo solicitado, sin añadir otra fruta, otra clase de leche ni otra talla de pañal.

En la réplica se contrastaron 17 peticiones en cada una de nueve cadenas, incluidas dos formas antiguas de guardar la lista. Las 117 líneas cubiertas correspondían al tipo pedido y 36 quedaron sin cubrir. Las nueve cadenas coincidieron en la referencia elegida para las distintas expresiones de plátano macho dentro de cada tienda. La foto de «plátanos» pasó de la banana 19859 al plátano de Canarias 39334. «Bananas» conservó la primera y «plátano de freír» mostró la referencia 26915.

En Chrome a 360 px se guardó una compra de cuatro líneas de Mercadona con la versión anterior de la I27 y se repitió con la corregida. Los precios de la réplica eran los mismos en ambos cálculos. La línea para freír cambió de 13 plátanos de Canarias por 4,94 € a siete plátanos macho por 6,09 €. El nuevo plan sumó 19,16 €, el recibo original conservó 18,01 € y las otras tres líneas mantuvieron sus productos.

## Precios de folleto

Una promoción inmediata como el 3×2 puede imprimir el precio del envase, el promedio por unidad y el importe del conjunto. Si son incompatibles, el lector no da de alta un producto a partir de ese precio. La comprobación también se aplica al reconstruir ofertas guardadas. Se conserva la evidencia independiente de un precio de tienda y se distingue el saldo para otra compra. El caso de referencia es el Bardesano de [la página 19 del folleto](https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-019.jpg?width=1200&quality=80), a 2,25 € por botella y 1,50 € de media al llevar tres.

## Vigencia de las páginas y los cupones

Cada publicación comprueba la imagen actual, la página, la posición y el contenido de cada oferta. Una página que ha desaparecido de la edición ya no aporta precios. Si cambia un artículo y falla su identificación, la decisión anterior queda fuera de la publicación y el proceso vuelve a intentar identificarlo en la siguiente lectura. Si falta alguna página, las ofertas que requieren tarjeta esperan a que se pueda comprobar la letra pequeña.

Al probar una regla que descartaba cualquier fecha fuera de la vigencia del folleto, se perdían 34 de las 226 referencias y 24 de las 56 promociones de Carrefour en León. La [portada](https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-001.jpg?width=1200&quality=80) omite el año y la [contraportada](https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-029.jpg?width=1200&quality=80) confirma la vigencia del 1 de diciembre de 2026 al 6 de enero de 2027. En las páginas [9](https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-009.jpg?width=1200&quality=80) y [12](https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-012.jpg?width=1200&quality=80) el periodo del 7 al 21 de enero corresponde al canje de un cupón.

Para ajustar el año de una portada que cruza fin de año se exige que coincidan día y mes de ambos extremos y que la última página confirme las dos fechas del índice. Una ventana posterior que empieza al día siguiente del cierre se trata como plazo de canje solo cuando se lee una mención de cupón canjeable o para la próxima compra. Las demás fechas disjuntas se dejan fuera.

Tras el ajuste se reprodujeron las 57 páginas y 282 ofertas identificadas de ambos folletos en la réplica. Se conservaron las 226 referencias y las 56 promociones, sin variaciones en los precios de caja ni en las fichas asignadas. La [página 20](https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-020.jpg?width=1200&quality=80) confirmó dos lotes adicionales de cuatro botellas de 75 cl. En las referencias 1066201 y 922509, los importes de 20 y 25 € corresponden a tres litros. A dos decimales, son 6,67 y 8,33 €/l. Se revirtió la prueba.

## Compra para otro día

Al elegir el 2 de enero, Carrefour aún ofrecía la naranja confitada de la referencia 338984 por 2,59 € porque quedaba otro folleto vigente en la misma tienda. Su página terminaba el 31 de diciembre. La cesta comprueba ahora el periodo de la página y el del folleto para el día de compra. El asistente aplica la misma condición y la comparación con otra fecha vuelve a calcular las líneas cuya disponibilidad cambia.

Se enviaron las 226 referencias a la API de ensayo en grupos de hasta 20, para tres fechas. Las 226 se podían comprar el 31 de diciembre. El 2 de enero quedaban 105 y las otras 121 figuraban como faltas. El 7 de enero no quedaba ninguna. Las 678 respuestas por producto coincidieron con las fechas y las tiendas publicadas. Una lista con la naranja y el frizzante 338903 pasó de 5,38 € por los dos a 2,79 € solo por el frizzante. La naranja aparecía pendiente y el cambio de cobertura no contaba como ahorro.

## E.Leclerc

El índice de León asoció dos campañas a una única URL. Cinco índices daban el 13 de diciembre como último día de la campaña del documento. El 31 correspondía a otro anuncio. Las once capturas del visor compartían identificador de documento y contenido de las 35 páginas.

Se da prioridad a las fechas completas impresas. Si faltan, se busca el título normalizado y la URL exacta en el índice. Para usar una fecha anterior, el índice tiene que proceder de la misma ingesta que el documento archivado, y la revisión archivada debe coincidir con la actual. Una fecha de cierre aislada no determina el inicio. La rotación completa de folletos deja de ofrecer los descuentos adicionales sin fecha que ya no aparecen. Una lectura parcial no los retira.

La reproducción de la ingesta 274 con doce ingestas locales pasa de 112 referencias y 65 promociones adicionales a 10 referencias y ninguna promoción adicional. La lectura de «del 2026» en el pie del otro folleto conserva sus diez productos hasta el 5 de enero de 2027 inclusive. El día 6 ya no se leen. La reproducción usa capturas locales sin contactar con las tiendas.

Al escribir en la réplica, se retiraron las mismas 102 referencias y las 65 promociones de segunda unidad. Las diez referencias restantes adquirieron fecha de fin sin cambiar el precio. Se verificó la reversión de la transacción. Las 15 revisiones de E.Leclerc que quedaron abiertas en la I26 pertenecen al folleto caducado. Su salida del conjunto activo no supone una asignación de producto.

Una respuesta HTTP 200 sin páginas legibles o dos fechas contradictorias en la misma ficha no autorizan esa retirada. La última fecha expresa de la misma edición sustituye a la anterior si hay una prórroga. Una captura parcial puede aportar esa prueba solo para las parejas completas de índice y documento.

### El nuevo folleto de León

En la lectura 287 el índice llama «Felices Precios» al documento «Felices Precios León». El visor codifica el acento como entidad HTML. Se admite el sufijo local cuando el título completo coincide también con el último tramo de la URL del visor. Las dos variantes deben coincidir en la fecha si figuran juntas. La fecha de cierre del índice delimita los 96 precios del folleto sin inventar una fecha de inicio a partir de las promociones de días sueltos.

La primera reproducción de las ocho capturas de la 287 dio 104 productos. Tras separar las ofertas de las páginas 1 y 4, la cifra subió a 106, incluidos diez de la edición de regalos. De los 202 productos en producción, se mantuvieron 102 con el mismo precio, se retiraron 98 caducados y se sustituyeron dos nombres mal leídos por cuatro referencias. En la réplica del día 26, que partía de 112 referencias, hubo 98 salidas y 92 altas o regresos. Al simular la caducidad permanecían 106 el 5 de enero y ninguno el 6 si no llega otra edición. Repetir la caducidad no modificó nada. La prueba revirtió todos los cambios de catálogo.

### Saldo de tarjeta y total de caja

La [decisión 0033](../../knowledge/decisions/0033-flyer-offers-per-store.md) separa los descuentos en caja del saldo para otra compra. En E.Leclerc el importe reembolsado sirve para corroborar la lectura de un precio impreso, siempre que corresponda a un porcentaje posible. La tarjeta deja de ofrecerse en preferencias porque la fuente solo aporta saldo. En Carrefour se revisa también la explicación del descuento. El catálogo y el recomendador excluyen las etiquetas de saldo que los dos lectores antiguos guardaban como descuentos. Los precios de socio que se aplican al pagar se mantienen.

En la réplica, con la tarjeta marcada, dos paquetes de pasta Garofalo pasaron de 1,79 € a 3,58 €, dos panettones Antica Scala de 8 € a 10 € y dos paquetes de Activia de 5,99 € a 7,98 €. Sin tarjeta ya no se promete ese saldo como ahorro de la cesta. Estas correcciones son locales. Los importes de los recibos guardados se conservan.

### Folleto de Alcampo del 26 al 31 de diciembre

De las seis altas sin imagen del folleto 500, dos representaban los mismos filetes de lomo de cerdo. La primera lectura daba 6,95 €/kg al público y 6,26 €/kg con Club Alcampo. Otra lectura del distintivo de socio repetía 6,26 € en el campo del precio general. También se había creado una segunda oferta de pechuga que trataba los 5,91 €/kg del club como importe de la bandeja.

El lector separa el precio de socio aunque aparezca repetido en la casilla de precio normal. Si no consta un precio de venta independiente, el distintivo no crea otro artículo. En una tienda que aplica el descuento al pagar sí puede servir como precio de socio de un artículo ya conocido, con la unidad impresa. Las condiciones incompletas solo permiten publicar el precio para todos. «No acumulable» no indica por sí solo un saldo futuro.

Se localizaron ocho opciones con el mismo importe en el precio de venta y en el de socio entre los folletos históricos aplicables. Cuatro conservaban un importe ordinario independiente. De las cuatro restantes, dos correspondían al folleto 500, una era otra opción del mismo aguacate y otra un precio exclusivo de la aplicación de Carrefour.

En una transacción de prueba con las cuatro páginas y las 17 decisiones guardadas se pasó de seis productos y cinco promociones a cinco y cuatro. Al repetir la lectura se obtuvo el mismo resultado. Con y sin tarjeta se seleccionó el lomo de 6,95 € y la bandeja de pechuga de 4,17 €. Al recuperar el duplicado retirado, la opción de equivalentes permite usar el lomo correcto y la exigencia de la referencia exacta avisa de la falta. Las cinco fichas conservadas enlazaban con sus páginas correspondientes. No se modificó producción.

Una cesta de seis líneas que costaba 34,37 € pasó a 35,06 € los días 27, 28 y 31. Para el 1 de enero solo quedaba la pechuga a su precio ordinario de 7,55 €, con cinco faltas explícitas. La consulta del catálogo descarta los artículos exclusivos de folleto al terminar su página, aunque siga activo el indicador de disponibilidad de la noche anterior. En la réplica anterior a la ingesta coincidieron las 1.130 comprobaciones de 226 referencias en cinco fechas. Quedaban 105 el 1 y el 6 de enero y ninguna el día 7.

### Clasificación de las altas de la mañana

Se cruzaron las 108 incorporaciones con sus fichas, candidatos y motivos de clasificación. De las 34 referencias sin asignar, 27 eran de E.Leclerc, cuatro de Alcampo, dos de Dia y una de Mercadona. En las asignadas se identificaron tres incidencias en las páginas 1, 4 y 14 del folleto «Felices Precios» de E.Leclerc. El texto «Sabor nata» pertenece a un roscón de 850 g y se interpretó como helado. El nombre de las gulas arrastra el del pez espada anterior. La marca «BEBE» hizo que la mermelada 0 % de 230 g se clasificara como alimentación infantil. Lupa tiene las variedades de fresa y melocotón de la misma marca y formato. La oferta de E.Leclerc no especifica el sabor.

El lector empareja cada relleno del roscón con su referencia numerada. A 12,95 € la pieza, el de crema de 1.200 g corresponde a 10,79 €/kg y el de sabor nata de 850 g a 15,24 €/kg. Si falta una de las dos referencias se descarta la lectura ambigua. El fin del precio por kilo del pez espada separa las gulas de 3 × 200 g por 12,75 €. También se recupera una ración de 130 g por 3,99 €. En la réplica, las primeras candidatas de los dos roscones y del lote de gulas fueron las fichas 19530, 18665 y 21464. La búsqueda de candidatos por sí sola no asigna la ficha.

Las fotos de otras siete referencias confirmaron la marca Bebé en cinco fichas de fruta para untar de 230 g. Se probó cambiar las cinco fichas de «Mermelada infantil» a «Mermelada y confitura» en la réplica. Las siete recuperaron entre las candidatas su ficha del sabor correcto. La clasificación nueva reconoce la marca en este formato y respeta las indicaciones explícitas de edad. Para el surtido del folleto, los controles rechazaron las 16 candidatas de la prueba y aceptaron «Mermelada 0 % (varias variedades)» en la categoría 203. No se llamó a un modelo ni se guardaron los cambios. La corrección de las fichas ya asignadas en producción sigue pendiente.

### Revisión de las 34 altas sin asignar

Se contrastaron los títulos y las decisiones con las fichas del catálogo y se leyeron las siete fotos disponibles. De los 27 artículos de E.Leclerc, 24 anuncian alternativas. Por ejemplo, las barritas Krissia se evaluaron como complemento de desayuno, aunque el catálogo contiene las cuatro variantes de surimi anunciadas. Atribuir la oferta solo a las barritas proteicas excluiría otras tres opciones.

Cuatro propuestas pasaron las comprobaciones de unidad, precio, candidatura y destino de la réplica. Se conservan para revisión y no se han aplicado.

| Referencia | Ficha propuesta | Evidencia y límites |
|---|---|---|
| 1112316 | 23917, tequila blanco | La misma línea José Cuervo Especial Silver de 70 cl figura en Alcampo (103118). Dos tequilas Silver mencionan también «reserva», por lo que la palabra aislada no basta. |
| 1112300 | 100, cerveza lager | Alimerka ofrece Molen Bier de 50 cl (18204). La misma marca figura también en cerveza especial en otros formatos. |
| 1131132 | 29645, tortitas de maíz con oliva y cebollino | Coinciden la marca, el sabor y los 114 g con la referencia 64062. La coincidencia no autoriza a copiar etiquetas dietéticas. |
| 1075272 | 32420, compresas con alas de noche extra | La foto confirma ocho unidades. Las siete referencias de esa ficha tienen la fragancia sin determinar. «Control de olor» no identifica un perfume. |

En las seis restantes falta una equivalencia completa. El bálsamo no indica que sea una crema ni un aceite. El arroz incluye tanto pescado como marisco. Las dos gallinas carecen de peso contrastado para compararlas por kilo. La gamba rebozada y la almeja japónica en conserva requieren distinguir la especie sin cambiar la preparación. El origen y la uva del tinto Lagar de Robla no se pudieron verificar en la etiqueta.

## Precios anunciados de Lidl y Aldi

Lidl publicaba el precio normal y un descuento posterior en el mismo folleto. Antes de empezar la oferta, el recomendador dejaba fuera 90 referencias que sí tenían precio normal en la ficha. Ahora se comprueba que la oferta y el precio normal correspondan al mismo producto, zona, periodo e ingesta. Cuando se exige Lidl Plus, el descuento se aplica solo al indicar que se dispone de la tarjeta. El precio normal deja de estar disponible al caducar la página si la cadena no ha aportado otra referencia válida.

Se probaron las 90 referencias para cinco fechas con y sin tarjeta. Las 900 comprobaciones de precio, disponibilidad y tipo de oferta coincidieron con el folleto. El 27 de diciembre el pan de la abuela y el kiwi amarillo sumaban 5,18 €. El 31 costaban 4,98 € sin tarjeta y 3,98 € con ella.

Aldi había publicado 46 precios antes de la fecha de inicio. De ellos, 31 tenían precio normal y 15 carecían de él. El catálogo muestra el primero e indica el descuento futuro cuando corresponde. Los productos sin precio vigente esperan al día de la oferta. El cambio de día de las promociones y de la caché sigue la hora de Madrid aunque PostgreSQL use UTC. Las alertas no cuentan un precio de referencia como una bajada observada.

En la réplica había 41 de esos 46 productos con categoría. Se revisaron sus fichas y los 2.717 productos de Aldi con precio vigente y categoría. Los importes, el orden y cuatro límites de precio coincidieron con un cálculo independiente. Se comprobaron también los mínimos y el orden de las 28.855 fichas genéricas disponibles ese día. Las 46 referencias de Aldi coincidieron en 230 comprobaciones de la cesta para cinco fechas.

Al calcular en la réplica una compra de enjuague bucal y crema hidratante para el 28 de diciembre, el resultado fue 17,50 €. La aplicación señaló que esperar al día 30 ahorraba 6,96 €. Al seleccionar esa fecha se obtuvieron los 10,54 € anunciados. El 4 de enero el resultado volvió a 17,50 €.

## Promociones tras una ingesta parcial

Las lecturas parciales de Dia conservaban cinco promociones abiertas del 15 de diciembre aunque la cadena ya publicaba otro precio. El gambón crudo 9936, por ejemplo, seguía marcado en oferta a 10,99 € por una promoción de 8,79 €. Al comprobar el precio observado en la zona desapareció el distintivo de las referencias 9936, 12043, 12053 y 194836. Los pralinés 11090 conservaron su descuento independiente de tarjeta de 4,39 a 3,51 €. Ninguna observación histórica se modificó.

En la réplica se contrastaron los totales con y sin promoción para las doce cadenas. De 71.232 productos con ficha y zona comprobada, 5.197 cumplían las condiciones de promoción. Las 1.173 filas revisadas de los listados y las búsquedas individuales de los cinco artículos de Dia coincidieron con el cálculo independiente. Las fechas de fin y los avisos de próximas ofertas también respetan la zona.

## Precios que llevan más de 48 horas sin comprobar

Antes de la ingesta del 27, las 196 referencias antiguas de Dia correspondían a 183 fichas genéricas. Se mantenían 179 precios de más de diez días. La ausencia en una ingesta parcial no demuestra que un producto se haya retirado. Se conserva el último precio con su fecha. Cuando el precio por unidad coincide, el catálogo y las opciones de la lista prefieren la observación reciente. El caldo de pollo Dia Al Punto de un litro a 0,75 € aparecía dos veces. En la ficha se muestra primero la referencia 241683 del 26 de diciembre, seguida de la 12146 del día 15. El optimizador mantiene el desempate por identificador de la decisión 0013 y puede elegir la antigua al pedir caldo sin fijar una referencia.

Seis descuentos sin fecha de fin solo se habían visto en lecturas antiguas. El catálogo dejó de anunciarlos como promociones vigentes. Al comprobar de nuevo los filtros de las doce cadenas se encontraron 5.191 referencias en promoción entre 71.218 con ficha, precio vigente y zona verificada. Se contrastaron los totales, 1.173 filas y los mínimos de las 28.855 fichas genéricas sin diferencias. En portada, el límite de 48 horas se aplica antes de elegir la mejor alerta de cada ficha. Al reproducir las 183 fichas de Dia se conservaron los mismos tres avisos. Una prueba sintética confirmó que una oferta antigua ya no tapa una bajada reciente.

Para estimar el ahorro con tarjeta se comunica la comprobación más antigua de las dos cestas, incluso si corresponde a una tienda que no aparece en la ruta elegida. En Chrome a 375 píxeles, los bombones y el gratín de Dia sumaban 7,98 €. El aviso de Club Dia identificó el 10 de diciembre como fecha del cálculo de 1,80 € de ahorro y pidió comprobar la oferta. Al activar la tarjeta, el total estimado fue 6,18 € y ambas líneas identificaron la última oferta vista. Un descuento abierto sin fecha de fin no se presenta como anunciado para el día de la compra.

## Comparaciones de precios de El Corte Inglés

El catálogo anterior al despliegue de la I25 mostraba el código postal 28224. Para comparar precios se aplica el mismo límite que en la web, el 27 de diciembre a las 00:00 de Madrid. La API excluye las observaciones anteriores antes de calcular el precio mínimo de los avisos. Un precio nuevo tampoco genera una bajada por comparación con el histórico de otra zona.

En la réplica anterior a la ingesta del 27, 7.472 de las 28.859 fichas genéricas tomaban como referencia una observación sin confirmar de El Corte Inglés. En 969 había otra opción verificada. Las otras 6.503 mantienen el acceso a los productos, el precio observado en cada envase y el aviso de zona, sin anunciar un mínimo para León. Cuando se aplican filtros de precio u oferta se exige una observación verificada. Al ordenar por precio, los importes sin confirmar quedan al final.

Se contrastaron por separado el orden del catálogo y los datos de las 28.859 fichas con un cálculo independiente. Coincidieron los 22.356 mínimos locales y las 6.503 fichas sin mínimo. En Chrome, a 360 píxeles de ancho, se abrieron cinco fichas de cada grupo. La mermelada de cereza (90) toma ahora los 9,97 €/kg de Lupa. El preparado para cocido (140) conserva el envase de 5,05 € con su aviso.

La cesta solicitada se puede consultar con su aviso. El cálculo del ahorro tiene en cuenta todos los envases empleados en los dos planes, incluida la tienda de referencia que no se muestra. Si falta confirmación de zona en alguno, se omite la comparación. El asistente puede seguir comparando los tiempos. El precio «desde» de una categoría se calcula con las tiendas verificadas. Si no queda ninguna, se puede elegir la categoría sin mostrar el mínimo.

Los planes guardados y los tickets conservan los importes originales. Se ocultan las comparaciones al recuperar un plan con líneas sin verificar de El Corte Inglés. Para cada tienda se guarda la fecha de observación más antigua de todas sus líneas. La fecha de aceptación del plan no permite inferir esa información. Los registros antiguos no identifican qué tienda se utilizó como referencia oculta.

### Selector de entrega y listados

La respuesta del 27 contiene el botón «Cambiar entrega». El formulario de código postal no aparece en la captura inicial. Si se indica un único código distinto, la I27 permite abrir el selector una vez en la sesión nueva y usar un formulario visible que solo pida el código postal. Exige que la cabecera pase a mostrar el destino y comprueba después el código de cada página. No usa los productos de la página de apertura. Si falta la cabecera o hay códigos contradictorios, no abre el selector. Una denegación o una discrepancia posterior descarta todos los productos de esa lectura.

Se reprodujeron la entrada de la ejecución 285 y las 863 páginas de la 229 con sus huellas verificadas. Para 24001, sin un formulario operativo, la lectura terminó antes de pedir secciones. Al indicar 28224 como prueba de control se recuperaron las 20.471 referencias de las once secciones. No se contactó con la tienda ni se incorporaron estos precios a León. El cambio real de zona sigue sin confirmar.

Las 863 páginas contenían el número de páginas y de productos. Nueve secciones coincidieron exactamente con su recuento. Lácteos anunció 923 y tenía 924 referencias distintas, y Bebés anunció 437 y tenía 438. Se admiten referencias adicionales. Si faltan productos anunciados, se repite una página, se contradicen los totales o se alcanza el límite de páginas, la lectura queda incompleta y se conserva la disponibilidad de los productos ausentes.

La reconstrucción de promociones desde archivos también descarta la lectura completa si un listado carece de zona, indica otra o se deniega el acceso. Se ensayó la selección de datos en modo de solo lectura sobre las 14 ejecuciones de ECI con 5.298 respuestas registradas. Ninguna aportó observaciones de promociones válidas para 24001. Se detuvo el análisis de cada ejecución al encontrar la primera causa de exclusión. Las promociones históricas almacenadas no se modificaron.

## Ingesta diaria

`INGEST_PARALLEL_SOURCES` admite de uno a tres orígenes simultáneos. Por defecto son tres. Las zonas de cada cadena se leen en orden y Alcampo y Carrefour comparten un lector de RadarSuper. Se conserva la pausa entre solicitudes a cada origen. Los reintentos por error transitorio esperan a que acaben todas las primeras lecturas. Una denegación impide el segundo intento y detiene las zonas restantes del mismo servidor. La consulta opcional de ofertas de Carrefour y su catálogo de RadarSuper se tratan por separado. La clasificación se ejecuta una sola vez al final.

En PostgreSQL de pruebas se solaparon tres lecturas con el mismo código de zona, SKU y contenido de captura. Cada una guardó su precio y su propio archivo. Con los tiempos observados en las doce ingestas del día 26, el reparto teórico pasa de 86 min 36 s a 38 min 20 s si ningún lector se ralentiza. La estimación excluye el trabajo posterior de clasificación, folletos y fotos. Falta medir la duración real con las tiendas. El proceso de producción de la I26 mantiene la ejecución secuencial.

Se construyeron las tres imágenes de la I27 con etiquetas de prueba. En el contenedor del trabajador sin red externa, los adaptadores de Dia, Lupa y Carrefour abrieron simultáneamente tres navegadores contra un servidor local y cada uno cerró el suyo. La API y la web empaquetadas pasaron los dos recorridos de Chrome con la réplica.

La comprobación de salud del trabajador espera el evento de arranque de APScheduler y comprueba que siga vivo ese proceso. En el primer ensayo de reinicio, un archivo persistente dio un falso positivo dos segundos antes de que arrancara el nuevo programador. Con el archivo en memoria temporal, `docker compose up --wait` esperó al nuevo arranque. Esta señal no certifica el éxito de la última ingesta.

### Seguimiento del día 27 en la I26

El proceso programado comenzó a las 05:07 sin intervención manual. Mercadona (278) terminó con 4.339 referencias. Se retiraron ocho, regresaron dos y apareció una nueva. Los dos cambios contabilizados en precios corresponden a la entrada de un bálsamo facial de 50 g por 4,50 € (1068560) y a los guantes de nitrilo de talla mediana (3109). Los guantes conservaron los 1,95 € por paquete y volvieron con dos unidades, igual que las tallas pequeña y grande. Ninguna de las 167 revisiones de la I26 cambió de estado en ese corte.

Dia (279) completó una lectura por primera vez desde la 130 tras ocho lecturas parciales y varios fallos. [check_dia_coverage.py](../../scripts/check_dia_coverage.py) ahora compara también la siguiente lectura completa y comprueba la integridad de cada captura. Las lecturas 266 y 279 contaron 5.324 referencias cada una. Entraron cinco y desaparecieron otras cinco. Las 207 ausencias de la lectura parcial anterior también se confirmaron. Las 212 bajas calculadas coincidieron una a una con las de producción y afectaron a 198 fichas genéricas.

En turrones y dulces navideños se leyeron seis de 44 referencias. La protección de una semana mantuvo a la venta las Hojaldrinas Mata (11476), vistas por última vez el día 23. Las otras 37 ausentes ya superaban ese plazo. De las 196 referencias antiguas de Dia que se veían de madrugada, solo quedó esa. El caldo duplicado 12146 dejó de estar disponible y se actualizó el 241683.

Gadis (280) terminó con 10.658 referencias y sin cambios de precio. Alimerka (281) leyó 7.122, retiró una y modificó cuatro precios. Bajaron los turrones duro y blando de Delaviuda y las almendras rellenas de El Almendro. Subió la almeja babosa. De las cuatro fotos de Alimerka que devolvían 404, dos cambiaron de dirección en la nueva lectura (16950 y 18813). Queda comprobar las copias tras el proceso diario de fotos.

Lupa (282) completó la lectura a las 05:51 con las mismas 8.440 referencias disponibles, sin cambios de precio ni cantidad. Dos direcciones de imagen cambiaron. Las 167 revisiones de la I26 seguían con 120 aceptadas y 47 pendientes al iniciar Froiz.

Froiz (283) completó la lectura a las 05:59. Se reprodujeron las 203 capturas, incluidas 202 páginas de catálogo. Los 7.039 productos y sus direcciones de imagen coincidieron con producción, incluidos 20 sin identificador de foto. Salió una escoba y cambiaron los precios del calamar, el choco y una bolsa de gominolas.

En El Corte Inglés (285), a las 06:05, la petición inicial devolvió HTTP 200. La única página guardada indicaba entrega en 28224 en lugar de 24001. Se comprobó su integridad y se reprodujo el rechazo de la zona. Se conservaron los 21.443 precios registrados, con 20.471 disponibles y última observación el 23 a las 01:58. Las dos ejecuciones anteriores del día 26 habían fallado con HTTP 403. El código postal incorrecto ya figuraba antes del viaje a Alemania del día 23 por la tarde. Estas lecturas no permiten atribuir el fallo al viaje.

E.Leclerc (287) terminó a las 06:06 con 202 referencias, 87 altas nuevas, tres regresos y un cambio de precio previo. La comprobación de los folletos y los saldos figura en la sección de E.Leclerc. Carrefour (288) leyó 10.452 productos y registró 30 cambios de precio. El catálogo de RadarSuper terminó correctamente. La consulta opcional de ofertas de la web de Carrefour se detuvo al primer HTTP 403. No se repitió.

Alcampo (289) terminó a las 06:21 con 15.126 productos leídos. Respecto a las 03:15 hubo siete altas, 41 bajas, 39 regresos, 243 cambios de precio en referencias existentes y ocho cambios de medida en esta cadena. A las 06:23 habían terminado 11 de las 12 lecturas con éxito. Las 167 revisiones de la I26 seguían con 120 aceptadas y 47 pendientes. No se detectaron cambios de nombre, medida ni asignación en esas referencias.

La clasificación de las 06:24 procesó 102 artículos sin errores. Asignó 51 a fichas existentes, creó 17 fichas y dejó 34 sin colocar. El proceso de folletos trató 19 publicaciones, seis para las tiendas de la zona. Leyó cuatro páginas y reutilizó 107. En los dos lotes de vino de Carrefour que se habían simulado con cuatro botellas, la actualización normal de la I26 ya reflejó ese recuento en producción. Los precios quedaron en 20 € y 25 €, equivalentes a 6,67 y 8,33 €/l.

Tras el refresco de las fichas y de los folletos había 91.656 referencias disponibles, 99 sin asignar y 50 con revisión pendiente. Se conservaron las 120 aceptaciones y las 47 pendientes de la revisión original. A las 06:37:57 el proceso diario terminó de copiar 39 fotos. De las 91.558 fichas de producto que devolvía el catálogo, 88.048 tenían copia local, 2.733 usaban la dirección de Aldi, 773 carecían de URL y cuatro de Alimerka seguían sin copia (16950, 18403, 18813 y 20254). El cambio de dirección de dos de ellas no resolvió la incidencia.

El control de precios registró cuatro incidencias nuevas de Alcampo. La captura de los picos sin gluten (89540) anunciaba una oferta a 0,95 € por 100 g. En el perejil (95523) se confirmaron 4,54 € y 2,28 € por los mismos 50 g en las dos lecturas. El producto 95477 solo se llama «CARMENCITA» en ambas páginas. Su tarifa corresponde a 100 g tanto a 3,82 € como a 5,60 €, pero la marca por sí sola no identifica la especia. La referencia de vino (101876) subió de 1,18 a 1,95 € según el histórico y quedó fuera de las capturas comprobadas. La revisión no modificó las clasificaciones automáticas.

La miniatura local de 95477 muestra «Sazonador Air Fryer Verdura». Es la única referencia activa cuyo nombre completo coincide con una marca del catálogo. La etiqueta visible no permite corroborar los 100 g ni demuestra que el contenido de la dirección genérica siga siendo el mismo tras el cambio de precio. La referencia continúa en revisión sin atribuirle el peso de los envases para pollo o pescado.

### Medidas tras la vuelta a la venta

Las ocho variaciones de medida de Alcampo incluían siete cambios de peso y una conversión de unidades. En la uva blanca sin pepitas (85229) se guardaron 500,8 g a 3 € pero las medidas que consultan las sustituciones seguían indicando 1 kg. A las 06:27, entre todas las cadenas, 109 productos disponibles con tamaño carecían de la medida correspondiente y once conservaban otra cantidad. La I27 actualiza los datos conjuntamente en cada lectura, incluso cuando no se ejecuta la clasificación general.

Cuando el título decía «al peso», el plan podía repetirlo en el lugar de la cantidad. La pantalla ahora usa la medida que devuelve el cálculo. Se reprodujeron los siete pesos y precios de Alcampo en una transacción de prueba y se revirtió. En Chrome a 360 px se comprobaron los siete renglones por 27,53 € en total, entre ellos la uva a 3,00 € por 500,8 g y el pimiento italiano a 1,25 € por 502 g.

Al volver a la venta, los caramelos Smint (94023) aún apuntaban a una ficha retirada que comparaba por unidades. La ficha de destino compara por kilo. La I26 registró 0,0383 €/ud por 150 caramelos y después trasladó el producto a la ficha por peso. La I27 sigue las fusiones antes de calcular el precio unitario. En la réplica conservó los 105 g a 54,7619 €/kg y el precio de 5,75 € sin abrir un cambio ficticio en el histórico. El mousse de pato de 100 g (89026) volvió a su ficha vigente a 5,24 €.

Estas dos fichas y la uva se probaron con observaciones reconstruidas a partir del catálogo y los nombres. Sus páginas no estaban entre las capturas locales. Tampoco estaba la del champiñón «1/2 kg» (97832), que figuraba como 2 kg a 1,08 €. Se reprodujo el error usando el denominador como tamaño de la tarjeta. Con una única fracción inequívoca la I27 recupera los 500 g y los 2,16 €/kg que constan en los cuatro intervalos anteriores. Se conserva el formato cuando hay varios pesos o un multiplicador.

## Páginas de Carrefour y Alcampo

El lector de RadarSuper leía todas las páginas pero solo archivaba la primera de cada categoría. De las 263 primeras páginas conservadas de las ingestas 275 y 276, 40 de Carrefour y 58 de Alcampo enlazaban una segunda. Esto impedía volver a comprobar varios formatos, entre ellos dos referencias de Alcampo de la tabla siguiente.

La I27 archiva cada respuesta correcta con su URL y su contenido comprimido, sin hacer peticiones adicionales. Conservar más páginas aumenta la memoria ocupada hasta guardar la ingesta y el espacio en disco. Las 263 páginas originales ocupaban 77,1 MB sin comprimir y 12,3 MB comprimidas. Falta medir el incremento con una ingesta completa.

Se reprodujeron los dos índices y las 263 páginas sin red, devolviendo un error por cada captura ausente. El lector recuperó 15.857 de las 25.448 referencias vistas por las dos ingestas, contando también los últimos precios conocidos. Faltaba la página de categoría de 9.591 referencias. Entre las recuperadas había 7.009 referencias de Carrefour y 8.278 de Alcampo con precio vigente.

Ambas lecturas quedaron parciales, sin autorizar bajas. Una ficha de pan de queso mostraba un guion en lugar del precio. Se registra como descarte y cuenta para el límite de errores del lector. Si una página anunciada repite otra de la categoría, resulta ilegible o queda truncada al alcanzar el límite de páginas, tampoco se confirman bajas.

En 17 de las 1.053 páginas del 23 al 26 de diciembre coexistían datos estructurados y tarjetas visibles. En esas páginas del 23, leer solo los datos estructurados ocultaba 846 precios por kilo o litro y 36 avisos de último precio conocido. El lector toma la tarjeta visible y conserva los productos que solo están en los datos estructurados. Un guion en la tarjeta impide reutilizar un precio oculto. Las 36 referencias ya se habían actualizado o retirado el día 26.

### Cuando el formato de la tarjeta contradice el nombre

En 35 productos de Carrefour, el formato de la tarjeta contradecía el nombre y el precio publicado por kilo o litro. El lector conserva la medida escrita en el nombre si es inequívoca, coincide en unidad y reproduce el precio unitario al céntimo, mientras que la medida de la tarjeta no lo hace. Se excluyen pesos múltiples, recuentos, saltos de un orden de magnitud y unidades incompatibles. Se mantiene la regla de la decisión 0016 cuando falta el formato de la tarjeta.

Al comparar las 15.857 referencias con el lector anterior cambiaron 32 con precio vigente y tres con un último precio conocido. Las 35 medidas anteriores se comprobaron en la réplica. Ningún importe por envase cambió. En el ensayo de una lista para el 28 de diciembre, la cantidad pedida y los productos genéricos se mantuvieron.

| Pedido en Carrefour | Antes | Con las medidas contrastadas | Nuevo importe |
|---|---:|---:|---:|
| 360 g de porciones vegetales | 1 × 720 g | 2 × 180 g | 7,70 € |
| 500 g de galletas con cereales | 1 × 520 g | 1 × 520 g | 2,59 € |
| 1,5 kg de costilla | 3 × 700 g | 1 × 1,7 kg | 8,99 € |
| 1 kg de calabacín | 1 × 1,2 kg | 2 × 750 g | 2,48 € |

El presupuesto pasó de 34,65 € a 21,76 €. La primera estimación dejaba cortas las porciones y el calabacín y compraba dos bandejas de costilla de más. En las galletas siguió ganando una alternativa de 520 g más económica. Se comprobaron los importes y contenidos por línea y se revirtió la transacción. Las 35 correcciones siguen en la I27 local.

La comprobación de los cuatro días abarcó 63.640 observaciones de 16.085 referencias distintas. Las 35 correcciones de Carrefour se mantuvieron estables los cuatro días. En las páginas mixtas también se recuperó la medida de 19 productos a partir de la tarifa publicada. No cambió ningún importe por envase ni ninguna URL de foto.

## Referencias fuera de la cola y formatos

La opción `--unassigned` de [check_catalog_reviews.py](../../scripts/check_catalog_reviews.py) incluye los productos disponibles sin ficha genérica aunque no tengan una revisión pendiente. En el corte anterior a la ingesta, 47 de los 65 tenían una revisión pendiente y 18 estaban fuera de la cola. Las 18 se revisaron contrastando las fotos, descripciones, medidas y fichas alternativas disponibles. Se identificaron diez propuestas de equivalencia y ocho sin correspondencia suficientemente clara. Ninguna contaba con un EAN verificado.

Al probar las diez propuestas, el precio por kilo del Twix White de Alcampo impedía reconocer el de Aldi. En «5 × 2 × 23 g) 230 g» el lector solo multiplicaba los dos últimos factores. El total impreso confirma los diez elementos. Si falta el total, se exige la forma explícita «pack 3 × (2 × 25 g)». Al reproducir los 102.247 nombres se encontraron tres cambios.

| Referencia | Cadena | Peso anterior | Peso correcto | Precio del envase | Precio por kg corregido |
|---|---|---:|---:|---:|---:|
| 93772 | Alcampo | 46 g | 230 g | 5,00 € | 21,74 € |
| 93770 | Alcampo | 50 g | 150 g | 2,90 € | 19,33 € |
| 21823 | Gadis | 50 g | 150 g | 2,99 € | 19,93 € |

Para Alcampo se usaron los títulos del respaldo porque las capturas no incluían esas páginas. Para Gadis también se comprobó el precio por kilo de la captura original. Tras corregir las tres medidas en la réplica, las diez propuestas superaron los controles de unidad, precio y ruta de asignación. Se revirtió la prueba completa. Estas propuestas y la rotación de E.Leclerc no se han aplicado en producción.

### Paquetes que contienen otros paquetes

Al probar el cambio de marca apareció un gel de dos envases de 50 lavados contabilizado como 50. En la réplica se comprobaron 11.917 observaciones activas con medidas en unidades y un solo envase registrado. Siete títulos indicaban dos recuentos explícitos y el dato de origen solo recogía uno. Seis estaban disponibles y otro había salido de la venta. La regla conserva los totales ya calculados, los formatos ambiguos y las medidas expresadas por peso o volumen.

Se simularon cuatro referencias disponibles de Carrefour (84324, 78610, 78629 y 84276). Los recuentos cambiaron de 50, 50, 10 y 50 a 100, 100, 40 y 100 respectivamente. Los cuatro productos costaron 43,89 € en ambos cálculos. Se revirtió la simulación y se verificó la recuperación de los datos iniciales. La corrección de la lectura queda local y no se modificaron las fichas de producción.

En Chrome a 375 px se probó una lista de cinco productos de Carrefour con selección exacta por 196,70 €. Antes de corregir los envases, la alternativa de 85,91 € sustituía un paquete de 100 lavados por 64 al partir de un recuento erróneo de 50. Al aplicar la regla en la réplica, la web ofreció 109 lavados y un total de 90,40 €. El aviso previo recogió las cuatro variaciones de cantidad, incluidas las dos reducciones. Al aplicar la opción se verificaron los contenidos y el importe final, sin desbordamiento horizontal.

### Café por cápsulas y lotes de peso variable

En las capturas 276 y 289 la ficha de café descafeinado Dolce Gusto (154085) dice «3 x 16 ud 297 g», pero repite solo 16 unidades en el campo de tamaño. El peso total era correcto. En la réplica, de 102.247 observaciones, 42 cambiaron el número de piezas, 41 de ellas disponibles. Ninguna cambió de peso ni volumen por esta regla. Solo el café se comparaba por unidades. El precio pasó de 0,7469 a 0,2490 €/cápsula. Para 48 cápsulas en Alcampo, la propuesta pasó de dos envases por 14,14 € a uno de 48 por 11,95 €.

Se revisaron 79.615 observaciones en 1.319 capturas del 23 al 27. Tres lotes con jamonero o productos adicionales indicaban un intervalo de peso, repetían su límite superior como formato y daban el importe del lote como precio por kilo. Los tres se comparan por lote. Se conserva el peso cuando hay una tarifa independiente o una medida concreta.

Al reproducir en la réplica los 8.312 productos de Alcampo recuperables de las 125 capturas de la lectura 289 cambiaron las medidas de los tres lotes y el café. Los importes de venta y la disponibilidad coincidieron en todos los casos. Se comprobó que la medida de cada producto coincidía con su tamaño almacenado y se revirtió la transacción. Las páginas ausentes impiden extender el resultado a las 15.126 referencias.

## Precios por unidad y alertas

En 30 de las 91.764 referencias disponibles, el redondeo a céntimos mostraba «0,00 €/ud». Por ejemplo, 200 bastoncillos de Gadis (28793) cuestan 0,77 €. La web muestra 0,0039 €/ud y mantiene los 0,77 € del envase. Por debajo de 0,05 € por unidad se conservan hasta cuatro decimales. Se abrieron las 30 fichas en Chrome a 360 píxeles de ancho y se comprobaron los importes y el ajuste a la pantalla.

Algunas cadenas redondean el precio unitario publicado a dos decimales. Las fichas, las opciones de la lista y las alertas calculan el mínimo dividiendo el precio por el contenido total del envase antes de redondear. Esta regla se aplica también al precio anunciado para una oferta próxima. El histórico conserva las observaciones originales para detectar cambios de formato.

Con los filtros de fecha y zona de las alertas, cambió el conjunto de referencias que alcanzaban el mínimo en 389 fichas genéricas. Doce tenían bajadas recientes afectadas. Al reproducir sus 117 registros históricos en la réplica con todas las cadenas, pasaron de siete a diez alertas de bajada. Aparecieron cinco, desaparecieron dos que no eran las más baratas por unidad y tres cambiaron de referencia al reconocer los empates reales. Las otras dos se mantuvieron. La transacción se revirtió.

## Comprobaciones

- Con la web compilada de I27, Chrome sin conexión y datos de prueba en el formato de I26 se reabrió una compra del día anterior en 360 y 1.280 px. Conservó la marca del carro y el ticket de 1,05 €. Al finalizar se pudo repetir la petición de 750 ml de leche sin lactosa aunque se había comprado un litro. Un ticket previo de 3,45 € sin detalle de líneas siguió intacto, sin ofrecer una repetición que habría requerido inventar los artículos. Al recargar se conservaron ambos tickets y no se envió ninguna escritura.
- A las 10:56 la lectura de producción confirmó las cifras de las 10:34. También respondieron los 19 recursos locales comprobados de la web I26 y la consulta de salud a través del servidor web. Las réplicas temporales ya estaban retiradas.
- Con las imágenes finales de ensayo de la API y la web pasaron los tres recorridos de Chrome. Para incluir el de 30 productos en `npm run e2e:real`, activar `E2E_TRIP_LARGE=1` y `E2E_TRIP_OFFLINE=1` con `E2E_TRIP_API` y `E2E_BASE_URL` apuntando a la misma web local empaquetada con una base desechable y las fotos de prueba. Pasaron también las 599 pruebas unitarias web, 60 recorridos simulados, TypeScript y la compilación.
- En el paquete de la API, [check_shopping_trip.py](../../scripts/check_shopping_trip.py) con `--large --runs 20 --preload` dio una mediana de 1,332 s y un p95 de 2,591 s, con dos paradas y cero faltas en las veinte repeticiones. La precarga tardó 3,819 s aparte y la sustitución, 1,030 s. Se midieron lectura local y cálculo con el motor de rutas, sin incluir la interfaz. También se repitieron sobre la réplica la lectura de los folletos de Carrefour y la caducidad de E.Leclerc, con reversión comprobada.
- Con la distinción de fruta y el control de valoraciones anteriores pasaron las 5.058 pruebas de servidor con PostgreSQL desechable y las comprobaciones de Ruff en 429 archivos, incluidos los tres scripts de revisión. Se contrastaron las 36 faltas de fruta con los nombres y los tipos de las referencias de cada cadena. Seis peticiones exigían una variedad ecológica, un origen o una indicación protegida sin coincidencia en alguna tienda.
- El control de producción de las 10:34 volvió a comparar los precios por zona con la copia de las 03:15. Se mantuvieron los 91.656 productos disponibles, 99 sin asignar y 50 con revisión pendiente. Entre las 167 revisiones de la I26 seguían 120 aceptadas y 47 pendientes, sin cambios de nombre, medida ni asignación.

- Con la I27 empaquetada antes del ajuste de fruta pasaron los dos recorridos con Chrome y la API de ensayo, la repetición de los cuatro litros y el cambio de tallas a 360 px. El trabajador sin red externa abrió y cerró tres navegadores concurrentes ante un servidor local y pasó las 14 pruebas simuladas de entrega de ECI. Compose validó la configuración de ejemplo. En otra base vacía, la subida a la migración 0044, la vuelta a la base y la nueva subida terminaron con 63 tablas públicas.

- Con la lectura de tallas y el tiempo de las paradas pasaron las 5.031 pruebas de servidor. Tras ampliar la revisión de envases y corregir las peticiones de leche se repitieron 607 pruebas de interpretación, recomendación y catálogo, además de Ruff. Con las dos pestañas de sustitución pasaron TypeScript, la compilación, 597 pruebas web, 60 recorridos simulados y dos con la API local.

- Con el desglose de envases pasaron las 1.336 pruebas del recomendador, el optimizador y la API del asistente, Ruff, TypeScript, la compilación, 575 pruebas web y los dos recorridos con la API local. A los 54 recorridos simulados se añadió y verificó por separado la compra de una línea con dos referencias.

- Tras corregir los nombres de E.Leclerc y la clasificación de las mermeladas pasaron las 1.086 pruebas de ingesta y entrada al catálogo, además de Ruff. Se reprodujeron las capturas locales de 13 ingestas y se comprobó la rotación completa de la 287 en la réplica.

- Con la corrección del Club Alcampo y la caducidad en catálogo pasaron Ruff y 880 pruebas de la API, el recomendador y los folletos. Se repitieron las comprobaciones de 28.855 fichas y 59.515 combinaciones de ficha y cadena. Tras reiniciar la API de ensayo pasaron las 720 consultas de fotos y los dos recorridos con Chrome y la API local.

- En Chromium sin conexión pasaron 14 casos del selector de ECI, incluido el cambio de código postal con confirmación en el listado. Se probó también una discrepancia posterior, la falta del botón, formularios ajenos, botones de compra y consentimiento, y denegaciones 401, 403 y 429. Las respuestas y los controles posteriores al botón de apertura se simularon.
- Tras proteger las promociones archivadas y los orígenes compartidos pasaron las 1.042 pruebas de ingesta con PostgreSQL desechable y las comprobaciones de Ruff.

- Con la parada de las descargas automáticas pasaron 147 pruebas de la API de fotos y catálogo, el proceso diario y el lector de Dia. Se validaron la denegación de la página de entrada y de la propia foto, el cierre del navegador y la ausencia de redirección automática tras el rechazo. Tras reiniciar la API local se contrastaron 720 fichas repartidas entre las doce cadenas.

- Con la selección de fotos y los enlaces de origen pasaron las 347 pruebas de API, TypeScript, la compilación, 572 pruebas de interfaz, 54 recorridos en Chrome con datos simulados y dos con la API local. En Chrome a 375 px se comprobaron la foto genérica del lambrusco, las cuatro referencias de Alimerka y cuatro ejemplos de las demás cadenas, incluido el enlace descartado. Todas las peticiones a comercios externos se bloquearon durante esa comprobación.

- Con la actualización de medidas, las referencias reactivadas y los lotes pasaron Ruff y 1.636 pruebas de ingesta, asignación, fusiones y recomendador. El ensayo de siete productos, incluida la compra de 48 cápsulas, y la reproducción de 8.312 referencias se realizaron en la réplica y se verificaron ambas reversiones.

- Con la caducidad de León y la exclusión del saldo pasaron 1.663 pruebas de ingesta, API y recomendaciones y dos recorridos con la API local en Chrome. Tras ajustar las tarjetas disponibles pasaron Ruff, 105 pruebas de los dos lectores y las cadenas, TypeScript, la compilación y nueve pruebas de preferencias. La API local ofrece Club Dia, Club Lupa, Lidl Plus y Club Carrefour.

- Con las equivalencias de distinta medida pasaron las 1.639 pruebas de recomendador, asistente y API. Después del ajuste del mensaje de falta pasaron Ruff y 95 pruebas de recomendaciones y explicaciones. Chrome a 375 px mostró el motivo del descarte de los 32 lavados y el total parcial de 1,50 € para las toallitas.
- Con la comparación de cantidades y los recuentos de paquetes pasaron 1.631 pruebas del recomendador, asistente y API, 993 pruebas de ingesta, Ruff, TypeScript, la compilación, 572 pruebas web y los dos recorridos con la API local en Chrome.

- Pasaron 4.737 pruebas del servidor con PostgreSQL desechable y las comprobaciones de Ruff. Se validó la configuración de Compose con el archivo de ejemplo. A las 03:15 se guardó localmente el estado previo a la ingesta para contrastar precios, medidas, disponibilidad y asignaciones por referencia y zona. El archivo comprimido está fuera de Git.
- Con la base y el volumen de fotos montados, `smart-basket-photos --audit` cuenta las referencias con ficha por estado y cadena. `--audit decode` comprueba además cada WebP local. Ninguno descarga imágenes ni escribe en la base.
- Se contrastaron las 60 primeras fichas genéricas de cada una de las doce cadenas con sus productos en una réplica del catálogo. Las 720 respetaron el filtro y se comprobó también que una referencia sin categoría no devolviera una ficha.
- Tras los ajustes de precios por unidad y zona pasaron las 332 pruebas de la API y Ruff. Tras los cambios para referencias retiradas pasaron 340 pruebas del recomendador y de la API del asistente.
- Tras comprobar la fecha de compra en las páginas de folleto pasaron 1.480 pruebas de folletos, recomendador y asistente. Los cambios de promociones pasaron 334 pruebas de la API y Ruff.
- Con los precios anunciados de Aldi y Lidl pasaron 668 pruebas de la API, el recomendador y ambos lectores, además de Ruff. Se comprobaron los tipos, las 51 pruebas de la cesta y la compilación web. Los dos recorridos de Chrome con los servicios de ensayo volvieron a pasar.
- Tras los cambios de antigüedad y tarjeta pasaron 1.627 pruebas de la API, el recomendador y el asistente, 566 pruebas unitarias web, TypeScript y la compilación web. Tras distinguir una oferta abierta de una anunciada volvieron a pasar Ruff y las 94 pruebas de fechas y recomendaciones.
- Con los controles de paginación pasaron Ruff y las 959 pruebas de ingesta. En PostgreSQL se reprodujeron dos días de Alcampo. Cuando la segunda página repitió la primera, el producto que faltaba conservó su precio, su disponibilidad y la fecha anterior. Se pudieron recuperar las dos versiones de la página.
- Tras contrastar los formatos de Carrefour pasaron las 1.283 pruebas de ingesta y recomendación. Se amplió y comprobó por separado la repetición de una compra con una falta temporal entre dos precios.
- Tras reproducir las bajas de Dia y las páginas mixtas pasaron 981 pruebas de ingesta, 1.629 del recomendador, asistente y API, 569 pruebas web, Ruff, TypeScript y la compilación web. Los dos recorridos de Chrome con la API de ensayo y el motor de rutas también pasaron.
- Pasaron 565 pruebas unitarias de la web y 53 recorridos con respuestas simuladas. Los dos recorridos con la aplicación compilada, el motor de rutas y una réplica de 37 tablas pasaron en Chrome. La repetición sobrevive al cierre sin conexión. Tras reconectar se puede calcular sin recargar la página.
- [check_shopping_trip.py](../../scripts/check_shopping_trip.py) mantiene una única vista de los datos durante las repeticiones. Comprueba que cada línea se contabilice una vez, que las sumas cuadren y que el plan sea estable. Al sustituir una línea, las demás conservan su tienda y referencias. En dos tandas de veinte listas de 30 líneas hubo dos paradas y cero faltas en todos los cálculos. Las medianas fueron 2,341 y 1,874 s y los p95, 4,706 y 3,123 s. Se observó un máximo de 7,974 s en la primera tanda. La segunda incluyó los controles de estabilidad y la sustitución tardó 1,353 s. Estos tiempos incluyen la interpretación local y el cálculo, sin modelo externo, precarga ni pintado de la web. Por sí solos no validan el tiempo de extremo a extremo.
