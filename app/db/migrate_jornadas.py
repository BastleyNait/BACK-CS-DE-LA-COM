"""Incremento 41: horas con minutos, ubicación del centro y jornadas GPS.

Idempotente y aditiva en el esquema configurado (DATABASE_SCHEMA): cambia registro_horas.horas y
practicas.horas_acumuladas a double precision (los enteros se conservan), agrega latitud/longitud/radio
a empresas y crea la tabla jornadas con RLS activo y sin acceso para anon/authenticated.
"""
import json
from sqlalchemy import inspect, text
from app.core.config import settings
from app.db.session import engine
from app.models.models import Jornada


def main():
    schema = settings.DATABASE_SCHEMA
    with engine.begin() as conn:
        if conn.execute(text("select current_schema()")).scalar_one() != schema:
            raise SystemExit("El esquema activo no coincide con DATABASE_SCHEMA.")
        pg = conn.dialect.name == "postgresql"
        if pg:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            conn.execute(text(f'ALTER TABLE "{schema}".registro_horas ALTER COLUMN horas TYPE double precision'))
            conn.execute(text(f'ALTER TABLE "{schema}".practicas ALTER COLUMN horas_acumuladas TYPE double precision'))
            for column, kind in (("latitud", "double precision"), ("longitud", "double precision"),
                                 ("radio_m", "integer NOT NULL DEFAULT 150"), ("ubicacion_fecha", "timestamptz"),
                                 ("ubicacion_por", "varchar(200)"), ("ubicacion_origen", "varchar(8)"),
                                 ("ubicacion_validada", "integer NOT NULL DEFAULT 0")):
                conn.execute(text(f'ALTER TABLE "{schema}".empresas ADD COLUMN IF NOT EXISTS {column} {kind}'))
        if pg:
            # Las ubicaciones anteriores al incremento 42 se tomaron con GPS en el centro: quedan validadas.
            conn.execute(text(f"""UPDATE "{schema}".empresas SET ubicacion_origen = 'GPS', ubicacion_validada = 1
                                  WHERE latitud IS NOT NULL AND ubicacion_origen IS NULL"""))
        existed = inspect(conn).has_table(Jornada.__table__.name, schema=schema)
        Jornada.__table__.create(conn, checkfirst=True)
        if pg:
            conn.execute(text(f'ALTER TABLE "{schema}".jornadas ENABLE ROW LEVEL SECURITY'))
            conn.execute(text(f'REVOKE ALL ON "{schema}".jornadas FROM PUBLIC, anon, authenticated'))
            conn.execute(text(f'CREATE UNIQUE INDEX IF NOT EXISTS uq_jornada_abierta ON "{schema}".jornadas (practica_id) WHERE estado = \'ABIERTA\''))
    print(json.dumps({"schema": schema, "jornadasCreada": not existed}))


if __name__ == "__main__":
    main()
