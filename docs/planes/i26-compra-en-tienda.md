# I26 · Compra en tienda

**27 de diciembre de 2026 · León · Rama `feat/i26-compra-en-tienda`**

La iteración parte de la [I25](i25-compra-fiable.md) integrada en `main` en `d9e13bb`. El objetivo es que quien sale a comprar pueda seguir el plan hasta la caja y contrastar el gasto con lo previsto.

## Compra e historial

1. Abrir el plan del día y pulsar «Empezar compra». Marcar los productos por tienda y comprobar el importe previsto de lo que ya está en el carro.
2. Elegir «Retomar compra en tienda» desde el inicio para continuar al cerrar el navegador. Si falta un producto, usar «No lo encuentro» y revisar la sustitución con conexión. Se conservan las marcas de las líneas que mantienen tienda, referencia y cantidad. Si cambia el contenido de una tienda, se solicita otra vez el importe de su ticket.
3. Indicar el total de cada ticket en euros, con coma o punto decimal. Un campo vacío nunca equivale a cero. «Comprar solo lo marcado» permite cerrar una compra parcial. Se excluyen del presupuesto los productos que se dejan fuera y las tiendas sin compra no piden ticket.
4. Revisar la diferencia frente al presupuesto. «Corregir tickets» permite editar importes sin cambiar la estimación ni las fechas originales. El gasto pagado se agrupa por cadena. El desglose por categoría usa los precios previstos porque el total del ticket no informa de lo pagado por producto. Solo se compara el pago con la referencia estimada de una tienda para una compra completa con referencia válida y zona comprobada.
5. Si la persona marca la opción de recordar elecciones, registrar los productos confirmados como hábitos en el perfil local. Se respetan las preferencias explícitas. El asistente recibe los hábitos por el mecanismo existente. Los importes de los tickets se quedan en el navegador.

El borrador local conserva una compra a la vez. Excluye la ruta, el origen personal y la conversación. La aplicación instalada permite retomar la lista y cerrar la compra sin red. Guarda una copia de las miniaturas WebP propias de la compra y la elimina al finalizar o descartar. Las fotos externas, las que todavía no se han descargado y las que el navegador no puede guardar pueden mostrar la bolsa de reserva. Al pasar la medianoche se puede terminar de apuntar tickets, pero no recalcular sustituciones sobre el plan de ayer.

## Ingestas

| Cadena | Evidencia y cambio |
|---|---|
| Día | La reproducción de la ejecución 266 con capturas locales conserva los 5.324 productos y reduce las respuestas de 733 a 465. Se comprueban zona, categoría, paginación y recuento del HTML. Las ejecuciones 228, 242 y 254 siguen parciales. El diagnóstico de nueve ejecuciones con [check_dia_coverage.py](../../scripts/check_dia_coverage.py) identificó 207 ausencias sin confirmación de retirada, 176 con última cantidad positiva y 31 a cero. En los recorridos 141 y 196 se observaron cantidades positivas y a cero para una misma referencia. No se aplicaron bajas. |
| Carrefour y Alcampo | La ejecución 275 perdió por tiempo de espera la categoría de café en cápsulas de Carrefour. Una lectura de comprobación del día 27 recuperó las 129 referencias. RadarSuper permite una única petición adicional por recorrido tras un tiempo de lectura agotado. Una página anunciada que vuelve vacía o con 404 deja el catálogo parcial. La pausa por denegación del catálogo se comparte entre las dos cadenas. Las ofertas de Carrefour tienen su propio origen. |
| El Corte Inglés | Los 20.471 precios del último catálogo procedían de páginas con envío a 28224. Se identifica la zona sin confirmar en la ficha y en el plan y se excluyen esos precios de los avisos de bajada. El lector desplegado el 27 comprueba el código postal. La I26 también descarta respuestas parciales ante un 401 o 429 posterior. El 403 impide confirmar el catálogo de León. Las denegaciones anteriores al viaje impiden atribuir el fallo a Alemania. |

## Catálogo

- [Revisiones](../../scripts/check_catalog_reviews.py). De 1.820 pendientes disponibles, 1.653 tienen una asignación posterior trazable sin conflicto. Quedan fuera del lote 47 en plazo de reintento, 91 de folletos, 17 con nombre cambiado y 12 con rutas discrepantes. El informe predeterminado es de solo lectura. El cierre exige la huella exacta y un registro local nuevo para deshacerlo.
- Las divisiones antiguas por unidad dejan de distinguir al hijo si hoy comparte la unidad del padre. En 91.699 referencias con canónico vigente, la corrección evitó 571 desvíos al reproducir desde la asignación actual y 24 desde la última entrada registrada. Son dos escenarios distintos.
- Volver a leer un folleto conserva una asignación posterior del catálogo. El [diagnóstico de reagrupaciones](../../backend/src/smart_basket/flyers/regroups.py) detectó 16 referencias cuyo refresco había revertido una decisión, entre ellas salmón gravlax asignado a jamón ibérico. Las 16 correcciones y el cierre de las 1.653 revisiones se ensayaron por separado en la réplica. Tras deshacer ambos lotes se recuperaron los recuentos y las sumas de comprobación de las tablas de productos, disponibilidad y revisiones.

## Revisión en producción del 27 de diciembre

Se comprobó la lectura completa de la copia de PostgreSQL antes de escribir. Las correcciones tienen registro privado, huella de las filas y comprobaciones de estado dentro de cada transacción. Las 1.653 revisiones con prueba de asignación posterior quedaron cerradas. Se revisaron las otras 167 una por una.

