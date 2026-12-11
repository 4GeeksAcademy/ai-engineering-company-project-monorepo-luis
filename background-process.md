# Procesos en Segundo Plano — guía del proyecto

> Instrucciones consolidadas del README oficial de 4Geeks para **Background Processes / Procesos en Segundo Plano** (cohorte **Asynchronous processing and offloading**, tarea 4Geeks `1031677`, slug `ai-eng-cronjobs`). Adaptadas al monorepo Nexova de Luis tras una inspección inicial. La especificación oficial es la fuente de verdad: si esta guía difiere de ella, prevalece el README oficial.
>
> Fuentes oficiales: [README en español](https://github.com/4GeeksAcademy/ai-engineering-syllabus/blob/main/content/projects/ai-eng-cronjobs/README.es.md) · [README en inglés](https://github.com/4GeeksAcademy/ai-engineering-syllabus/blob/main/content/projects/ai-eng-cronjobs/README.md).

## Objetivo

Automatizar la ejecución nocturna del pipeline de telemetría de Nexova. Un proceso independiente debe exportar a CSV los eventos de `telemetry_events` del día anterior (si el archivo aún no existe), lanzar el pipeline y registrar cada ejecución en `job_runs`.

La solución debe ejecutarse fuera del proceso/hilo principal de FastAPI, impedir ejecuciones paralelas mediante el estado `processing`, ser idempotente por fecha objetivo y dejar constancia de fallos sin filas zombi.

## Contexto observado en este monorepo

- Existe la tabla `telemetry_events`, con migración en `services/api/migrations/001_telemetry_events.sql`; revisa también `services/api/telemetry_storage.py` y `services/api/README.md` para respetar el esquema y la conexión existentes.
- Ya existe un pipeline de telemetría en `data/pipelines/`. Antes de integrarlo, lee `data/pipelines/README.md`, `data/pipelines/README.es.md` y `data/pipelines/PIPELINE_DESIGN.md` para identificar su entry point CLI real y el registro `pipeline_runs`.
- El README oficial da como comando de referencia `python -m data.pipelines.telemetry_kpi_daily.run --no-prefect`, pero este árbol no muestra esa ruta de módulo. No inventes ni copies ese comando a ciegas: determina el entry point disponible, ajústalo de forma explícita y verifica que el subprocess funciona.
- `scripts/` y `services/` ya tienen sus propias convenciones; lee sus README antes de implementar. Mantén el script y el control de estado en sus capas indicadas, sin añadir el scheduler a FastAPI.
- Añade la migración de `job_runs` sin alterar la responsabilidad ni el esquema de `pipeline_runs`.

## Modelo de ejecución y estados

La máquina de estados requerida es:

```text
pending → processing → completed
                    ↘ failed
```

- `pending`: registro creado antes de que comience el trabajo.
- `processing`: se marca al inicio del trabajo y funciona como el lock distribuido.
- `completed`: solo cuando exportación y subprocess concluyen correctamente.
- `failed`: cuando ocurre una excepción; debe guardar el mensaje de error.

El estado `processing` de `job_runs` es el único mecanismo de lock requerido. No agregues una tabla, columna o lock alternativo. La fila debe terminar en `completed` o `failed`; nunca quedar en `processing` después de una ejecución fallida.

`job_runs` y `pipeline_runs` representan capas diferentes: `job_runs` registra la orquestación nocturna (export, disparo, lock e idempotencia); `pipeline_runs` registra las fases internas del ETL. Ambas tablas deben coexistir sin duplicar responsabilidades.

## Qué debes hacer

### 1. Tabla y migración

- [ ] Crear `job_runs` con, al menos, `id`, `job_name`, `target_date` (tipo fecha y obligatorio), `status`, `started_at`, `finished_at`, `error_message` y `created_at`.
- [ ] Restringir/documentar los estados válidos: `pending`, `processing`, `completed`, `failed`.
- [ ] Crear un índice sobre `(job_name, target_date)` para las comprobaciones de idempotencia.
- [ ] Añadir la migración/SQL siguiendo las convenciones del repo.
- [ ] Mantener `job_runs` separado de `pipeline_runs`.

### 2. Script independiente

- [ ] Implementar `scripts/nightly_export.py`, ejecutable directamente con `python scripts/nightly_export.py`.
- [ ] Resolver `target_date` desde `TARGET_DATE=YYYY-MM-DD`; si no está definida, usar el día calendario anterior en UTC (`datetime.now(timezone.utc).date() - timedelta(days=1)`). Validar el formato y fallar de forma clara si no es válido.
- [ ] Consultar en `telemetry_events` las filas correspondientes a `target_date`, usando límites temporales correctos en UTC y respetando la columna `timestamp` del esquema existente.
- [ ] Escribir el snapshot en `data/raw/telemetry_<YYYY-MM-DD>.csv` solo si el archivo aún no existe. El CSV es respaldo/auditoría, no la fuente del pipeline.
- [ ] Después de completar la exportación, lanzar el pipeline real del repo como subprocess independiente. No cambiar el pipeline para que consuma el CSV: su fuente sigue siendo `telemetry_events` en la base de datos.
- [ ] Guardar en `job_runs` el estado final, la fecha objetivo, los timestamps y el error si aplica.
- [ ] Asegurar que la ejecución no importe ni arranque FastAPI y que no bloquee ningún endpoint.

### 3. Idempotencia y exclusión mutua

- [ ] Antes de empezar, comprobar si ya hay un registro `processing` de `nightly_export`. Si existe, abortar silenciosamente sin iniciar otro trabajo y registrar/loguear la omisión según las instrucciones oficiales.
- [ ] Comprobar si ya hay un registro `completed` para `(job_name='nightly_export', target_date=<fecha>)`. Si existe, no volver a exportar ni lanzar el pipeline; dejar un log de duplicado omitido.
- [ ] No comprobar solo `job_name`: la idempotencia es por la combinación de job y fecha objetivo.
- [ ] Implementar las transiciones y consultas de forma segura ante concurrencia; demostrar el comportamiento lanzando dos instancias simultáneas.

### 4. Servicio de control

- [ ] Implementar un módulo `job_runner` dentro de `services/` con funciones claras para crear, actualizar y consultar ejecuciones, incluidas `has_processing_lock` y `has_completed_for_date` (los nombres pueden ajustarse a convenciones locales si la equivalencia queda clara).
- [ ] El registro debe pasar a `processing` antes de hacer el trabajo real.
- [ ] Capturar excepciones, actualizar la fila a `failed` con `error_message` y `finished_at`, y propagar/reportar el error en el log.
- [ ] Garantizar que ninguna ruta de error deja la fila en `processing`.

### 5. Scheduler

- [ ] Configurar el disparo con crontab del sistema o un contenedor scheduler dedicado. No incrustar el cronjob en FastAPI.
- [ ] No usar `APScheduler`, `@repeat_every` ni hooks de lifespan en el servidor API para ejecutar el script.
- [ ] Documentar en el PR la expresión cron y por qué se eligió ese mecanismo. La planificación debe corresponder a la zona UTC usada para calcular “ayer”.
- [ ] Mantener `TARGET_DATE` como override opcional para pruebas, sin cambios de código.

### 6. Logs y observabilidad

- [ ] Registrar eventos normales (inicio, fin y omisión por duplicado/bloqueo) en nivel `INFO`.
- [ ] Registrar excepciones en nivel `ERROR`, incluyendo un mensaje útil.
- [ ] Cada línea relevante debe incluir timestamp, nombre del job y estado resultante.

## Qué vamos a evaluar

- [ ] El script es un proceso independiente y no ejecuta código FastAPI en su hilo principal.
- [ ] La máquina `pending → processing → completed | failed` queda reflejada correctamente en `job_runs`, incluyendo `target_date` y timestamps.
- [ ] `processing` funciona como distributed lock sin otro mecanismo de lock; esto se demuestra con dos instancias simultáneas y no hay ejecuciones paralelas.
- [ ] La idempotencia es por `target_date`: repetir una ejecución completada para la misma fecha no duplica CSV ni ejecuciones del pipeline.
- [ ] Un fallo deja el registro en `failed`, con mensaje y hora de finalización; no quedan filas zombi en `processing`.
- [ ] El CSV aparece en `data/raw/` con el nombre esperado y contiene eventos de `telemetry_events` de la fecha objetivo.
- [ ] El CSV se trata solo como respaldo; el pipeline sigue leyendo desde la base de datos.
- [ ] `job_runs` y `pipeline_runs` tienen responsabilidades separadas y coexistentes.
- [ ] Los logs incluyen timestamp, nombre del job y estado en todos los eventos relevantes.
- [ ] Hay un disparador externo al proceso FastAPI y la expresión cron está documentada en el PR.
- [ ] `TARGET_DATE` permite probar fechas arbitrarias sin editar el código.

## Pruebas mínimas recomendadas

- [ ] Fecha por defecto: corresponde al día anterior en UTC; `TARGET_DATE` válido prevalece y uno inválido se rechaza claramente.
- [ ] Exportación: solo incluye filas del intervalo UTC de la fecha y genera cabecera/columnas adecuadas; si el CSV existe, no lo sobrescribe.
- [ ] Idempotencia: una segunda ejecución completada para la misma fecha no invoca ni exportación ni pipeline otra vez.
- [ ] Lock: una instancia adicional ante un registro `processing` sale sin ejecutar trabajo.
- [ ] Éxito: las transiciones y timestamps terminan en `completed`.
- [ ] Fallo de exportación y fallo del subprocess: ambos dejan el registro en `failed`, con mensaje de error y sin estado zombi.
- [ ] Concurrencia: dos procesos lanzados a la vez no procesan el mismo job simultáneamente.
- [ ] Subprocess: se invoca el entry point real documentado del pipeline y un código de salida distinto de cero se trata como fallo.

## Entrega

1. Completar y verificar los criterios anteriores en una rama del repo.
2. Hacer push de la rama y abrir un Pull Request hacia `main`.
3. Incluir en el PR:
   - Expresión cron, método elegido (crontab o scheduler dedicado) y justificación breve.
   - Ejemplo de log de una ejecución exitosa y otro de una ejecución fallida o bloqueada.
   - Captura o fragmento de las primeras filas del CSV generado.
4. Añadir la etiqueta `cronjob` al PR.
5. Tras aprobación, hacer merge a `main` para que la funcionalidad quede integrada.

## Nota de auditoría

El README oficial fue consultado el 2 de diciembre de 2026. El inventario local confirma la tabla `telemetry_events` y un pipeline existente, pero el comando de pipeline ejemplificado por 4Geeks no coincide a primera vista con la estructura presente. La persona que implemente debe resolver y probar el entry point correcto antes de activar el scheduler. No se han creado aquí cronjobs, migraciones ni cambios de código: este archivo es el briefing del proyecto.
