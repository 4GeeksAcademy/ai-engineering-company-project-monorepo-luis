# Colas de Mensajes y Tareas Asíncronas — guía del proyecto

> **Fuente de verdad:** README oficial de 4Geeks para [Message Queues and Async Tasks / Colas de Mensajes y Tareas Asíncronas](https://github.com/4GeeksAcademy/ai-engineering-syllabus/blob/main/content/projects/ai-eng-message-queue/README.es.md), cohorte **Asynchronous processing and offloading**, tarea de cuenta **1042098**, slug `ai-eng-message-queue`. Esta guía adapta sus requisitos al monorepo de Nexova de Luis; si hubiera discrepancias, prevalece el README oficial.
>
> **Consulta:** README recuperado el 13 de diciembre de 2026. Tarea PENDING en la cuenta 4Geeks. El inventario API muestra títulos/estado, pero sus descripciones están vacías.

## Objetivo del proyecto

Implementar en el monorepo existente una cola de tareas asíncronas con **Celery y Redis**, para desacoplar de FastAPI una operación de duración relevante. La API debe encolar el trabajo y devolver `202 Accepted` con `task_id`; un worker independiente consume el mensaje; el cliente consulta el estado; los fallos se reintentan con backoff y, tras agotar los intentos, se registran en una Dead Letter Queue (DLQ) persistente.

Flujo esperado:

```text
Cliente → FastAPI (productor) → Redis (broker) → Worker Celery → resultado
                                  └────────────→ Flower (observabilidad)
                                               → registro persistente de DLQ
```

## Estado y contexto observado en el monorepo

- Repositorio de proyecto: `https://github.com/4GeeksAcademy/ai-engineering-company-project-monorepo-luis.git`.
- Existe Docker Compose en la raíz con `ui` y `backend`; todavía no declara Redis, worker ni Flower.
- FastAPI vive en `services/api/`; las rutas de telemetría están en `services/api/routers/telemetry.py`. El `GET /telemetry/report` genera un informe técnico mediante `services/telemetry/analysis.py` y usa caché en proceso.
- Existe un endpoint de análisis CSV de incidencias `POST /incidents/analyze` en `services/api/routers/incidents.py`. Lee el archivo cargado y analiza sus filas durante la petición; el tamaño máximo documentado es 25 MiB. El archivo cargado actualmente no tiene un almacén durable de referencia para que otro proceso lo lea.
- El proyecto tiene almacenamiento de telemetría separado en PostgreSQL/Supabase (`services/api/telemetry_storage.py`, migración `001_telemetry_events.sql`) y la API transaccional de inventario usa SQLModel/SQLite o PostgreSQL según configuración. No asumir que ambos motores o sus credenciales son intercambiables.
- Las dependencias Python están declaradas en `services/api/pyproject.toml` y `uv.lock`. El backend Docker construye desde `services/`; revisar `services/Dockerfile`, Compose y configuración de empaquetado antes de elegir cómo instalar/ejecutar Celery desde `services/`.
- El README de 4Geeks recomienda convertir la operación existente que más tarde responde. Antes de decidir, mide al menos una operación candidata con datos sintéticos y documenta el resultado. **No se presupone** que el endpoint CSV o el reporte sea el más lento.
- El mensaje en cola debe contener solamente IDs o referencias pequeñas. No mandar el CSV, un lote de eventos ni resultados completos en el mensaje. Para el análisis de CSV, resuelve cómo guardar temporalmente el archivo y compartir su referencia con el worker; el volumen debe tener límites, permisos y limpieza documentados.
- El README requiere que la DLQ guarde `task_id`, número de intento, error y timestamp en base de datos. No confundas ese registro con `pipeline_runs` o con el almacén append-only `telemetry_events`.
- Estado inicial observado al preparar esta guía: rama `docs/data-pipeline-design`, sincronizada con `origin`; árbol limpio. La guía de Background Processes anterior está en `background-process.md` y pertenece a otro proyecto, no reemplaza este entregable.

## Qué debes hacer

Estado conciliado con la implementación y las evidencias de las etapas inferiores. Los apartados históricos describen lo que se había validado en cada momento, no necesariamente el estado actual. Una casilla marcada indica que existe implementación y evidencia, no una garantía de funcionamiento en producción.

### 1. Infraestructura y configuración

- [x] Añadir Redis a `docker-compose.yml` con imagen oficial, puerto estándar `6379` publicado para desarrollo y política de memoria `noeviction`.
- [x] Añadir Flower como servicio de monitoreo, conectado al mismo broker Redis y accesible en el puerto `5555` durante desarrollo.
- [x] Configurar API, worker y Flower para que usen el mismo `REDIS_URL`; no codificar credenciales ni URLs de producción.
- [x] Mantener la topología dev reproducible. No activar servicios ni scheduler en producción sin configuración/autorización documentadas.
- [x] Definir healthchecks/dependencias de arranque razonables: esperar disponibilidad del broker no debe confundirse con garantizar que la API/worker ya están listos.

### 2. Celery y tareas

- [x] Crear la aplicación Celery en `services/` (por ejemplo `services/celery_app.py`) configurando Redis como broker y backend de resultados.
- [x] Revisar la estructura del proyecto Python, Dockerfile y cómo instala `services/api/pyproject.toml`; documentar un comando de worker que realmente importe la app Celery dentro del contenedor/entorno soportado.
- [x] Medir operaciones candidatas existentes y elegir una operación pesada de la API. Documentar endpoint elegido, latencias de referencia con entradas sintéticas y justificación.
- [x] Crear al menos una tarea Celery que encapsule esa operación existente. Mantener su semántica y evitar duplicar lógica de negocio.
- [x] Configurar `max_retries=3` y backoff exponencial, con demora creciente entre intentos; no reintentar de inmediato ni reintentar indefinidamente errores permanentes.
- [x] Definir timeouts de tarea y de dependencias. Configurar confirmación de mensaje después del éxito según la semántica de Celery elegida; explicar qué ocurre ante caída de worker y posible entrega duplicada.
- [x] Hacer la operación idempotente o proteger efectos laterales frente a redelivery/reintentos. El cliente puede recibir mensajes duplicados en sistemas distribuidos.
- [x] Mantener los mensajes ligeros: IDs/referencias y parámetros mínimos validados, nunca el archivo/lote/payload voluminoso.

### 3. Entrada de datos y ciclo de vida

- No aplica a la tarea elegida: almacenamiento temporal de uploads o lotes, sus límites, permisos y limpieza. El reporte consulta eventos ya persistidos y no recibe archivos.
- [x] Definir qué información del resultado es pequeña y segura para guardar en el backend de Celery y qué debe conservarse en almacenamiento durable consultable. No devolver ni registrar PII o contenido sensible innecesario.
- [x] Establecer expiración/retención de resultados; evitar que Redis se convierta en almacenamiento indefinido. La eliminación física de registros en la base requiere el comando de limpieza documentado.

### 4. Endpoints FastAPI

- [x] Cambiar el endpoint seleccionado para que valide/registre el trabajo, lo encole y responda inmediatamente con HTTP `202 Accepted` y `{"task_id":"..."}`; no esperar a que termine.
- [x] Añadir `GET /tasks/{task_id}` que devuelva `task_id`, `status` y `result` cuando exista.
- [x] Exponer estados reflejando Celery: `pending`, `started`, `success`, `failure`. Mapear explícitamente estados internos como `RETRY`/`RECEIVED` al contrato público y documentar ese mapeo.
- [x] Restringir resultados/IDs según la autenticación y privacidad del endpoint original; no permitir que consultar un ID revele el resultado de otro usuario si el recurso es privado.
- [x] Manejar Redis no disponible, ID desconocido y resultado expirado con respuestas claras y consistentes; no filtrar stack traces, credenciales ni argumentos del job.
- [x] El endpoint de encolado debe responder en menos de 200 ms bajo las condiciones de la prueba, independientemente del tiempo de ejecución de la tarea.

### 5. Dead Letter Queue y persistencia

- [x] Tras superar tres reintentos, registrar el fallo en una DLQ persistente con, como mínimo, `task_id`, número de intento, mensaje de error y timestamp.
- [x] Elegir/justificar una tabla o almacenamiento durable compatible con la arquitectura existente. Mantener la DLQ separada de `pipeline_runs` y de los eventos de telemetría.
- [x] Especificar el número total de ejecuciones intentadas sin ambigüedad: Celery `max_retries=3` normalmente significa hasta tres reintentos además del intento inicial; demostrar en prueba que el registro refleja el intento terminal esperado.
- [x] Evitar guardar secretos, tokens, contenido crudo o datos personales innecesarios en `error_message`; sanear errores externos sin perder diagnóstico útil.
- [x] Probar fallo de escritura en DLQ y documentar cómo se detecta; no declarar que el fallo quedó registrado si la persistencia también falla.

### 6. Worker y operación

- [x] Ejecutar el worker como proceso/servicio Docker separado de FastAPI. La API no debe arrancar workers en lifespan, thread ni background task local.
- [x] Documentar cómo levantar, observar y detener API, broker, worker y Flower, además de cómo reiniciar tras un fallo.
- [x] Comprobar que detener FastAPI no detiene el worker y que mensajes pendientes permanecen disponibles en Redis con la configuración documentada.
- [x] Mantener controles de concurrencia/timeouts para que trabajos bloqueados no agoten todos los workers.

### 7. Logs y monitoreo

- [x] Cada ejecución registra `task_id`, número de intento, estado resultante y duración.
- [ ] Los errores registran mensaje útil y completo conforme al README, evitando credenciales/PII y cuerpos completos de solicitudes. Se registra el mensaje seguro completo definido por la aplicación y el tipo de excepción cuando está disponible; no se registra el texto original de excepciones externas, que puede contener datos sensibles. Por tanto, el requisito literal de error completo queda como limitación para revisión.
- [x] Flower debe mostrar trabajos encolados, activos y completados; la demostración incluye al menos uno completado y uno fallido que aparezca en la DLQ. Las capturas y sus límites se describen en «Etapa 6: pruebas y evidencia».
- [x] Revisar que métricas/logs distingan enqueue, inicio, retry, éxito, fallo terminal y DLQ; evitar duplicar o exponer contenido del mensaje.

### 8. Pruebas y documentación

- [x] Añadir pruebas de la app Celery, endpoints, reintentos/backoff, DLQ y serialización de mensajes. Usar Redis local de test o sustitutos controlados para unit tests; no usar producción.
- [x] Probar integración con Docker Compose: Redis disponible, API enqueue, worker procesa, consulta muestra estados y Flower observa.
- [x] Medir el tiempo HTTP de enqueue y demostrar menos de 200 ms con tarea artificialmente lenta.
- [x] Demostrar reintentos con fallos controlados, backoff no inmediato y registro en DLQ tras agotar intentos.
- [x] Demostrar que el payload en broker contiene solo el identificador/referencia, no datos voluminosos.
- [x] Actualizar el README de API/servicio y documentación raíz del monorepo con arquitectura, variables, comandos, operación, límites y evidencias.
- [ ] No modificar tareas/proyectos anteriores fuera de lo necesario; conservar sus tests y contratos. La suite de API se repitió con éxito, con dos pruebas omitidas; no se ejecutaron todas las suites del monorepo. Ver «Suite ampliada de la API».

## Qué vamos a evaluar

- [x] Redis corre en Docker y los workers se conectan al mismo broker sin errores de configuración.
- [x] El endpoint modificado devuelve `202 Accepted` con `task_id` en menos de 200 ms, incluso si el trabajo tarda mucho más.
- [x] `GET /tasks/{task_id}` devuelve el estado correcto en cada fase del ciclo de vida y el resultado cuando está disponible.
- [x] Los reintentos automáticos usan backoff y no se ejecutan inmediatamente después de fallar.
- [x] Después de tres fallos consecutivos/reintentos agotados, la tarea aparece en la DLQ con `task_id`, número de intento y mensaje de error registrados en base de datos.
- [x] El worker es un proceso separado: detener FastAPI no detiene el worker ni elimina los mensajes en cola.
- [x] Los mensajes contienen solo IDs/referencias, no archivos, datos voluminosos ni resultados completos.
- [x] Flower muestra al menos una tarea completada y una fallida/en DLQ durante la demostración.
- [x] Redis, API, worker y Flower usan configuración común, documentada y libre de secretos versionados.
- [x] Las pruebas acreditan la operación elegida, manejo de fallos, duración, idempotencia/redelivery y persistencia de DLQ.

## Entrega exigida por 4Geeks

1. Completar los checklists de implementación y evaluación.
2. Hacer push de la rama del proyecto y abrir un Pull Request hacia `main`.
3. En el cuerpo del PR incluir:
   - Endpoint seleccionado y justificación basada en medición.
   - Captura de Flower con al menos una tarea completada y una en la DLQ.
   - Fragmento de log que muestre una ejecución con retry.
4. Añadir etiqueta `async-tasks` al PR.
5. Tras aprobación, hacer merge a `main`.

## Riesgos/decisiones que deben resolverse antes de implementar

- **Endpoint y entrada:** el README requiere seleccionar la operación más lenta. Si se elige `POST /incidents/analyze`, su upload no puede enviarse dentro del mensaje; hay que diseñar almacenamiento compartido temporal. Medir antes de decidir.
- **Empaquetado:** el módulo Celery propuesto en `services/` puede no estar incluido por el paquete configurado bajo `services/api/pyproject.toml`. Asegurar imports reales en desarrollo/Docker y documentar el comando probado.
- **Resultado y retención:** el backend de resultados Redis cumple consulta de estado, pero definir expiración y evitar respuestas grandes. No guardar datos sensibles por defecto.
- **DLQ:** persistencia de intentos terminales y su esquema deben acordarse con la base disponible; no usar la tabla append-only de telemetría para estado de tareas.
- **Disponibilidad:** Redis con `noeviction` devuelve errores ante memoria llena; documentar límites/alertas y el comportamiento de enqueue cuando el broker no acepta mensajes.
- **Exposición local:** Flower en puerto 5555 está requerido para desarrollo/demostración; no publicarlo sin protección en un entorno accesible externamente.
- **Requisitos de cuenta:** el material complementario dice que debe partirse de la rama `main` actualizada tras merge del proyecto anterior. Verifica que los cambios de Background Processes estén integrados antes de implementar para minimizar conflictos.

## Comandos del README oficial

El material oficial propone `uv add celery redis flower` y, como ejemplo, `celery -A services.celery_app worker`. Antes de usarlos, confirma el directorio/entorno de `uv`, el registro de dependencias y que el módulo es importable desde el mismo entorno que ejecutará el worker. No activar ningún comando de despliegue/producción ni exponer puertos públicos como parte de la preparación documental.

## Límites de esta auditoría

Este archivo convierte y adapta requisitos del README oficial, identifica arquitectura existente y riesgos de integración. **No implementa** Redis/Celery, no modifica endpoints ni Compose, no ejecuta servicios, no configura sistemas externos y no constituye evidencia de aceptación académica. Los criterios literales de 4Geeks permanecen en el README enlazado.

## Etapa 0: medición y selección inicial

Se compararon las dos operaciones candidatas mencionadas en esta guía, sin datos reales ni servicios externos:

| Operación | Entrada | Mínimo | Mediana | Máximo |
|---|---:|---:|---:|---:|
| `POST /api/incidents/analyze` | CSV de 50.000 filas, 5.200.101 bytes | 287,27 ms | 287,44 ms | 314,04 ms |
| `GET /telemetry/report`, caché fría | 50.000 eventos | 645,52 ms | 739,61 ms | 746,69 ms |
| `GET /telemetry/report`, caché caliente | Los mismos 50.000 eventos | 1,37 ms | 1,45 ms | 1,66 ms |

Cada resultado corresponde a cinco solicitudes secuenciales, después de una ejecución inicial de calentamiento. Para la caché fría se vació la caché antes de cada solicitud; para la caliente no se vació. Se midió con `perf_counter` alrededor de la solicitud y la comprobación de su respuesta, usando FastAPI `TestClient` en proceso, Python 3.13.2 y Windows 11. La autenticación del CSV es real y se prepara antes de medir; sus datos son sintéticos. Los eventos se cargan antes de medir en SQLite en memoria aislado, siguiendo el patrón de pruebas del proyecto.

**Selección inicial:** `GET /telemetry/report`, por su mayor mediana entre los candidatos cuando debe generar un informe sin caché. La caché actual dura 60 segundos: una conversión asíncrona debe considerar tanto aciertos como fallos de caché y el cambio de contrato para sus consumidores. El endpoint actualmente es público; el acceso al estado y al resultado no debe ampliar su exposición.

Esta comparación no demuestra que sea el endpoint más lento de toda la API ni predice latencias de producción: los volúmenes de CSV y eventos no son directamente equivalentes, SQLite no representa PostgreSQL, y `TestClient` no mide red ni despliegue. Antes de cerrar la elección, contrastar otros candidatos relevantes y cargas reales autorizadas si se dispone de ellas. Tampoco es evidencia del requisito futuro de enqueue inferior a 200 ms.

Para reproducir desde la raíz con un entorno que tenga instaladas las dependencias de desarrollo de la API:

```powershell
& 'services\api\.venv\Scripts\python.exe' -m scripts.benchmark_async_candidates
```

El script crea usuarios y eventos sintéticos en almacenamiento temporal o en memoria, comprueba los resultados y no requiere Docker ni una base de datos externa. Docker no estaba disponible durante esta medición. No se modificaron endpoints ni infraestructura.

## Etapa 1: infraestructura local

El perfil opcional `queues` incorpora Redis, un worker Celery independiente y Flower. La configuración, comandos y límites están en [el README de la API](services/api/README.md#local-queue-infrastructure).

Validación local del 13 de diciembre de 2026: Compose construyó los servicios; Redis respondió con `noeviction` y persistencia AOF activada; la API respondió `200` en `/health`; Flower respondió `200`; el worker respondió a `inspect ping`. Con la API detenida, una tarea integrada de Celery procesó el valor sintético `42` y devolvió el resultado por Redis.

Esta comprobación no valida todavía tareas de negocio, reintentos, DLQ, recuperación ante caída del host ni los endpoints asíncronos. La captura de Flower y la evidencia de fallos quedan pendientes para etapas posteriores.

## Etapa 2: registro y DLQ

La API y el worker comparten un registro independiente de tareas y una tabla de fallos terminales mediante `TASK_DATABASE_URL`: SQLite en un volumen local para desarrollo o PostgreSQL compartido para despliegues. El reporte elegido no recibe uploads, por lo que no se añade almacenamiento temporal de archivos.

Los resultados de Celery caducan a las 24 horas. Los registros terminales y la DLQ se conservan 30 días y se eliminan mediante una limpieza programada por el operador; sin esa ejecución pueden permanecer más tiempo. Los registros sin finalizar requieren seguimiento separado. Los comandos, permisos, visibilidad y límites están en [el README de la API](services/api/README.md#task-storage-and-retention).

Se verificaron SQLite compartido entre contenedores y tras reiniciar el worker, la migración y operaciones en PostgreSQL aislado, la expiración real de Redis y la reversión de la transacción si falla la escritura de DLQ. La integración con tareas reales, saneamiento de errores y autorización de consultas se implementará en las siguientes etapas.

## Etapa 3: ejecución del reporte

El worker ejecuta el generador existente de telemetría usando un ID como único argumento. El rango y el resultado agregado se guardan en la base de tareas; el resultado deja de ser consultable a las 24 horas y su limpieza física depende del proceso programado. La API todavía no encola trabajos: eso corresponde a la etapa 4.

Se acordaron cuatro ejecuciones como máximo (inicial y tres reintentos), esperas de 2, 4 y 8 segundos y límites de 70/90 segundos. Se comprobó un reporte sintético, una entrega repetida, recuperación de una reserva expirada, reintentos con PostgreSQL detenido, la DLQ tras el cuarto intento y el fallo explícito con rollback cuando la DLQ no puede escribirse. La caída real del host y la integración HTTP quedan pendientes de validación posterior.

## Etapa 4: API asíncrona

`GET /telemetry/report` ahora encola y responde `202` con un ID; el contrato síncrono anterior se conserva en `GET /telemetry/report/sync`. `GET /tasks/{task_id}` expone el estado y, al completarse, el informe agregado. Las tareas privadas no se exponen. El mapeo de estados, errores y el caso de publicación no confirmada están documentados en [el README de la API](services/api/README.md#telemetry-report-worker).

En Compose aislado se verificó el flujo hasta obtener un informe, los estados y errores, 404 para IDs privados/desconocidos, 410 al expirar y 503 con Redis detenido. Con el reporte bloqueado más de dos segundos, el encolado tardó 21,29 ms; una medición tras arrancar la API fue 150,57 ms. Son mediciones locales, no garantías de producción.

## Etapa 5: observabilidad y operación

Cada intento registra resultado y duración, además de eventos separados de inicio, reintento, fallo y DLQ. El [README de la API](services/api/README.md#monitoring-and-recovery) documenta Flower, inspección de la DLQ, memoria de Redis, recuperación y límites de confidencialidad.

En Compose aislado se observó en Flower una tarea exitosa y otra fallida; la segunda se confirmó separadamente en la DLQ con cuatro intentos. Los logs reflejaron las esperas de 2, 4 y 8 segundos y no contenían la contraseña sintética de PostgreSQL. Flower no sustituye la consulta a la DLQ y su historial no persiste tras reinicio. La captura de entrega y la validación final siguen pendientes de la etapa 6.

## Etapa 6: pruebas y evidencia

Las pruebas focalizadas del reporte síncrono y de tareas asíncronas finalizaron con **23 aprobadas** y una advertencia de deprecación de Starlette/httpx:

```powershell
services\api\.venv\Scripts\python.exe -m pytest -q services\api\tests\test_async_telemetry.py services\api\tests\test_telemetry_report.py
```

En Compose aislado, el mensaje pendiente en Redis contenía únicamente el ID y el worker lo procesó con la API detenida. Otra petición respondió `202` en 169,57 ms mientras un bloqueo PostgreSQL mantuvo la tarea activa más de dos segundos; después devolvió el resultado. Es una medición local, no una garantía de latencia de producción.

Al detener PostgreSQL, la tarea `0840174c-0d41-4769-b241-5cd11b21a40d` agotó cuatro ejecuciones y quedó registrada en la DLQ. Fragmento de los logs del worker:

```text
task_id=0840174c-0d41-4769-b241-5cd11b21a40d attempt=1 state=retry delay=2 error=OperationalError
task_id=0840174c-0d41-4769-b241-5cd11b21a40d attempt=2 state=retry delay=4 error=OperationalError
task_id=0840174c-0d41-4769-b241-5cd11b21a40d attempt=3 state=retry delay=8 error=OperationalError
task_id=0840174c-0d41-4769-b241-5cd11b21a40d attempt=4 state=dlq
```

La [captura de Flower](flower-stage6.png) muestra esa tarea fallida y tareas exitosas; la DLQ se consultó por separado. Los logs revisados no contenían la contraseña sintética usada en la prueba. El fallo de escritura de la DLQ se comprobó mediante un trigger SQLite: la transacción revierte y se informa el error, sin afirmar que el fallo haya quedado persistido.

El 17 de diciembre se comprobó adicionalmente Flower con Redis local y un worker temporal aislado con una tarea sintética sin argumentos, independiente del reporte y de Supabase. Una [captura](flower-active.png) muestra la tarea en `STARTED`; otra [captura](flower-received.png) muestra una segunda tarea en `RECEIVED`, reservada por el worker mientras la primera seguía ejecutándose. La lista Redis de esa cola ya estaba vacía: `RECEIVED` no demuestra que el mensaje permaneciera en la lista del broker. La demostración de tareas completadas, fallidas y DLQ es la prueba separada descrita arriba.

El 18 de diciembre se añadieron mensajes seguros completos a los logs de reintento, fallo y DLQ. Las siete pruebas focalizadas asíncronas pasaron; una comprobación aislada confirmó los mensajes de reintento y DLQ, el fallo de persistencia y la ausencia del detalle sintético de la excepción. Se mantiene la limitación sobre el texto original de errores externos indicada en el checklist.

Siguen sin demostrarse la elección del endpoint más lento de toda la API y la recuperación ante caída real del host. No se ejecutó toda la suite del monorepo.

## Recuperación de publicaciones

Las nuevas tareas se registran junto con una entrada persistente de outbox. El servicio `task-dispatcher` reintenta publicaciones no confirmadas cuando vuelven a estar disponibles Redis y la base de tareas. Una respuesta 503 con ID puede terminar en ejecución posterior; la entrega duplicada sigue siendo posible. La migración, operación y límites están descritos en el [README de la API](services/api/README.md#telemetry-report-worker).

En Docker aislado se detuvo Redis, se comprobó el 503 y la entrada pendiente, y se reinició Redis: el dispatcher republicó el ID y un worker completó el reporte con resultado consultable. La migración y el registro también se comprobaron en PostgreSQL aislado. Las pruebas focalizadas del reporte y la cola finalizaron con 25 aprobadas.

## Recuperación tras caída del worker

En un entorno Docker aislado se bloqueó un reporte en PostgreSQL y se terminó el contenedor del worker con `SIGKILL` durante el primer intento. Se conservó Redis y el volumen compartido de tareas, se liberó el bloqueo y se reinició el mismo worker. La tarea `779a9766-b2e9-46c6-844d-da9bcc859c19` se reentregó con el mismo ID y finalizó correctamente en el segundo intento, sin entrada pendiente en el outbox ni registro en la DLQ. Redis mostró `SUCCESS` y la API devolvió el resultado.

Transcurrieron aproximadamente 317 segundos entre el inicio del primer y el segundo intento, con el timeout de visibilidad de Redis configurado en 300 segundos. La contraseña sintética no apareció en los logs del worker. La prueba simula la pérdida del proceso, no demuestra recuperación ante caída real del host ni garantiza la persistencia de escrituras recientes de Redis.

## Suite ampliada de la API

En Windows se ejecutó `pytest -q --tb=short --maxfail=2 services\api\tests` sobre una copia temporal del commit y un PostgreSQL desechable: **367 pruebas aprobadas, dos omitidas y un error de preparación**. La URL de la integración PostgreSQL seleccionó `psycopg`, que no estaba instalado; al ejecutar únicamente esa prueba con `postgresql+psycopg2`, el driver declarado por el proyecto, **pasó**. No se repitió la suite completa, por lo que no se afirma una ejecución completa sin errores.

Las omisiones corresponden a una prueba que requiere `pass_fds` no disponible en Windows y a la comprobación del ejecutable `promote-admin`, cuya búsqueda en Windows no encontró el ejecutable instalado. Además, Prefect emitió un error de logging al cerrar su servidor temporal. Esta validación cubre la suite de la API, no todas las suites del monorepo.

El 17 de diciembre se repitió una vez la suite de API en una copia aislada del commit `68f9e22`, con PostgreSQL desechable y `NIGHTLY_TEST_DATABASE_URL` usando `postgresql+psycopg2`: **368 pruebas aprobadas, dos omitidas y 121 subtests aprobados**, con código de salida 0. La integración PostgreSQL que antes falló en la preparación pasó dentro de esta ejecución. Se emitieron dos advertencias de deprecación y Prefect volvió a registrar `ValueError: I/O operation on closed file` al detener su servidor temporal después del resumen. Las dos omisiones y el alcance limitado a la API permanecen; esto no acredita una suite completa del monorepo.

## Comparación ampliada de candidatos

Se amplió `scripts/benchmark_async_candidates.py` para comparar seis operaciones en una misma ejecución, con datos sintéticos aislados y sin servicios externos. La medición usa `TestClient` en proceso, Python 3.13.2 en Windows 11, un calentamiento y cinco solicitudes secuenciales por caso. Incluye la lectura y validación de la respuesta JSON; en las filas de caché fría se vacía la caché antes de cada muestra.

| Operación | Entrada o datos sintéticos | Mínimo | Mediana | Máximo |
|---|---:|---:|---:|---:|
| `POST /api/incidents/analyze` | CSV de 50.000 filas, 5.200.101 bytes | 281,64 ms | 328,49 ms | 509,59 ms |
| `GET /telemetry/report/sync`, caché fría | 50.000 eventos | 633,40 ms | 755,89 ms | 829,78 ms |
| `GET /telemetry/report/sync`, caché caliente | Los mismos 50.000 eventos | 1,41 ms | 1,56 ms | 1,76 ms |
| `GET /api/incidents/summary`, caché fría | 5.000 incidentes | 25,26 ms | 26,18 ms | 30,07 ms |
| `GET /api/incidents` | 5.000 incidentes; respuesta de 1.003.894 bytes | 105,97 ms | 108,48 ms | 116,60 ms |
| `GET /inventory/products`, caché fría | 300 productos y 10.000 movimientos | 16,64 ms | 17,36 ms | 18,03 ms |
| `GET /inventory/orders` | 10.000 movimientos; respuesta de 2.566.771 bytes | 241,60 ms | 362,70 ms | 403,83 ms |

El reporte sin caché tuvo la mayor mediana entre estos candidatos y volúmenes, lo que refuerza su selección para ejecución asíncrona. No demuestra que sea el endpoint más lento de toda la API: faltan otras operaciones, los volúmenes no son equivalentes, no se midieron cargas ni tráfico reales y SQLite en memoria no representa PostgreSQL ni la red de producción. Reproducir con:

```powershell
services\api\.venv\Scripts\python.exe -m scripts.benchmark_async_candidates
```