| Grupo | Revisadas | Resueltas | Abiertas |
|---|---:|---:|---:|
| Diferencia al reproducir las divisiones | 12 | 12 | 0 |
| Cambio de nombre | 17 | 17 | 0 |
| Folletos | 91 | 91 | 0 |
| Sin ficha inequívoca | 47 | 0 | 47 |
| **Total** | **167** | **120** | **47** |

- En las 167 cambiaron de ficha 40 productos de folleto y tres con nombre nuevo. Tres de los 40 ya estaban dentro de las 16 restauraciones anteriores. Se recuperaron los nombres y categorías de 16 fichas que mezclaban artículos distintos y se quitaron seis redirecciones erróneas de artículos retirados sin volver a ponerlos a la venta. No se deshizo la reagrupación 564 entera.
- El nombre del envase y la descripción actual permitieron separar la cola de rape fresca del congelado y actualizar los huevos rotos con pisto de verduras asadas. En dos frutos secos se retiraron características que habían dejado de estar documentadas. La ausencia de una mención a gluten o sal deja el dato desconocido.
- Se reprodujeron las medidas de las 91 ofertas. Seis cajas de dos más dos botellas contienen tres litros. Las cuatro vieiras pesan 360 g en total. Al contrastar [la página 21](https://radarsuper.com/img/s/chain-leaflets/carrefour/8155/page-021.jpg?width=1200&quality=80), el texto de dos unidades corresponde a las lasañas de 250 g y el canelón pesa 400 g. La corrección se guardó en la lectura y la oferta. Un precio por kilo contradictorio por sí solo no permite deducir un pack.
- En [la página 19 de vinos](https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-019.jpg?width=1200&quality=80), una botella de Bardesano cuesta 2,25 € y tres cuestan 4,50 €. Se corrigieron el precio base y la referencia de la promoción para no descontar dos veces. El [verdejo de la página 4](https://radarsuper.com/img/s/chain-leaflets/carrefour/8157/page-004.jpg?width=1200&quality=80) conserva el precio de 3,89 € por 75 cl. Se calcula el litro con esos dos datos porque la cifra secundaria impresa es incompatible.
- Las 91 medidas y precios coinciden con la reproducción final. De los 102.247 precios de venta solo cambió el Bardesano. La comprobación de las 102.247 filas de disponibilidad dio el mismo resultado. Quedan 47 revisiones pendientes entre los productos activos y disponibles, sin EAN, asignación histórica ni equivalente inequívoco. Incluyen 18 de Aldi y 15 de E.Leclerc. El informe individual y las copias permanecen fuera del repositorio.
- El catálogo exportado contiene 31.649 fichas con 100.788 productos y 925.279 valores de características. La instantánea mantiene el criterio de excluir asignaciones de método `flyer`, que dependen de la oferta y sus fechas. La copia de PostgreSQL y el historial de reagrupaciones conservan ese detalle.

## Validación

- La suite de backend pasó 4.599 pruebas, las migraciones de ida y vuelta y Ruff. Después del ajuste de pollo se repitieron las 295 pruebas del recomendador, incluida la nueva regresión. La web pasó TypeScript, la compilación, 546 pruebas unitarias, 50 pruebas con datos simulados y dos recorridos con la API real. Las imágenes de API y web se compilaron con una etiqueta de prueba independiente del despliegue de I25.
- La réplica de León contenía 102.247 precios y 57 tiendas activas, sin compras ni conversaciones de usuarios. Con el intérprete de reglas y el enrutador real, la compra de leche, arroz y yogur pasó de 3,59 € a 3,71 € al sustituir la leche, en una tienda y con cuatro minutos de trayecto. El ticket del ensayo es simulado.
- [Rendimiento local](../../scripts/check_shopping_trip.py) con `--preload --large --runs 20`. Las 20 listas de 30 líneas se cubrieron en dos paradas, sin faltantes. Precarga de 8,047 s, primera compra de 5,699 s, mediana de 2,315 s y percentil 95 de 3,581 s. La sustitución tardó 2,022 s y mantuvo la cobertura. La medición usa las reglas locales y excluye el modelo externo y el tiempo de presentación en el navegador, así que cubre solo parte de NFR-01.
- Es importante incluir las cinco tablas `category_consolidation*` en una réplica del catálogo. Al omitirlas, la pechuga quedaba sin traducción y «pollo» llegaba a proponer espinazo. Con las 37 tablas, la selección devolvía «Delicias de pechuga» empanadas a 3,69 € por 500 g. La regla de preferencia por carne fresca devolvió «Pechuga de pollo en filetes» a 7,59 € por un kilo en la misma prueba. Se comprobaron ambas fotos. Las peticiones que sí nombran el preparado conservan esa opción.
- [Prueba de compra](../../web/e2e/real/trip.e2e.ts). En `web/`, tras `npm run build`, usar `E2E_TRIP_API` con la URL de una API de pruebas local que tenga el catálogo y las miniaturas disponibles, `E2E_TRIP_OFFLINE=1` y `npm run e2e:real -- trip.e2e`. El ensayo guarda recomendaciones en esa base desechable. Chrome abre una segunda pestaña sin conexión, valida que se decodifican las tres fotos, completa la compra y verifica la limpieza de la caché y el desglose del historial.
- Si la misma instancia local de Caddy sirve la aplicación y la API de prueba, dar a `E2E_BASE_URL` y `E2E_TRIP_API` la misma URL de bucle local. Con `npm run e2e:real` se ejecuta también la comprobación de pollo, selección de leche, origen en el mapa y ruta calculada.
- Las pruebas de ingesta usan respuestas simuladas y capturas locales. La comprobación en vivo se limitó al índice y la categoría de café en RadarSuper desde un contenedor sin conexión a la base de la aplicación. Ningún ensayo cambió la disponibilidad, los precios ni las métricas de la aplicación en uso.
