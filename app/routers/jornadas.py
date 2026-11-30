"""Asistencia presencial por GPS (incremento 41).

- El alumno fija una sola vez la ubicación de su centro estando allí; después solo la coordinación la corrige.
- Entrada y salida se aceptan solo dentro del radio del centro. La hora la pone el servidor.
- Al marcar la salida se crea una actividad en la bitácora con los minutos exactos, pendiente de validación.
Rutas: /api/v1/empresa/mine/ubicacion, /api/v1/practicas/{id}/jornadas/*, /api/v1/admin/centros/{id}/ubicacion
"""
from datetime import datetime, timezone
from math import asin, cos, radians, sin, sqrt

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.hours import activity_date, fmt_horas, track_change
from app.core.practice_access import require_practice, sync_hours
from app.db.session import get_db
from app.models.models import (
    Auditoria, Empresa, Jornada, PracticaEstadoEnum, RegistroHoras, RegistroHorasEstadoEnum, User,
)
from app.schemas.schemas import (
    CentroJornadaOut, EmpresaOut, EstadoJornadaOut, JornadaOut, MarcarJornadaRequest,
    UbicacionAdminRequest, UbicacionRequest,
)

router = APIRouter(tags=["jornadas"])

PRECISION_MAXIMA = 100  # metros; una lectura menos precisa no prueba la presencia
MAX_MINUTOS = 24 * 60


def distancia_m(lat1, lng1, lat2, lng2) -> float:
    """Haversine en metros."""
    p1, p2 = radians(lat1), radians(lat2)
    dlat, dlng = p2 - p1, radians(lng2 - lng1)
    h = sin(dlat / 2) ** 2 + cos(p1) * cos(p2) * sin(dlng / 2) ** 2
    return 2 * 6371000 * asin(sqrt(h))


def _now():
    return datetime.now(timezone.utc)


def _aware(value):
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value


def _iso(value):
    return _aware(value).isoformat() if value else None


def _precision(body: UbicacionRequest):
    if body.precision > PRECISION_MAXIMA:
        raise HTTPException(422, f"La señal de ubicación es imprecisa (±{round(body.precision)} m). "
                                 "Activa la ubicación precisa del celular o acércate a una ventana e inténtalo de nuevo.")


def _empresa_out(e: Empresa) -> EmpresaOut:
    return EmpresaOut(id=e.id, practicanteId=e.practicante_id, razonSocial=e.razon_social, ruc=e.ruc,
        direccion=e.direccion, sector=e.sector, telefono=e.telefono, email=e.email,
        fechaRegistro=e.created_at.isoformat() if e.created_at else "", latitud=e.latitud, longitud=e.longitud,
        radio=e.radio_m or 150, ubicacionFecha=_iso(e.ubicacion_fecha))


def _jornada_out(j: Jornada) -> JornadaOut:
    return JornadaOut(id=j.id, practicaId=j.practica_id, estado=j.estado, entrada=_iso(j.entrada),
        distanciaEntrada=round(j.entrada_distancia), salida=_iso(j.salida),
        distanciaSalida=round(j.salida_distancia) if j.salida_distancia is not None else None,
        minutos=j.minutos, registroId=j.registro_id)


def _estado(db, practica) -> EstadoJornadaOut:
    centro = db.get(Empresa, practica.empresa_id) if practica.empresa_id else None
    rows = db.query(Jornada).filter(Jornada.practica_id == practica.id).order_by(Jornada.entrada.desc()).limit(10).all()
    abierta = next((j for j in rows if j.estado == "ABIERTA"), None)
    return EstadoJornadaOut(
        practicaId=practica.id, practicaEstado=practica.estado.value,
        centro=CentroJornadaOut(id=centro.id, nombre=centro.razon_social, direccion=centro.direccion,
            latitud=centro.latitud, longitud=centro.longitud, radio=centro.radio_m or 150) if centro else None,
        abierta=_jornada_out(abierta) if abierta else None,
        recientes=[_jornada_out(j) for j in rows if j.estado != "ABIERTA"], ahora=_now().isoformat())


