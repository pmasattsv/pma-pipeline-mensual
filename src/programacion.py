#!/usr/bin/env python3
"""
Programacion y estado del proceso mensual PMA (solo libreria estandar).

Como MODULO lo usan orquestador.py y notificaciones.py:
  - leer_programacion()  dia de publicacion y dias de reintento (config/programacion.txt)
  - hoy_colombia()       fecha de hoy en hora de Colombia
  - cargar_estado() / guardar_estado()   state/publicados.json (historial por mes publicado)
  - evaluar()            decide si hoy toca intentar la publicacion del ciclo
  - utilidades de meses y fechas en espanol

Como SCRIPT lo ejecuta el workflow (job "programacion") todos los dias. Es un chequeo de
segundos: solo cuando toca publicar deja pasar al job pesado "produccion".
Escribe en $GITHUB_OUTPUT:  correr=true|false  (y motivo, dia, ultimo_intento).

Regla para las corridas programadas (ciclo = mes en curso; objetivo = mes siguiente):
  - el objetivo ya se publico en este ciclo            -> no corre
  - todavia no llega el dia de publicacion             -> no corre
  - ya se aviso "no disponible este mes" (ciclo cerrado) -> no corre
  - en cualquier otro caso                             -> corre
    (es el "ultimo intento" si hoy >= DIA_PUBLICACION + DIAS_REINTENTO)
Las corridas manuales (Run workflow) siempre corren.

Variables de entorno (opcionales, para pruebas):
  PMA_HOY         fecha simulada AAAA-MM-DD
  PMA_PROG_FILE   ruta alterna de config/programacion.txt
  PMA_STATE_FILE  ruta alterna de state/publicados.json
  PMA_N_MESES     cuantos meses hacia adelante se publican (default 1)
"""
import os
import sys
import json
import datetime

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(AQUI)
CONFIG = os.environ.get("PMA_PROG_FILE", "").strip() or os.path.join(RAIZ, "config", "programacion.txt")
STATE_FILE = os.environ.get("PMA_STATE_FILE", "").strip() or os.path.join(RAIZ, "state", "publicados.json")

TZ_COLOMBIA = datetime.timezone(datetime.timedelta(hours=-5))   # Colombia no tiene horario de verano

DIA_DEFECTO, REINTENTOS_DEFECTO = 13, 2
DIA_MIN, DIA_MAX = 1, 25          # hasta 25 para que dia + reintentos exista en todos los meses
REINTENTOS_MAX = 3

MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
         "agosto", "septiembre", "octubre", "noviembre", "diciembre"]


# ------------------------------------------------------------------
# Meses y fechas
# ------------------------------------------------------------------
def idx(ym):
    """'2026-12' -> numero de mes absoluto (para sumar y restar meses)."""
    y, m = map(int, ym.split("-"))
    return y * 12 + (m - 1)


def ym_de_idx(t):
    return f"{t // 12}-{t % 12 + 1:02d}"


def sumar(ym, k):
    return ym_de_idx(idx(ym) + k)


def largo(ym):
    y, m = map(int, ym.split("-"))
    return f"{MESES[m - 1]} de {y}"


def corto(ym):
    y, m = map(int, ym.split("-"))
    return f"{MESES[m - 1]} {y}"


def nombre_mes(ym):
    return MESES[int(ym.split("-")[1]) - 1]


def fecha_larga(d):
    """date -> '13 de diciembre de 2026'."""
    return f"{d.day} de {MESES[d.month - 1]} de {d.year}"


def hoy_colombia():
    forzada = os.environ.get("PMA_HOY", "").strip()
    if forzada:
        return datetime.date.fromisoformat(forzada)
    return datetime.datetime.now(TZ_COLOMBIA).date()


# ------------------------------------------------------------------
# config/programacion.txt
# ------------------------------------------------------------------
def leer_programacion(ruta=None):
    """Devuelve {'dia': int, 'reintentos': int}. Lanza ValueError si el archivo esta mal."""
    ruta = ruta or CONFIG
    nombre = os.path.relpath(ruta, RAIZ) if os.path.isabs(ruta) else ruta
    valores = {"DIA_PUBLICACION": DIA_DEFECTO, "DIAS_REINTENTO": REINTENTOS_DEFECTO}
    try:
        with open(ruta, encoding="utf-8-sig") as f:
            lineas = f.read().splitlines()
    except FileNotFoundError:
        lineas = []   # sin archivo: se usan los valores por defecto
    for n, linea in enumerate(lineas, 1):
        contenido = linea.split("#", 1)[0].strip()
        if not contenido:
            continue
        if "=" not in contenido:
            raise ValueError(f"{nombre}, linea {n}: se esperaba CLAVE=NUMERO y dice '{linea.strip()}'.")
        clave, valor = (p.strip() for p in contenido.split("=", 1))
        clave = clave.upper()
        if clave not in valores:
            raise ValueError(f"{nombre}, linea {n}: clave desconocida '{clave}'. "
                             f"Validas: {', '.join(valores)}.")
        if not valor.isdigit():
            raise ValueError(f"{nombre}, linea {n}: {clave} debe ser un numero entero y dice '{valor}'.")
        valores[clave] = int(valor)
    dia, reintentos = valores["DIA_PUBLICACION"], valores["DIAS_REINTENTO"]
    if not DIA_MIN <= dia <= DIA_MAX:
        raise ValueError(f"{nombre}: DIA_PUBLICACION debe estar entre {DIA_MIN} y {DIA_MAX} (dice {dia}).")
    if not 0 <= reintentos <= REINTENTOS_MAX:
        raise ValueError(f"{nombre}: DIAS_REINTENTO debe estar entre 0 y {REINTENTOS_MAX} (dice {reintentos}).")
    return {"dia": dia, "reintentos": reintentos}


