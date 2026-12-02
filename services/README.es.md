# Carpeta `services`

Esta carpeta contiene **todos los servicios backend** (APIs y workers en segundo plano) relacionados con la compañía para el proyecto transversal de AI Engineering.

Cada subcarpeta dentro de `services/` debe corresponder a **un servicio concreto** (por ejemplo `admin-api`, `data-processor-worker`) e incluir su propia documentación técnica y funcional.

- **Propósito principal**: centralizar toda la lógica backend, APIs y consumidores de colas que dan soporte a los casos de uso de la compañía.
- **Recomendación**: documenta en este archivo (o en sub-READMEs) los servicios que vayas añadiendo, su objetivo, tecnología usada y cómo ejecutarlos.

## Ejecuciones de trabajos en segundo plano

`job_runner.py` gestiona el estado de `public.job_runs` y la adquisición atómica del lock `processing`. Su migración habilita la seguridad a nivel de fila, por lo que el scheduler debe conectarse con un rol backend autorizado. En la siguiente adquisición, los registros `processing` con más de 30 minutos se marcan como fallidos, en línea con el timeout del lock existente en el pipeline.
