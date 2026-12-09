# Carpeta `scripts`

Esta carpeta contiene **scripts auxiliares** del monorepo: automatizaciones de desarrollo, utilidades de mantenimiento, tareas repetitivas (setup, lint, migraciones, generación de datos, etc.) y tooling interno.

- **Propósito principal**: agrupar herramientas de soporte que no pertenecen a una app/agente/pipeline específico, pero facilitan el trabajo del equipo.
- **Recomendación**: documenta cada script (qué hace, parámetros, requisitos, ejemplos de uso) y procura que sean reproducibles (y seguros) en distintos entornos.

## `analyze.py` — Analizador de Incidencias

Herramienta de consola para analizar exportaciones CSV del servicio de helpdesk de Nexova. Calcula métricas de volumen, registros válidos/inválidos, distribución por categoría y puntuaciones de satisfacción sin exponer datos personales (PII).

### Uso

```bash
# Ejecutar análisis con el fixture oficial
python scripts/analyze.py data/raw/incidents-nexova.csv

# O desde dentro del directorio scripts/
cd scripts
python analyze.py incidents-nexova.csv
```

### Opciones
- `--export`: Exporta automáticamente el resumen a `results.csv` sin preguntar de forma interactiva.
- `--no-export`: Omite la exportación sin preguntar.
- `-o <ruta>`, `--output <ruta>`: Especifica la ruta destino para el archivo CSV de exportación.

### Pruebas

```bash
python -m unittest discover -s packages/incident_analyzer/tests -v
```

## `nightly_export.py` — Trabajo nocturno de telemetría

Ejecuta `python scripts/nightly_export.py` desde la raíz del repo con
`SUPABASE_DB_URL` o `DATABASE_URL` de PostgreSQL configurada y las dependencias
Python de la API instaladas. `TARGET_DATE=YYYY-MM-DD` selecciona una fecha UTC;
si no se define, se usa el día anterior en UTC. Se exportan todas las columnas a
`data/raw/telemetry_YYYY-MM-DD.csv`, con `tags` en formato JSON, sin reemplazar
un snapshot existente. El directorio de salida debe admitir enlaces duros.

Aplica `services/api/migrations/003_job_runs.sql` antes de ejecutar con un rol
backend autorizado. El job reclama `job_runs`, exporta el snapshot y lanza el
pipeline semanal existente con `--mode scheduled`. El pipeline procesa la semana
ISO completa anterior, independientemente de `TARGET_DATE`; el CSV es solo un
respaldo. Se omiten fechas ya completadas y ejecuciones concurrentes. Si falla el
subprocess, el job se marca como fallido.

Git ignora los snapshots, que pueden contener datos operativos sensibles: protege
su almacenamiento y acceso. Todavía no hay scheduler configurado. Una terminación
abrupta puede requerir recuperación manual, como se describe en `services/README.es.md`.

Las pruebas enfocadas se ejecutan con
`uv run --locked --project services/api python -m pytest services/api/tests/test_nightly_export.py services/api/tests/test_job_runner.py -q`.
Para probar la concurrencia y el pipeline real en PostgreSQL, configura `NIGHTLY_TEST_DATABASE_URL`
con una base PostgreSQL **descartable y vacía** llamada `nightly_stage4_test`, y ejecuta
`uv run --locked --project services/api python -m pytest services/api/tests/test_nightly_postgres.py -q`.
La prueba aplica migraciones y escribe filas sintéticas; no limpia la base de datos.
Sin esa variable, la prueba PostgreSQL se omite.