# ------------------------------------------------------------------
# state/publicados.json
# ------------------------------------------------------------------
def estado_vacio():
    return {"version": 2, "publicaciones": {}, "avisos": {}}


def cargar_estado(ruta=None):
    """
    Formato (version 2):
      publicaciones: { "2027-01": {ciclo, publicado_utc, emision, mes_de_la_emision, tipo,
                                   archivo, url, subido_ideam_utc, bytes, sha256, run_id}, ... }
      avisos:        { "2026-12": {"error": true, "sin_pronostico": true}, ... }
    El formato anterior ({"ciclo": ..., "publicados": [...]}) se convierte al leerlo.
    """
    ruta = ruta or STATE_FILE
    try:
        with open(ruta, encoding="utf-8") as f:
            est = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return estado_vacio()
    if not isinstance(est, dict):
        return estado_vacio()
    if est.get("version") == 2:
        if not isinstance(est.get("publicaciones"), dict):
            est["publicaciones"] = {}
        if not isinstance(est.get("avisos"), dict):
            est["avisos"] = {}
        return est
    nuevo = estado_vacio()
    ciclo = est.get("ciclo")
    if ciclo:
        for tag in est.get("publicados", []):
            nuevo["publicaciones"][tag] = {"ciclo": ciclo, "migrado": True}
        avisos = {}
        if est.get("error_notificado"):
            avisos["error"] = True
        if est.get("alerta_notificada"):
            avisos["sin_pronostico"] = True
        if avisos:
            nuevo["avisos"][ciclo] = avisos
    return nuevo


def guardar_estado(est, ruta=None):
    ruta = ruta or STATE_FILE
    os.makedirs(os.path.dirname(os.path.abspath(ruta)), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(est, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")


def publicado_en_ciclo(estado, objetivo, ciclo):
    p = estado.get("publicaciones", {}).get(objetivo)
    return bool(p) and p.get("ciclo") == ciclo


# ------------------------------------------------------------------
# Decision: hoy toca?
# ------------------------------------------------------------------
def evaluar(hoy, cfg, estado, n=1):
    ciclo = f"{hoy.year}-{hoy.month:02d}"
    objetivos = [sumar(ciclo, i) for i in range(1, n + 1)]
    ultimo_dia = cfg["dia"] + cfg["reintentos"]
    if all(publicado_en_ciclo(estado, o, ciclo) for o in objetivos):
        correr, motivo = False, f"{', '.join(objetivos)} ya esta publicado en este ciclo"
    elif hoy.day < cfg["dia"]:
        correr, motivo = False, f"aun no es el dia de publicacion (dia {cfg['dia']})"
    elif estado.get("avisos", {}).get(ciclo, {}).get("sin_pronostico"):
        correr, motivo = False, "el ciclo se cerro sin publicar (ya se envio el aviso de no disponible)"
    elif hoy.day == cfg["dia"]:
        correr, motivo = True, "hoy es el dia de publicacion"
    elif hoy.day <= ultimo_dia:
        correr, motivo = True, "reintento: el dia de publicacion no se logro publicar"
    else:
        correr, motivo = True, "pendiente fuera de fecha: no hubo una corrida que cerrara el ciclo"
    return {"correr": correr, "motivo": motivo, "ciclo": ciclo, "objetivos": objetivos,
            "ultimo_intento": hoy.day >= ultimo_dia, "ultimo_dia": ultimo_dia}


def main():
    try:
        cfg = leer_programacion()
    except ValueError as e:
        print(f"::error::{e}")
        sys.exit(1)
    hoy = hoy_colombia()
    n = int(os.environ.get("PMA_N_MESES") or 1)
    ev = evaluar(hoy, cfg, cargar_estado(), n=n)
    manual = os.environ.get("GITHUB_EVENT_NAME", "") == "workflow_dispatch"
    correr = True if manual else ev["correr"]
    motivo = "corrida manual (Run workflow)" if manual else ev["motivo"]

    lineas = [
        f"Fecha (hora Colombia):  {hoy.isoformat()}",
        f"Dia de publicacion:     {cfg['dia']}  (reintentos hasta el dia {ev['ultimo_dia']})",
        f"Ciclo / mes objetivo:   {ev['ciclo']} / {', '.join(ev['objetivos'])}",
        f"Hoy se ejecuta:         {'SI' if correr else 'NO'} - {motivo}",
    ]
    print("\n".join(lineas))

    salidas = {"correr": str(correr).lower(), "motivo": motivo, "dia": str(cfg["dia"]),
               "ultimo_intento": str(ev["ultimo_intento"]).lower()}
    destino = os.environ.get("GITHUB_OUTPUT")
    if destino:
        with open(destino, "a", encoding="utf-8") as f:
            for k, v in salidas.items():
                f.write(f"{k}={v}\n")
    resumen = os.environ.get("GITHUB_STEP_SUMMARY")
    if resumen:
        with open(resumen, "a", encoding="utf-8") as f:
            f.write("### Programación\n\n```\n" + "\n".join(lineas) + "\n```\n"
                    "El día se cambia en `config/programacion.txt`.\n")


if __name__ == "__main__":
    main()