def _student_practice(db, user, practica_id):
    if user.role.value != "ALUMNO":
        raise HTTPException(403, "Solo el practicante marca su asistencia.")
    practica = require_practice(db, user, practica_id, lock=True)
    if practica.estado == PracticaEstadoEnum.CERRADA:
        raise HTTPException(409, "La práctica está cerrada.")
    return practica


def _check_place(db, practica, body: UbicacionRequest):
    centro = db.get(Empresa, practica.empresa_id) if practica.empresa_id else None
    if centro is None:
        raise HTTPException(409, "Tu práctica todavía no tiene un centro asociado. Consulta con la coordinación.")
    if centro.latitud is None or centro.longitud is None:
        raise HTTPException(409, "Primero registra la ubicación de tu centro en Más → Centro y supervisor.")
    _precision(body)
    distancia = distancia_m(centro.latitud, centro.longitud, body.latitud, body.longitud)
    radio = centro.radio_m or 150
    if distancia > radio:
        lejos = f"{distancia / 1000:.1f} km" if distancia >= 1000 else f"{round(distancia)} m"
        raise HTTPException(422, f"Estás a {lejos} de {centro.razon_social}. "
                                 f"Debes estar a menos de {radio} m del centro para marcar.")
    return distancia


# ── Ubicación del centro ──────────────────────────────────────────────────────


