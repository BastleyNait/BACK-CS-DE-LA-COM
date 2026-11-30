"""Asistencia por GPS y horas con minutos (incremento 41); SQLite aislado."""
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from app.db.session import Base
from app.models.models import Aula, Empresa, Jornada, Practica, RegistroHoras, RoleEnum, Supervisor, User
from app.routers import jornadas
from app.routers.empresa import revisar_horas
from app.routers.practicas import registrar_horas
from app.schemas.schemas import MarcarJornadaRequest, RegistrarHorasRequest, RevisarHorasRequest, UbicacionAdminRequest, UbicacionCentroRequest as UbicacionRequest, ResolverMapaRequest

CENTRO = (-16.398866, -71.536961)  # Arequipa, punto ficticio


class JornadaTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine, autoflush=False)()
        self.users = {}
        for name, role in [("student", "ALUMNO"), ("supervisor", "SUPERVISOR"), ("admin", "ADMIN"), ("other", "ALUMNO")]:
            self.users[name] = User(id=name, nombres=name, apellidos="Test", email=f"{name}@example.org", hashed_password="x", role=RoleEnum(role))
            self.db.add(self.users[name])
        self.db.add(Aula(id="a1", nombre="Aula", codigo="1", periodo="TEST", profesor_id="admin"))
        self.db.add(Empresa(id="e1", practicante_id="student", razon_social="Radio Test", ruc="00000000001", direccion="Calle"))
        self.db.add(Practica(id="p1", practicante_id="student", aula_id="a1", empresa_id="e1", periodo="TEST", horas_minimas=1))
        self.db.add(Supervisor(id="s1", empresa_id="e1", user_id="supervisor", nombres="S", apellidos="T"))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def status(self, code, fn, *args):
        with self.assertRaises(HTTPException) as raised:
            fn(*args)
        self.assertEqual(raised.exception.status_code, code, raised.exception.detail)
        self.db.rollback()
        return raised.exception.detail

    def mark(self, key, lat, lng, precision=20, descripcion=None):
        return MarcarJornadaRequest(latitud=lat, longitud=lng, precision=precision, solicitudId=key, descripcion=descripcion)

    def fix_location(self):
        return jornadas.fijar_ubicacion(UbicacionRequest(latitud=CENTRO[0], longitud=CENTRO[1], precision=15), self.db, self.users["student"])

    def test_distance_is_reasonable(self):
        # 0.001° de latitud ≈ 111 m
        self.assertAlmostEqual(jornadas.distancia_m(0, 0, 0.001, 0), 111.2, delta=0.5)

    def test_location_is_fixed_once_and_admin_corrects_it(self):
        self.status(422, jornadas.fijar_ubicacion, UbicacionRequest(latitud=CENTRO[0], longitud=CENTRO[1], precision=500), self.db, self.users["student"])
        out = self.fix_location()
        self.assertEqual((out.latitud, out.radio), (CENTRO[0], 150))
        self.assertEqual(self.fix_location().latitud, CENTRO[0])  # repetición idéntica
        self.status(409, jornadas.fijar_ubicacion, UbicacionRequest(latitud=CENTRO[0] + 0.01, longitud=CENTRO[1], precision=10), self.db, self.users["student"])
        self.status(403, jornadas.corregir_ubicacion, "e1", UbicacionAdminRequest(radio=300), self.db, self.users["student"])
        out = jornadas.corregir_ubicacion("e1", UbicacionAdminRequest(radio=300), self.db, self.users["admin"])
        self.assertIsNone(out.latitud)
        self.assertEqual(out.radio, 300)

    def test_entry_blocked_without_location_or_outside_radius(self):
        self.status(409, jornadas.marcar_entrada, "p1", self.mark("jor-000000000001", *CENTRO), self.db, self.users["student"])
        self.fix_location()
        detail = self.status(422, jornadas.marcar_entrada, "p1", self.mark("jor-000000000001", CENTRO[0] + 0.003, CENTRO[1]), self.db, self.users["student"])
        self.assertIn("150 m", detail)
        self.status(422, jornadas.marcar_entrada, "p1", self.mark("jor-000000000001", *CENTRO, precision=300), self.db, self.users["student"])
        self.status(403, jornadas.marcar_entrada, "p1", self.mark("jor-000000000001", *CENTRO), self.db, self.users["supervisor"])
        self.status(404, jornadas.marcar_entrada, "p1", self.mark("jor-000000000001", *CENTRO), self.db, self.users["other"])
        self.assertEqual(self.db.query(Jornada).count(), 0)

    def test_full_day_creates_pending_activity_with_exact_minutes(self):
        self.fix_location()
        near = (CENTRO[0] + 0.0005, CENTRO[1])  # ≈ 56 m
        state = jornadas.marcar_entrada("p1", self.mark("jor-000000000001", *near), self.db, self.users["student"])
        self.assertEqual(state.abierta.distanciaEntrada, 56)
        self.assertEqual(jornadas.marcar_entrada("p1", self.mark("jor-000000000001", *near), self.db, self.users["student"]).abierta.id, state.abierta.id)
        self.status(409, jornadas.marcar_entrada, "p1", self.mark("jor-000000000002", *near), self.db, self.users["student"])
        jid = state.abierta.id
        self.status(422, jornadas.marcar_salida, "p1", jid, self.mark("sal-000000000001", *CENTRO), self.db, self.users["student"])
        later = datetime.now(timezone.utc) + timedelta(minutes=59, seconds=30)
        with patch.object(jornadas, "_now", return_value=later):
            self.status(422, jornadas.marcar_salida, "p1", jid, self.mark("sal-000000000001", CENTRO[0] + 0.01, CENTRO[1], descripcion="Edición"), self.db, self.users["student"])
            done = jornadas.marcar_salida("p1", jid, self.mark("sal-000000000001", *CENTRO, descripcion="Edición de nota"), self.db, self.users["student"])
        self.assertIsNone(done.abierta)
        self.assertEqual(done.recientes[0].minutos, 59)
        registro = self.db.get(RegistroHoras, done.recientes[0].registroId)
        self.assertAlmostEqual(registro.horas, 59 / 60)
        out = revisar_horas(registro.id, RevisarHorasRequest(estadoValidacion="VALIDADO", revision=0), self.db, self.users["supervisor"])
        self.assertEqual(out.minutos, 59)
        self.assertEqual(out.jornada.distanciaEntrada, 56)
        self.assertAlmostEqual(self.db.get(Practica, "p1").horas_acumuladas, 59 / 60)
        # La salida repetida no duplica la actividad
        jornadas.marcar_salida("p1", jid, self.mark("sal-000000000001", *CENTRO, descripcion="Edición de nota"), self.db, self.users["student"])
        self.assertEqual(self.db.query(RegistroHoras).count(), 1)

    def test_cancel_open_day(self):
        self.fix_location()
        state = jornadas.marcar_entrada("p1", self.mark("jor-000000000003", *CENTRO), self.db, self.users["student"])
        state = jornadas.anular_jornada("p1", state.abierta.id, self.db, self.users["student"])
        self.assertIsNone(state.abierta)
        self.assertEqual(state.recientes[0].estado, "ANULADA")
        self.assertEqual(jornadas.estado_jornada("p1", self.db, self.users["supervisor"]).recientes[0].estado, "ANULADA")

    def test_map_location_waits_for_admin_validation(self):
        pick = lambda lat: UbicacionRequest(latitud=lat, longitud=CENTRO[1], origen="MAPA")
        out = jornadas.fijar_ubicacion(pick(CENTRO[0] + 0.01), self.db, self.users["student"])
        self.assertEqual((out.ubicacionOrigen, out.ubicacionValidada), ("MAPA", False))
        out = jornadas.fijar_ubicacion(pick(CENTRO[0]), self.db, self.users["student"])  # puede cambiarla mientras está pendiente
        self.assertEqual(out.latitud, CENTRO[0])
        detail = self.status(409, jornadas.marcar_entrada, "p1", self.mark("jor-000000000009", *CENTRO), self.db, self.users["student"])
        self.assertIn("pendiente de validación", detail)
        self.assertFalse(jornadas.estado_jornada("p1", self.db, self.users["student"]).centro.validada)
        out = jornadas.corregir_ubicacion("e1", UbicacionAdminRequest(latitud=CENTRO[0], longitud=CENTRO[1], radio=150), self.db, self.users["admin"])
        self.assertEqual((out.ubicacionOrigen, out.ubicacionValidada), ("MAPA", True))
        self.status(409, jornadas.fijar_ubicacion, pick(CENTRO[0] + 0.02), self.db, self.users["student"])
        self.assertIsNotNone(jornadas.marcar_entrada("p1", self.mark("jor-000000000009", *CENTRO), self.db, self.users["student"]).abierta)
        moved = jornadas.corregir_ubicacion("e1", UbicacionAdminRequest(latitud=CENTRO[0] + 0.001, longitud=CENTRO[1], radio=200), self.db, self.users["admin"])
        self.assertEqual((moved.ubicacionOrigen, moved.ubicacionValidada, moved.radio), ("ADMIN", True, 200))

    def test_google_maps_links_and_coordinates(self):
        cases = {
            "-16.3988, -71.5369": (-16.3988, -71.5369),
            "https://www.google.com/maps/place/Radio/@-16.3988661,-71.5369611,17z/data=!3m1!4b1!4m6!3m5!1s0x0:0x0!8m2!3d-16.39887!4d-71.53696": (-16.39887, -71.53696),
            "https://www.google.com/maps?q=-16.40,-71.53": (-16.40, -71.53),
            "https://maps.google.com/?ll=-16.41,-71.52&z=16": (-16.41, -71.52),
            "https://www.google.com/maps/search/?api=1&query=-16.39%2C-71.53": (-16.39, -71.53),
        }
        for text, expected in cases.items():
            self.assertEqual(jornadas.coordenadas(text), expected, text)
        self.assertIsNone(jornadas.coordenadas("Calle Mercaderes 100, Arequipa"))
        self.assertEqual(jornadas.resolver_mapa(ResolverMapaRequest(texto=" -16.3988 , -71.5369 "), self.users["student"]), {"latitud": -16.3988, "longitud": -71.5369})
        self.status(422, jornadas.resolver_mapa, ResolverMapaRequest(texto="https://example.org/@x"), self.users["student"])
        self.status(403, jornadas.resolver_mapa, ResolverMapaRequest(texto="-16.39,-71.53"), self.users["supervisor"])
        with patch.object(jornadas.requests, "get") as get:
            get.return_value.headers = {"Location": "https://www.google.com/maps/place/X/@-16.5,-71.6,17z"}
            out = jornadas.resolver_mapa(ResolverMapaRequest(texto="Mira https://maps.app.goo.gl/AbC123"), self.users["student"])
        self.assertEqual(out, {"latitud": -16.5, "longitud": -71.6})
        with patch.object(jornadas.requests, "get") as get:
            get.return_value.headers = {"Location": "https://evil.example/@-16.5,-71.6"}
            self.status(422, jornadas.resolver_mapa, ResolverMapaRequest(texto="https://maps.app.goo.gl/AbC123"), self.users["student"])

    def test_manual_activity_accepts_minutes_and_legacy_hours(self):
        today = datetime.now(timezone(timedelta(hours=-5))).date().isoformat()
        a = registrar_horas("p1", RegistrarHorasRequest(minutos=90, descripcion="Cobertura", fecha=today, solicitudId="man-000000000001"), self.db, self.users["student"])
        self.assertEqual((a.registro.minutos, a.registro.horas), (90, 1.5))
        b = registrar_horas("p1", RegistrarHorasRequest(horas=2, descripcion="Cobertura", fecha=today, solicitudId="man-000000000002"), self.db, self.users["student"])
        self.assertEqual(b.registro.minutos, 120)
        with self.assertRaises(ValueError):
            RegistrarHorasRequest(horas=0, descripcion="x")


if __name__ == "__main__":
    unittest.main()
