# I29 · Cierre técnico del producto

## Dos formas de ejecución

El modo de reglas mantiene la compra operativa mientras se espera la clave de API. Guarda las preguntas del catálogo para su revisión. La [configuración de OpenAI](../../compose.openai.yaml) se activa por separado. Su [comprobación](../../scripts/check_openai_agents.py) acepta una lista sintética, una observación de precios, una comparación de artículos y una imagen generada localmente. La prueba sin red recorre estos cuatro casos con respuestas simuladas. El acceso a los modelos y la latencia real requieren una prueba con la cuenta del proyecto.

| Trabajo | Configuración inicial | Comprobación |
| --- | --- | --- |
| Interpretar una lista, leer estantes y proponer cambios | Terra | El ejecutor comprueba las acciones. El optimizador calcula los importes. |
| Vigilar precios | Luna | El detector acota las acciones y conserva la confianza de la respuesta. |
| Clasificar referencias | Terra | Hasta 25 productos por ejecución. Los restantes siguen disponibles para revisión. |
| Leer y contrastar folletos | Terra | Se conservan las comprobaciones de fechas, ámbito y producto. |

La [simulación](../../experiments/llm-benchmark/README.md) dio 83,63 USD para 31 días con 25 altas diarias en el escenario de carga alta. Se configuró una previsión de gasto máxima de 90 USD, acumulada entre los dos servicios y sin reinicio automático. El saldo disponible de la cuenta se desconoce. Las peticiones se reservan antes del envío y se liquidan según el consumo declarado. Una respuesta sin datos de consumo deja una reserva que debe conciliarse. La prueba de concurrencia permite una única reserva de 2,50 USD cuando dos procesos compiten por 3 USD de margen. Las [tarifas](https://developers.openai.com/api/docs/pricing) dependen de la longitud de cada petición y del uso de caché. Los tokens de razonamiento ya están incluidos en la salida de Responses.

## Catálogo y almacén analítico

En el lote `c5a87202` se registraron 18 asignaciones. Nueve utilizaron fichas existentes y nueve necesitaron ficha propia. Se verificaron los artículos, las unidades y los formatos en la misma transacción. La bandeja de uvas se mantuvo aparte porque comparar una bandeja con una uva individual habría alterado el precio unitario.

Se recuperaron 57 recomendaciones y 765 líneas de los días 5, 7 y 8 de diciembre. Tras la reparación coincidieron los identificadores, cantidades, precios e importes de 1.585 recomendaciones y 14.021 líneas con los datos transaccionales. El trabajo diario busca recomendaciones ausentes anteriores a la ventana de tres días y reconstruye únicamente las fechas afectadas.

## Fuentes de León

En la lectura 317, DIA devolvió HTTP 200 para la segunda página de la categoría L2195 con las 20 referencias de la primera. La dirección del menú redirigía al listado de mejillones. El enlace publicado en el documento, `/conservas-caldos-y-cremas/mejillones/pag-2/c/L2195`, devolvió las otras 12 referencias para 24001. Se acepta un único enlace relativo de la misma categoría y de la página siguiente. El lector sigue comprobando el código postal, los identificadores y la cantidad total. La [auditoría de cobertura](../../scripts/check_dia_coverage.py) reconoce ambas formas de paginación. La lectura 318 terminó con 5.322 productos y cero errores. Entre las 464 respuestas archivadas se utilizó una vez el enlace HTML.

El Corte Inglés conserva la lectura 316 y el perfil privado del proceso diario. La lectura de invitado y el trabajo programado siguen teniendo resultados distintos. No se ha demostrado una causa del rechazo HTTP 403 del servidor. El índice de Carrefour mostró cuatro folletos. Los dos aplicables tenían sus 28 y 29 páginas archivadas. El índice de Alcampo devolvió HTTP 429 incluso al repetir la comprobación varios minutos después. Estos resultados no invalidan los precios ya leídos. Los folletos y los precios se evalúan con sus fechas reales.

## Despliegue y comprobación

Las dos imágenes desplegadas en local coincidieron con los 240 archivos Python de la aplicación. La migración 0045 quedó aplicada con el saldo de gasto y las reservas a cero. La API y el proceso diario se mantuvieron en modo de reglas. El perfil de El Corte Inglés se reabrió sin red y se comprobó la programación de las 05:07 de Madrid.

La copia del catálogo incluyó 105.027 asignaciones, también las de artículos retirados, y 961.773 valores de características. La comparación con la base no encontró discrepancias. La reconstrucción de las lecturas 292, 304, 317 y 318 de DIA mostró diez recuperaciones únicas frente a la última lectura parcial y ocho referencias anteriores ausentes. No faltó ninguna categoría.

De las 89.832 referencias disponibles, 88.625 tienen ficha. Quedan 1.100 sin equivalencia en El Corte Inglés y 107 entre las demás cadenas. De las 1.207, once entran en la próxima revisión automática y 1.196 tienen una abstención reciente. Hay 23 revisiones manuales que se solapan con estos recuentos. Faltan 751 enlaces a fotos individuales, entre ellos las 461 referencias de Lidl y E.Leclerc procedentes de folletos.

Se repitieron dos compras con precios y rutas de León. Las tres líneas a pie dieron 5,03 € en Carrefour. Las treinta en coche dieron 47,45 € entre Alcampo y Alimerka frente a 51,21 € de referencia. En los dos casos se probaron las sustituciones y no quedaron líneas pendientes. Estas ejecuciones no miden todavía la calidad del agente de OpenAI en vivo.

## Prueba de uso en móvil

El [cronómetro de primera compra](../../scripts/check_first_shop.py) guarda en `data/` únicamente el tiempo, si se consiguió una recomendación, el número de errores y la puntuación SUS opcional. Se inicia con `python scripts/check_first_shop.py --record` y muestra los totales sin argumentos. Las cinco personas deben usar la aplicación por primera vez en un teléfono con la misma lista y sin recibir ayuda. Se mide desde la pantalla de lista vacía hasta la primera recomendación. El umbral es inferior a 120 segundos. Quien abandona sigue en el denominador. No hay observaciones reales todavía.
