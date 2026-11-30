# Asistencia por GPS y horas con minutos (incremento 41)

## Modelo

- `empresas`: `latitud`, `longitud` (nullable), `radio_m` (150 por defecto, entre 50 y 1000), `ubicacion_fecha` y `ubicacion_por`.
- `jornadas`:
  - `id` es `j-<solicitudId>`. Columnas `practica_id`, `entrada`, `entrada_lat/lng/precision/distancia`, `salida*`, `minutos`, `registro_id` (único, FK a `registro_horas`) y `estado`.
  - Estados: `ABIERTA`, `CERRADA` o `ANULADA`.
  - El índice único parcial `uq_jornada_abierta` permite una sola jornada abierta por práctica.
- `registro_horas.horas` y `practicas.horas_acumuladas` son `double precision`: horas = minutos / 60.

## Reglas

| Operación | Quién | Reglas |
| --- | --- | --- |
| `PUT /empresa/mine/ubicacion` | Alumno dueño del centro | Precisión ≤ 100 m (si no, 422). Una sola vez: un cambio devuelve 409 y repetir el mismo punto es idempotente. Se audita. |
| `PUT /admin/centros/{id}/ubicacion` | Admin | `radio` entre 50 y 1000. Latitud y longitud se envían juntas, o ambas en null para borrar la ubicación. Se audita. |
| `GET /practicas/{id}/jornadas/estado` | Roles con acceso a la práctica | Centro, jornada abierta, las últimas 10 y la hora del servidor (`ahora`). |
| `POST …/jornadas/entrada` | Alumno | La práctica no está cerrada, tiene centro y el centro tiene ubicación (409 si falta algo). Precisión ≤ 100 m y distancia ≤ radio (422 con el mensaje de distancia). Sin otra jornada abierta (409). Idempotente por `solicitudId`. |
| `POST …/{jornadaId}/salida` | Alumno | `descripcion` obligatoria y misma validación de lugar. Exige entre 1 y 1440 minutos. Crea `RegistroHoras` PENDIENTE (`h-<jornadaId>`) con `minutos/60`, `HistorialHoras` y la auditoría `JORNADA_GPS`. Repetirla no duplica nada. |
| `POST …/{jornadaId}/anular` | Alumno | Solo jornadas abiertas. No crea horas. |

- La hora de entrada y de salida la pone el servidor.
- `RegistroHorasOut` agrega `minutos` y `jornada`, la evidencia GPS: entrada, salida y distancias. La página del supervisor también los devuelve.
- `RegistrarHorasRequest` y `CorregirHorasRequest` aceptan `minutos` (1 a 1440). `horas` entero se conserva para clientes anteriores.

## Migración

`python -m app.db.migrate_jornadas` es idempotente y usa el esquema de `DATABASE_SCHEMA`. Hace ALTER de las columnas de horas, agrega las columnas de `empresas`, crea `jornadas` con RLS y revoca el acceso a `anon` y `authenticated`. Aplicada en `ssp_test` el 29 de noviembre de 2026.

## Pruebas

`python -m unittest tests.test_jornadas`, con `PYTHONPATH` apuntando a la raíz y a `tests`.
