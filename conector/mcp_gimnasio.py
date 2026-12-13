"""Conector MCP: deja que Claude lea y arme rutinas en la GymApp.

Habla con la API HTTP de la app que ya corre en esta PC (por defecto
http://localhost:8100), así pasa por las mismas validaciones que el editor del
profe. Entra con un usuario de staff (profe o admin) tomado de las variables
GIMNASIO_USUARIO y GIMNASIO_CLAVE.

Registrarlo en Claude Code (una vez):
    claude mcp add --scope user gimnasio \\
        -e GIMNASIO_USUARIO=admin -e GIMNASIO_CLAVE=... \\
        -- ~/Escritorio/gymapp/.venv/bin/python ~/Escritorio/gymapp/conector/mcp_gimnasio.py
"""
import os
from typing import Any

import httpx
import logging

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

logging.getLogger("httpx").setLevel(logging.WARNING)

API = os.environ.get("GIMNASIO_URL", "http://localhost:8100").rstrip("/") + "/api"
USUARIO = os.environ.get("GIMNASIO_USUARIO", "admin")
CLAVE = os.environ.get("GIMNASIO_CLAVE", "")

mcp = MCPServer(
    name="gimnasio",
    instructions=(
        "GymApp: app de rutinas de gimnasio. Antes de armar una rutina leé el equipo del alumno "
        "(ver_alumno → equipamiento), su rutina vigente y su historial. Los ejercicios se eligen del "
        "catálogo (buscar_ejercicios) por nombre exacto: cada uno tiene su video. Las rutinas nuevas "
        "se crean como borrador; publicar_rutina las hace visibles al alumno y archiva la anterior."
    ),
)

_token: str | None = None


def _login() -> str:
    global _token
    r = httpx.post(f"{API}/auth/login", json={"usuario": USUARIO, "password": CLAVE}, timeout=15)
    if r.status_code != 200:
        raise ToolError(f"No pude entrar a la GymApp como {USUARIO}: {_detalle(r)}")
    _token = r.json()["token"]
    return _token


def _detalle(r: httpx.Response) -> str:
    try:
        return str(r.json().get("detail", r.text))
    except ValueError:
        return r.text or f"HTTP {r.status_code}"


def _api(metodo: str, ruta: str, **kw) -> Any:
    """Llama a la API; si la sesión venció, vuelve a entrar una vez."""
    for intento in (0, 1):
        tok = _token or _login()
        try:
            r = httpx.request(metodo, API + ruta, headers={"Authorization": f"Bearer {tok}"}, timeout=30, **kw)
        except httpx.ConnectError:
            raise ToolError("La GymApp no responde: ¿está prendido el servidor? (systemctl --user start gymapp)")
        if r.status_code == 401 and intento == 0:
            _login()
            continue
        if r.status_code >= 400:
            raise ToolError(f"La GymApp respondió {r.status_code}: {_detalle(r)}")
        return r.json()


def _id_ejercicio(nombre: str, catalogo: dict[str, int]) -> int:
    if nombre in catalogo:
        return catalogo[nombre]
    parecidos = [n for n in catalogo if nombre.lower() in n.lower() or n.lower() in nombre.lower()]
    raise ToolError(f"No existe el ejercicio «{nombre}» en el catálogo."
                       + (f" Parecidos: {', '.join(parecidos[:8])}" if parecidos else " Usá buscar_ejercicios."))


def _armar_dias(dias: list[dict]) -> list[dict]:
    """Días del formato simple del conector → árbol que espera la API (con ejercicio_id)."""
    catalogo = {e["nombre"]: e["id"] for e in _api("GET", "/ejercicios")}
    salida = []
    for d in dias:
        bloques = []
        for b in d.get("bloques", []):
            items = []
            for it in b.get("ejercicios", b.get("items", [])):
                item = {k: it.get(k) for k in ("modalidad", "series", "reps", "reps_max", "segundos",
                                               "peso_kg", "comentario", "superserie")}
                item["por_lado"] = 1 if it.get("por_lado") else 0
                if it.get("ejercicio_id"):
                    item["ejercicio_id"] = it["ejercicio_id"]
                elif it.get("ejercicio"):
                    item["ejercicio_id"] = _id_ejercicio(it["ejercicio"], catalogo)
                else:
                    item["nombre_libre"] = it.get("nombre_libre")
                items.append(item)
            bloques.append({"nombre": b["nombre"], "detalle": b.get("detalle"), "items": items})
        salida.append({"nombre": d["nombre"], "bloques": bloques})
    return salida