@router.put("/empresa/mine/ubicacion", response_model=EmpresaOut)
def fijar_ubicacion(body: UbicacionRequest, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    if current_user.role.value != "ALUMNO":
        raise HTTPException(403, "Solo el practicante registra la ubicación de su centro.")
    centro = db.query(Empresa).filter(Empresa.practicante_id == current_user.id).with_for_update().first()
    if centro is None:
        raise HTTPException(404, "Primero registra los datos de tu centro.")
    if centro.latitud is not None:
        if distancia_m(centro.latitud, centro.longitud, body.latitud, body.longitud) < 1:
            return _empresa_out(centro)
        raise HTTPException(409, "La ubicación del centro ya está registrada. Si cambió, pide a la coordinación que la corrija.")
    _precision(body)
    nombre = f"{current_user.nombres} {current_user.apellidos}"
    centro.latitud, centro.longitud = body.latitud, body.longitud
    centro.ubicacion_fecha, centro.ubicacion_por = _now(), nombre
    db.add(Auditoria(user_id=current_user.id, user_nombre=nombre, accion="CENTRO_UBICACION",
        detalle=f"Ubicación del centro {centro.id} registrada por el practicante (±{round(body.precision)} m)."))
    db.commit()
    return _empresa_out(centro)


@router.put("/admin/centros/{empresa_id}/ubicacion", response_model=EmpresaOut)
def corregir_ubicacion(empresa_id: str, body: UbicacionAdminRequest, db: Session = Depends(get_db),
                       current_user: User = Depends(get_current_user)):
    if current_user.role.value != "ADMIN":
        raise HTTPException(403, "Solo la coordinación corrige la ubicación del centro.")
    centro = db.query(Empresa).filter(Empresa.id == empresa_id).with_for_update().first()
    if centro is None:
        raise HTTPException(404, "Centro no disponible.")
    nombre = f"{current_user.nombres} {current_user.apellidos}"
    centro.latitud, centro.longitud, centro.radio_m = body.latitud, body.longitud, body.radio
    centro.ubicacion_fecha = _now() if body.latitud is not None else None
    centro.ubicacion_por = nombre if body.latitud is not None else None
    db.add(Auditoria(user_id=current_user.id, user_nombre=nombre, accion="CENTRO_UBICACION",
        detalle=f"Centro {centro.id}: " + (f"ubicación corregida, radio {body.radio} m." if body.latitud is not None
                                           else f"ubicación borrada; el practicante debe registrarla de nuevo. Radio {body.radio} m.")))
    db.commit()
    return _empresa_out(centro)


# ── Jornadas ──────────────────────────────────────────────────────────────────


@router.get("/practicas/{practica_id}/jornadas/estado", response_model=EstadoJornadaOut)
def estado_jornada(practica_id: str, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return _estado(db, require_practice(db, current_user, practica_id))


@router.post("/practicas/{practica_id}/jornadas/entrada", response_model=EstadoJornadaOut)
def marcar_entrada(practica_id: str, body: MarcarJornadaRequest, db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)):
    practica = _student_practice(db, current_user, practica_id)
    jornada_id = "j-" + body.solicitudId
    previa = db.get(Jornada, jornada_id)
    if previa is not None:
        if previa.practica_id != practica.id:
            raise HTTPException(409, "La solicitud ya se usó con otros datos.")
        return _estado(db, practica)
    if db.query(Jornada).filter(Jornada.practica_id == practica.id, Jornada.estado == "ABIERTA").first():
        raise HTTPException(409, "Ya tienes una jornada abierta. Marca la salida antes de iniciar otra.")
    distancia = _check_place(db, practica, body)
    db.add(Jornada(id=jornada_id, practica_id=practica.id, entrada=_now(), entrada_lat=body.latitud,
        entrada_lng=body.longitud, entrada_precision=body.precision, entrada_distancia=distancia, estado="ABIERTA"))
    db.commit()
    return _estado(db, practica)


def _open_jornada(db, practica, jornada_id):
    jornada = db.query(Jornada).filter(Jornada.id == jornada_id, Jornada.practica_id == practica.id).with_for_update().first()
    if jornada is None:
        raise HTTPException(404, "La jornada no está disponible.")
    return jornada


@router.post("/practicas/{practica_id}/jornadas/{jornada_id}/salida", response_model=EstadoJornadaOut)
def marcar_salida(practica_id: str, jornada_id: str, body: MarcarJornadaRequest, db: Session = Depends(get_db),
                  current_user: User = Depends(get_current_user)):
    practica = _student_practice(db, current_user, practica_id)
    jornada = _open_jornada(db, practica, jornada_id)
    if jornada.estado == "CERRADA":
        return _estado(db, practica)
    if jornada.estado != "ABIERTA":
        raise HTTPException(409, "La jornada fue anulada.")
    descripcion = (body.descripcion or "").strip()
    if not descripcion:
        raise HTTPException(422, "Describe brevemente lo que hiciste en la jornada.")
    distancia = _check_place(db, practica, body)
    salida = _now()
    minutos = int((salida - _aware(jornada.entrada)).total_seconds() // 60)
    if minutos < 1:
        raise HTTPException(422, "La jornada debe durar al menos 1 minuto para registrarse.")
    if minutos > MAX_MINUTOS:
        raise HTTPException(409, "La jornada superó las 24 horas. Anúlala y registra la actividad manualmente.")
    registro = RegistroHoras(id=f"h-{jornada.id}", practica_id=practica.id,
        fecha=activity_date(_aware(jornada.entrada).isoformat()), horas=minutos / 60, descripcion=descripcion,
        estado_validacion=RegistroHorasEstadoEnum.PENDIENTE)
    db.add(registro)
    db.flush()  # el registro debe existir antes de que la jornada lo referencie (FK en PostgreSQL)
    jornada.salida, jornada.salida_lat, jornada.salida_lng = salida, body.latitud, body.longitud
    jornada.salida_precision, jornada.salida_distancia = body.precision, distancia
    jornada.minutos, jornada.registro_id, jornada.estado = minutos, registro.id, "CERRADA"
    db.flush()
    db.refresh(registro)
    sync_hours(db, practica)
    track_change(db, current_user, registro, "REGISTRO")
    db.add(Auditoria(user_id=current_user.id, user_nombre=f"{current_user.nombres} {current_user.apellidos}",
        accion="JORNADA_GPS", detalle=f"Jornada {jornada.id}: {fmt_horas(minutos / 60)}; entrada a "
        f"{round(jornada.entrada_distancia)} m y salida a {round(distancia)} m del centro."))
    db.commit()
    return _estado(db, practica)


@router.post("/practicas/{practica_id}/jornadas/{jornada_id}/anular", response_model=EstadoJornadaOut)
def anular_jornada(practica_id: str, jornada_id: str, db: Session = Depends(get_db),
                   current_user: User = Depends(get_current_user)):
    practica = _student_practice(db, current_user, practica_id)
    jornada = _open_jornada(db, practica, jornada_id)
    if jornada.estado == "CERRADA":
        raise HTTPException(409, "La jornada ya se cerró y está en tu bitácora.")
    jornada.estado = "ANULADA"
    db.commit()
    return _estado(db, practica)
