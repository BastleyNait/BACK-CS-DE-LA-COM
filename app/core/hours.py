"""Fechas y trazabilidad transaccional de la bitácora."""
from datetime import datetime, date, time, timezone, timedelta
from fastapi import HTTPException
from app.models.models import Auditoria, HistorialHoras
from app.schemas.schemas import JornadaResumenOut, RegistroHorasOut


def minutes(value) -> int:
    return int(round((value or 0) * 60))


def fmt_horas(value) -> str:
    """4.5 -> '4 h 30 min'; 0.9833 -> '59 min'; 8 -> '8 h'."""
    total = minutes(value)
    h, m = divmod(total, 60)
    if h and m:
        return f"{h} h {m} min"
    return f"{h} h" if h else f"{m} min"


def activity_date(value):
    lima = timezone(timedelta(hours=-5))
    day = datetime.now(lima).date()
    if value:
        try:
            if len(value) == 10:
                day = date.fromisoformat(value)
            else:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    raise ValueError()
                day = parsed.astimezone(lima).date()
        except ValueError:
            raise HTTPException(422, "Fecha inválida. Usa AAAA-MM-DD.")
    if day > datetime.now(lima).date():
        raise HTTPException(422, "No puedes registrar actividades futuras.")
    return datetime.combine(day, time(12), tzinfo=lima).astimezone(timezone.utc)


def to_record(r):
    j = r.jornada if r.id else None
    evidence = JornadaResumenOut(id=j.id, entrada=j.entrada.isoformat(), salida=j.salida.isoformat(),
        distanciaEntrada=round(j.entrada_distancia), distanciaSalida=round(j.salida_distancia)) if j is not None and j.salida else None
    return RegistroHorasOut(id=r.id, practicaId=r.practica_id, fecha=r.fecha.isoformat(),
        horas=r.horas, minutos=minutes(r.horas), descripcion=r.descripcion, estadoValidacion=r.estado_validacion.value,
        revision=r.revision, observacion=r.observacion, jornada=evidence)


def track_change(db, user, registro, accion, antes=None):
    """Se confirma junto con el registro; una revisión produce un solo evento."""
    nombre = f"{user.nombres} {user.apellidos}"
    despues = to_record(registro)
    db.add(HistorialHoras(registro_id=registro.id, revision=registro.revision,
        user_id=user.id, user_nombre=nombre, accion=accion,
        antes=antes.model_dump_json() if antes else None, despues=despues.model_dump_json()))
    db.add(Auditoria(user_id=user.id, user_nombre=nombre, accion=f"HORAS_{accion}",
        detalle=f"{accion.capitalize()} de actividad {registro.id}: {fmt_horas(registro.horas)}; "
                f"{registro.estado_validacion.value}. " + registro.observacion))
