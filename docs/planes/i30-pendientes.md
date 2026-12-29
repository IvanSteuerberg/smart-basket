# I30 · Seguimiento de producto

**La I30 sigue abierta.** Al retomar el trabajo, leer esta lista y las [comprobaciones de compra online](i30-compra-online.md). Actualizar este documento al cambiar una cifra, resolver un punto o encontrar un impedimento. Antes de dar algo por cerrado, comprobar la versión desplegada y anotar qué se ha verificado. Una publicación no cierra por sí sola la iteración.

## Criterios acordados con el autor

- ECI sigue en la ingesta, en la comparación online y en el recomendador. Para el piloto se asume el mismo precio online en 24001 y 28224. Conservar el origen real y el histórico de BI. No se ha comprobado que todas las tarifas de ambas zonas sean idénticas.
- La aplicación se puede usar a cualquier hora. El filtro de apertura es opcional. No pedir un día de compra ni añadir avisos por esta equivalencia de códigos postales.
- La IA activa es parte del producto. Hasta recibir la clave de OpenAI, mantener las reglas temporales y distinguir las simulaciones de las llamadas reales.
- La prueba móvil con cinco participantes reales es opcional. El autor no ha decidido realizarla. Hay cero observaciones y las pruebas automáticas de navegación no cuentan como participantes.
- Mantener el registro de actividad. La memoria final, la presentación y el vídeo quedan fuera de este trabajo. No trasladar automáticamente pendientes a otra iteración.

## Pendientes comprobables · 29 de diciembre de 2026

| Área | Última evidencia | Condición de cierre |
| --- | --- | --- |
| Ingesta autónoma de ECI | La lectura 316 aporta 18.784 referencias disponibles. El lector ha reproducido 863 páginas archivadas y 20.471 productos. La prueba en vivo recibió un 403 en la consulta del catálogo antes de enviar el código postal. | Comprobar una descarga completa nueva del proceso diario con el perfil persistente. El catálogo disponible y la reproducción local no demuestran esa descarga. |
| Agentes y recomendador | Las tres cestas mixtas incluyen ECI y no tienen líneas ausentes. La API y el proceso diario usan reglas. | Con la clave disponible, comprobar en vivo las decisiones, la latencia, el gasto y la respuesta a fallos. |
| Vigilante | Al inicio había 1.373 alertas abiertas, 714 pendientes de juicio, 393 clasificadas como posibles errores y 266 como eventos de mercado. Las 184 de prioridad alta se solapan con esos grupos. | Revalidar en cada barrido, revisar las discrepancias con evidencia nueva y contrastar el primer lote diario. Una alerta de precio por sí sola no prueba un error. |
| Equivalencias | Antes del lote adicional había 1.185 sin ficha entre 89.832 productos disponibles, 1.080 de ECI. Diez estaban listos para revisión y 1.175 aplazados. Los 23 de la cola manual ya están incluidos. | Asignar solo con variante, unidad y precio compatibles. Reintentar los casos ambiguos cuando haya atributos suficientes y cotejar la copia tras cada lote. |
| Fotos | Faltan 751 enlaces individuales. El desglose y las fuentes contrastadas figuran más abajo. | Volver a cotejar cuando las cadenas publiquen imágenes del SKU exacto. |
| Ofertas | Hay cobertura de los folletos locales guardados. La API de frescos en promoción de Carrefour respondió 403 y el índice de Alcampo, 429. | Confirmar una actualización nueva de ambas fuentes cuando acepten la consulta. Respetar los límites del servidor. |
| Previsiones | De las 1.499 pendientes de contraste ninguna estaba vencida. | Contrastar al disponer de una observación posterior al fin de cada campaña. Comprobar Gadis desde el 30 de diciembre y Froiz desde el 7 de enero. |

## Trabajo comprobado en la I30