_FORMATO_DIAS = """
`dias` es una lista de días; cada día {"nombre": "Dia 1", "bloques": [...]}; cada bloque
{"nombre": "Entrada en calor" | "Trabajo del día" | ..., "ejercicios": [...]}; cada ejercicio:
  {"ejercicio": "<nombre exacto del catálogo>",
   "modalidad": "reps" | "tiempo" | "libre",
   "series": 3, "reps": 8, "reps_max": 12   (rango opcional; reps_max > reps),
   "segundos": 30                            (solo modalidad tiempo),
   "por_lado": true|false, "peso_kg": 5, "comentario": "indicaciones para el alumno",
   "superserie": 1   (mismo número en ejercicios seguidos del bloque = superserie)}
"""


@mcp.tool()
def listar_alumnos() -> list[dict]:
    """Alumnos del gimnasio con su rutina vigente y la fecha de su último entrenamiento."""
    return _api("GET", "/alumnos")


@mcp.tool()
def ver_alumno(alumno_id: int) -> dict:
    """Datos de un alumno: notas del profe y `equipamiento` (con qué entrena, lo escribe él)."""
    return _api("GET", f"/alumnos/{alumno_id}")


@mcp.tool()
def listar_rutinas(alumno_id: int) -> list[dict]:
    """Rutinas del alumno (publicada, borradores y archivadas), la vigente primero."""
    return _api("GET", f"/alumnos/{alumno_id}/rutinas")


@mcp.tool()
def ver_rutina(rutina_id: int) -> dict:
    """Una rutina completa: notas, días, bloques y ejercicios con su prescripción."""
    return _api("GET", f"/rutinas/{rutina_id}")


@mcp.tool()
def historial(alumno_id: int, limite: int = 20) -> list[dict]:
    """Sesiones de entrenamiento registradas, la más reciente primero, con lo que hizo en cada
    ejercicio: hecho, carga (texto), peso_kg, esfuerzo (1-10) y nota."""
    return _api("GET", f"/alumnos/{alumno_id}/entrenamientos", params={"limite": limite})


@mcp.tool()
def buscar_ejercicios(texto: str = "", grupo: str = "") -> list[dict]:
    """Busca en el catálogo por parte del nombre y/o grupo muscular. Sin filtros devuelve todo.
    Devuelve id, nombre, grupo y descripción (sin el video)."""
    params = {k: v for k, v in (("q", texto), ("grupo", grupo)) if v}
    return [{k: e[k] for k in ("id", "nombre", "grupo", "descripcion")} for e in _api("GET", "/ejercicios", params=params)]


@mcp.tool()
def grupos_musculares() -> list[str]:
    """Grupos del catálogo de ejercicios (Piernas, Espalda, Lumbar…)."""
    return _api("GET", "/ejercicios/grupos")


@mcp.tool(description="Crea una rutina como BORRADOR para un alumno (el alumno todavía no la ve)." + _FORMATO_DIAS)
def crear_rutina(alumno_id: int, titulo: str, dias: list[dict], notas: str = "", fecha_inicio: str = "") -> dict:
    r = _api("POST", "/rutinas", json={"alumno_id": alumno_id, "titulo": titulo, "notas": notas or None,
                                       "fecha_inicio": fecha_inicio or None, "dias": _armar_dias(dias)})
    return {"id": r["id"], "estado": r["estado"], "titulo": r["titulo"], "dias": len(r["dias"])}


@mcp.tool(description="Reemplaza el contenido de una rutina (título, notas y todos los días)." + _FORMATO_DIAS
          + "\nOjo: reemplaza todo; para un cambio chico leé la rutina con ver_rutina y mandala completa.")
def modificar_rutina(rutina_id: int, titulo: str, dias: list[dict], notas: str = "", fecha_inicio: str = "") -> dict:
    r = _api("PUT", f"/rutinas/{rutina_id}", json={"titulo": titulo, "notas": notas or None,
                                                   "fecha_inicio": fecha_inicio or None, "dias": _armar_dias(dias)})
    return {"id": r["id"], "estado": r["estado"], "titulo": r["titulo"], "dias": len(r["dias"])}


@mcp.tool()
def publicar_rutina(rutina_id: int) -> dict:
    """Publica la rutina: el alumno la ve como su rutina vigente y la que tenía queda archivada."""
    r = _api("POST", f"/rutinas/{rutina_id}/estado", json={"estado": "publicada"})
    return {"id": r["id"], "estado": r["estado"], "titulo": r["titulo"]}


@mcp.tool()
def archivar_rutina(rutina_id: int) -> dict:
    """Archiva una rutina: deja de ser la vigente pero queda en el historial del alumno."""
    r = _api("POST", f"/rutinas/{rutina_id}/estado", json={"estado": "archivada"})
    return {"id": r["id"], "estado": r["estado"], "titulo": r["titulo"]}


if __name__ == "__main__":
    mcp.run("stdio")