- **Validación.** Pasaron 784 pruebas de ingesta, catálogo y vigilante con PostgreSQL aislado, junto con los controles de formato y análisis estático. El lote adicional de 25 formatos y seis equivalencias se ha simulado en solo lectura. El lote anterior de 22 equivalencias ya figura en la copia del repositorio.
- **Vigilante.** El detector reprodujo 1.640 casos. El selector anterior repetía 193 de los primeros 200. En el ensayo final en modo de reglas, 131 de los seleccionados no tenían alerta abierta y 69 aportaban cambios. Se revisan primero los riesgos altos y, a igual gravedad, los casos nuevos. El modelo puede rotar por las revisiones anteriores. El cierre de alertas desaparecidas sigue usando el barrido completo. La simulación no modifica las decisiones guardadas.
- **Formatos.** El contraste de las 89.832 referencias dio 25 correcciones reproducibles. Hay 17 multipacks, siete lácteos que se comparaban por los gramos de proteína y un peso con una coma decimal separada. El lector comprueba la cantidad de partida y conserva las cantidades que ya son totales. No multiplicar automáticamente los pesos de barritas o cubitos de caldo. No corregir unidades dudosas por precio solamente.
- **Recuento de piezas.** En otras nueve tarjetas de Carrefour de la lectura 314, el campo estructurado de una unidad describe el envase. El nombre indica 3, 4, 10, 24, 26 o 32 piezas. La reproducción de las nueve tarjetas con el lector corregido conservó el precio de venta y calculó el precio por pieza. La bandeja de merluza de 4 a 6 unidades no declara una cantidad exacta. Este cambio se aplica a nuevas lecturas y queda fuera del lote manual de 25.
- **Alertas de alta prioridad.** De las 184 del corte inicial, 178 comparan importes por unidad y seis comparan precios de venta con la lectura anterior. Las seis variaciones coinciden con los importes de los intervalos guardados. La bajada de las galletas Whittard de 19,95 a 5,95 € tiene respaldo de oferta web. En las cinco subidas no hay evidencia suficiente para sobrescribir el precio de venta. De las 25 correcciones simuladas, 20 se solapan con alertas abiertas, 16 de ellas altas.
- **Cola manual.** De 1.178 registros pendientes, 375 corresponden a productos asignados y 780 a productos sin ficha fuera de venta. Solo 23 siguen en venta sin asignar. Se filtran al exportar y se conservan para futuras reactivaciones. Entre los 23 figuran 13 referencias de herramientas, ropa o accesorios de Aldi y artículos con la variedad sin especificar. No asignar una lasaña de «distintas variedades» a la de pollo, ni inferir un sabor de helado.
- **Fotos.** De las 751 ausencias, 692 proceden de folletos (355 Lidl, 106 E.Leclerc, 226 Carrefour y 5 Alcampo). Para las otras 59 se cotejaron las capturas por referencia y nombre. Alimerka (21) y Lupa (11) solo ofrecieron iconos genéricos, Froiz (20) y ECI (6) no aportaron una URL válida y el enlace histórico de Gadis (1) devolvió 404. No se sustituyeron por fotos de otra variante.
- **Lidl.** Los 17 precios de más de 48 horas coinciden con el precio habitual de básicos de marca propia y están dentro de los 21 días de conservación. Se mantuvieron con su fecha real.
- **Carrefour.** La ingesta 314 leyó 10.453 referencias. La ficha secundaria del pan de queso Mordi & Godi de 253 g publica un guion en el precio. La misma lectura sí recogió el producto a 3,49 €. La otra incidencia afecta a la API de ofertas, independiente de esa ficha. Están las 57 páginas de los dos folletos locales (28 y 29), con 282 ofertas vinculadas, 36 omitidas y 17 sin correspondencia. Al revisar esas 17 se encontró que el barquillo de turrón de 120 g de la página 24 ya figura a 3,15 € desde la página 2 del mismo folleto. No duplicar la oferta. Las fresas de chocolate blanco no acreditan la variante con chocolate blanco y con leche.
- **Alcampo.** Los cuatro folletos vigentes con centros asignados en León tienen sus 54 páginas (16, 19, 15 y 4). Incluyen 17 ofertas vinculadas y dos omitidas. Los folletos sin centros locales no se cuentan como páginas que falten.

## Cómo verificar

- Revisar la cola con `scripts/check_catalog_reviews.py` en modo de lectura. Los informes detallados quedan en `data/`, fuera del repositorio.
- Cotejar las capturas con `scripts/check_eci_archive.py` y la tanda diaria con `scripts/check_parallel_ingest.py`.
- Probar las compras con `scripts/check_shopping_trip.py` y los componentes de IA con `scripts/check_openai_agents.py`, diferenciando simulaciones de llamadas reales.
- Ejecutar las pruebas del vigilante, el catálogo y la ingesta con PostgreSQL aislado. Usar `scripts/catalog_snapshot.py compare` para contrastar la copia con la base.
