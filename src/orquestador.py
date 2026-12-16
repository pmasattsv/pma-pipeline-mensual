#!/usr/bin/env python3
"""
Orquestador de produccion PMA: una publicacion al mes.

Cuando corre (el workflow lo lanza el dia configurado en config/programacion.txt):
  1. Calcula el mes objetivo: el mes SIGUIENTE al mes en curso (PMA_N_MESES=1 por defecto),
     manejando el cambio de anio (dic -> ene del anio siguiente).
  2. Descarga UNA sola vez el archivo del IDEAM de ese mes y decide con que emision se
     trabaja, segun la fecha en que el IDEAM lo subio (cabecera Last-Modified):
       - subido en el mes en curso   -> EMISION DEL MES (primer mes de esa emision).
       - subido el mes anterior      -> RESPALDO: el pronostico que el IDEAM emitio el mes
                                        pasado para ese mismo mes objetivo (segundo mes).
       - mas antiguo, inexistente o el IDEAM no responde -> no se publica.
     El IDEAM nombra los archivos por mes pronosticado y los reemplaza con cada emision:
     mientras no suba la emision nueva, el archivo disponible ES el de la emision anterior.
  3. Ejecuta resampling_PMA.py con el archivo descargado (genera productos y publica).
  4. Registra en state/publicados.json que emision se uso (archivo, URL, fecha de subida,
     sha256) y deja el detalle en outputs/resultado.json para los correos.

No hay actualizacion automatica: lo publicado ese dia queda como el pronostico del mes,
aunque el IDEAM suba despues la emision nueva (se puede republicar a mano con PMA_FORZAR).

Codigos de salida:
  0 = se publico (o no habia nada por hacer)
  2 = el pipeline fallo (procesamiento o publicacion en GeoServer)
  3 = no se pudo obtener del IDEAM un pronostico utilizable

Variables de entorno:
  PMA_N_MESES            cuantos meses hacia adelante generar (default 1 = solo el siguiente)
  PMA_BASE_MONTH /       simular otro mes base en pruebas (default: hoy). Si solo se da el
  PMA_BASE_YEAR          mes, se asume el anio actual (y viceversa).
  PMA_FUENTE             "auto" (default): emision del mes si existe; si no, la del mes anterior.
                         "solo_del_mes": solo procesa si el IDEAM ya subio la emision del mes.
  PMA_MAX_MESES_ATRAS    antiguedad maxima de la emision usada como respaldo (default 1 mes)
  PMA_FORZAR             "1" vuelve a publicar aunque el mes ya este publicado en este ciclo
  PMA_SKIP_PUBLISH       "1" modo prueba: genera productos sin publicar ni tocar el estado
  PMA_ESPERA_SUBIDA_MIN  si el IDEAM modifico el archivo hace menos de N minutos, se espera y
                         se descarga de nuevo, para no leerlo a medio subir (default 30; 0 = no)
  PMA_HTTP_RETRIES /     intentos y espera base (s) de la descarga del IDEAM (default 5 / 30;
  PMA_HTTP_BACKOFF       la espera crece: 30, 60, 90...)
  PMA_IDEAM_BASE_URL     sobreescribe la URL base del IDEAM (pruebas / cambio de servidor)
  Ademas las de programacion.py (PMA_HOY, PMA_STATE_FILE...) y resampling_PMA.py (GEO_*, etc.)
"""
import os
import sys
import json
import time
import hashlib
import datetime
import subprocess
import email.utils
import urllib.request
import urllib.error

# programacion.py vive junto a este archivo: se asegura que se pueda importar
# sin importar desde que carpeta o como se lance el script.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import programacion as prog  # noqa: E402

IDEAM_BASE_URL = (os.environ.get("PMA_IDEAM_BASE_URL", "").strip().rstrip("/")
                  or "https://bart.ideam.gov.co/wrfideam/new_modelo/CPT/netcdf/PREC")
AQUI = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(prog.RAIZ, "outputs")
INSUMOS_DIR = os.path.join(OUTPUT_DIR, "insumos")
RESULT_FILE = os.path.join(OUTPUT_DIR, "resultado.json")
UTC = datetime.timezone.utc


def verdadero(valor):
    return (valor or "").strip().lower() in ("1", "true", "yes", "si", "sí")


def ahora_utc():
    return datetime.datetime.now(UTC)


def iso(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def mes_base(hoy):
    """(anio, mes, simulado). Sin variables: el mes en curso (hora Colombia)."""
    y = os.environ.get("PMA_BASE_YEAR", "").strip()
    m = os.environ.get("PMA_BASE_MONTH", "").strip()
    try:
        yy = int(y) if y else hoy.year
        mm = int(m) if m else hoy.month
    except ValueError:
        raise SystemExit(f"ERROR: PMA_BASE_YEAR/PMA_BASE_MONTH deben ser numeros (anio='{y}', mes='{m}').")
    if not 1 <= mm <= 12:
        raise SystemExit(f"ERROR: PMA_BASE_MONTH fuera de rango: {mm}")
    return yy, mm, (yy, mm) != (hoy.year, hoy.month)


def nombre_archivo(ym):
    y, m = map(int, ym.split("-"))
    return f"ENSAMBLE_PREC_MENSUAL_{m:02d}_{y}.nc"


def fecha_http(valor):
    """Cabecera Last-Modified -> datetime en UTC (None si no viene o no se entiende)."""
    if not valor:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(valor)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def descargar(url, destino):
    """
    Descarga el archivo a `destino` y devuelve un dict con:
      estado: "ok" | "no_existe" (HTTP 404) | "sin_respuesta" (error tras los reintentos)
      last_modified (datetime UTC o None), bytes, sha256, etag, detalle
    """
    intentos = int(os.environ.get("PMA_HTTP_RETRIES") or 5)
    espera = int(os.environ.get("PMA_HTTP_BACKOFF") or 30)
    tmp = destino + ".part"
    detalle = ""
    for intento in range(1, intentos + 1):
        try:
            with urllib.request.urlopen(url, timeout=180) as resp:
                if resp.status != 200:
                    raise IOError(f"respuesta HTTP {resp.status}")
                esperado = (resp.headers.get("Content-Length") or "").strip()
                h, n = hashlib.sha256(), 0
                with open(tmp, "wb") as f:
                    while True:
                        bloque = resp.read(1 << 20)
                        if not bloque:
                            break
                        f.write(bloque)
                        h.update(bloque)
                        n += len(bloque)
                if esperado.isdigit() and int(esperado) != n:
                    raise IOError(f"descarga incompleta ({n} de {esperado} bytes)")
                if n == 0:
                    raise IOError("el archivo llego vacio")
                os.replace(tmp, destino)
                return {"estado": "ok", "last_modified": fecha_http(resp.headers.get("Last-Modified")),
                        "bytes": n, "sha256": h.hexdigest(), "etag": resp.headers.get("ETag"),
                        "detalle": ""}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {"estado": "no_existe", "detalle": "HTTP 404"}
            detalle = f"HTTP {e.code}"
        except Exception as e:   # red, tiempo de espera, descarga cortada...
            detalle = f"{type(e).__name__}: {e}"
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        print(f"    IDEAM: {detalle} (intento {intento}/{intentos})")
        if intento < intentos:
            time.sleep(espera * intento)
    return {"estado": "sin_respuesta", "detalle": detalle}


def existe_en_ideam(url, intentos=3, espera=10):
    """True/False si el servidor lo confirmo; None si no respondio."""
    for intento in range(1, intentos + 1):
        try:
            # GET sin leer el cuerpo: solo estado y cabeceras.
            with urllib.request.urlopen(url, timeout=60) as resp:
                return resp.status == 200
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
        except Exception:
            pass
        if intento < intentos:
            time.sleep(espera)
    return None


def esperar_si_recien_subido(d, url, destino):
    """Si el IDEAM acaba de modificar el archivo, espera y lo descarga de nuevo."""
    minutos = float(os.environ.get("PMA_ESPERA_SUBIDA_MIN") or 30)
    lm = d.get("last_modified")
    if not lm or minutos <= 0:
        return d
    edad = (ahora_utc() - lm).total_seconds() / 60
    if not 0 <= edad < minutos:
        return d
    falta = minutos - edad
    print(f"    el IDEAM modifico el archivo hace {edad:.0f} min: puede estar subiendo la emision.")
    print(f"    Se esperan {falta:.0f} min y se descarga de nuevo.")
    time.sleep(falta * 60)
    return descargar(url, destino)


def obtener_fuente(tag, ciclo, hoy, max_atras, modo_fuente):
    """
    Descarga el archivo del mes `tag` y determina su procedencia.
    Devuelve (fuente, motivo, ruta_local):
      fuente  dict con la procedencia (None si no se pudo descargar)
      motivo  None si se debe procesar; si no: "sin_archivo" | "ideam_sin_respuesta" |
              "emision_antigua" | "no_es_del_mes"
    """
    nombre = nombre_archivo(tag)
    url = f"{IDEAM_BASE_URL}/{nombre}"
    destino = os.path.join(INSUMOS_DIR, nombre)
    os.makedirs(INSUMOS_DIR, exist_ok=True)
    print(f"    descargando {url}")

    d = descargar(url, destino)
    if d["estado"] == "ok":
        d = esperar_si_recien_subido(d, url, destino)
    if d["estado"] == "no_existe":
        print("    el IDEAM no tiene ningun archivo para este mes -> no se puede publicar.")
        return None, "sin_archivo", None
    if d["estado"] != "ok":
        print(f"    el servidor del IDEAM no respondio ({d['detalle']}) -> no se puede publicar.")
        return None, "ideam_sin_respuesta", None

    lm = d["last_modified"]
    lm_col = lm.astimezone(prog.TZ_COLOMBIA) if lm else None
    emision = f"{lm_col.year}-{lm_col.month:02d}" if lm_col else None
    if emision is None:
        tipo, atras, lead = "desconocida", None, None
    else:
        atras = prog.idx(ciclo) - prog.idx(emision)     # 0 = emision del mes en curso
        lead = prog.idx(tag) - prog.idx(emision)        # 1 = primer mes de la emision
        tipo = "del_mes" if atras <= 0 else ("anterior" if atras <= max_atras else "antigua")

    # Verificacion cruzada: la emision del mes en curso tambien crea el archivo del sexto mes.
    sexto = nombre_archivo(prog.sumar(ciclo, 6))
    existe_sexto = existe_en_ideam(f"{IDEAM_BASE_URL}/{sexto}")
    aviso = ""
    if tipo == "del_mes" and existe_sexto is False:
        aviso = (f"la fecha de subida indica emision de {ciclo}, pero aun no aparece {sexto} "
                 f"(sexto mes de esa emision); conviene revisar la carpeta del IDEAM.")
    elif tipo in ("anterior", "antigua") and existe_sexto:
        aviso = (f"ya existe {sexto} (emision de {ciclo}), pero {nombre} conserva fecha de "
                 f"{emision}; conviene revisar la carpeta del IDEAM.")

    fuente = {
        "archivo": nombre,
        "url": url,
        "emision": emision,
        "tipo": tipo,
        "meses_atras": atras,
        "mes_de_la_emision": lead,
        "subido_ideam_utc": iso(lm),
        "subido_ideam_fecha": lm_col.date().isoformat() if lm_col else None,
        "consulta_fecha": hoy.isoformat(),
        "descargado_utc": iso(ahora_utc()),
        "bytes": d["bytes"],
        "sha256": d["sha256"],
        "etag": d.get("etag"),
        "sexto_mes": {"archivo": sexto, "existe": existe_sexto},
        "aviso": aviso,
    }

    print(f"    archivo: {nombre}  ({d['bytes'] / 1e6:.1f} MB, sha256 {d['sha256'][:12]}...)")
    print(f"    subido por el IDEAM: {fuente['subido_ideam_fecha'] or 'sin fecha'}"
          f"  -> emision {emision or 'desconocida'}")
    if aviso:
        print(f"    AVISO: {aviso}")

    if tipo == "antigua":
        print(f"    la emision es de hace {atras} meses (maximo permitido: {max_atras}) -> no se publica.")
        return fuente, "emision_antigua", destino
    if modo_fuente == "solo_del_mes" and tipo != "del_mes":
        print("    PMA_FUENTE=solo_del_mes y el IDEAM aun no sube la emision del mes -> se omite.")
        return fuente, "no_es_del_mes", destino
    if tipo == "del_mes":
        print("    -> se usa la EMISION DEL MES.")
    elif tipo == "anterior":
        print(f"    -> RESPALDO: el IDEAM aun no sube la emision de {ciclo}; se usa la de {emision} "
              f"(mes {lead} de esa emision).")
    else:
        print("    -> el servidor no informo la fecha de subida; se procesa sin poder confirmar la emision.")
    return fuente, None, destino


def texto_fuente(fuente):
    """Texto corto para el pie de los mapas."""
    if fuente.get("emision"):
        return f"IDEAM, emisión de {prog.largo(fuente['emision'])}"
    return "IDEAM"


def ejecutar_pipeline(tag, fuente, ruta_local):
    y, m = map(int, tag.split("-"))
    env = os.environ.copy()
    env["PMA_MONTH"] = str(m)
    env["PMA_YEAR"] = str(y)
    env["PMA_IDEAM_FILE"] = ruta_local
    env["PMA_FUENTE_TEXTO"] = texto_fuente(fuente)
    print(f"    -> Ejecutando pipeline para {tag} ...", flush=True)
    res = subprocess.run([sys.executable, "resampling_PMA.py"], cwd=AQUI, env=env)
    return res.returncode


def guardar_json(ruta, data):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def main():
    n = int(os.environ.get("PMA_N_MESES") or 1)
    max_atras = int(os.environ.get("PMA_MAX_MESES_ATRAS") or 1)
    modo_fuente = os.environ.get("PMA_FUENTE", "").strip().lower() or "auto"
    if modo_fuente not in ("auto", "solo_del_mes"):
        raise SystemExit(f"ERROR: PMA_FUENTE debe ser 'auto' o 'solo_del_mes' (dice '{modo_fuente}').")
    modo_prueba = verdadero(os.environ.get("PMA_SKIP_PUBLISH"))
    forzar = verdadero(os.environ.get("PMA_FORZAR"))
    try:
        cfg = prog.leer_programacion()
    except ValueError as e:
        raise SystemExit(f"ERROR: {e}")

    hoy = prog.hoy_colombia()
    base_y, base_m, simulado = mes_base(hoy)
    ciclo = f"{base_y}-{base_m:02d}"
    objetivos = [prog.sumar(ciclo, i) for i in range(1, n + 1)]
    ultimo_intento = (not simulado) and hoy.day >= cfg["dia"] + cfg["reintentos"]

    print("=" * 66)
    print(f"Fecha (Colombia): {hoy.isoformat()}   Ciclo: {ciclo}{'  (mes base simulado)' if simulado else ''}")
    print(f"Dia de publicacion: {cfg['dia']} (+{cfg['reintentos']} de reintento)   "
          f"Ultimo intento del ciclo: {'si' if ultimo_intento else 'no'}")
    print(f"Fuente: {modo_fuente}   Respaldo maximo: {max_atras} mes(es) atras   Forzar: {'si' if forzar else 'no'}")
    if modo_prueba:
        print("MODO PRUEBA: se generan productos SIN publicar, ignorando y sin modificar el estado.")
    print(f"Meses objetivo ({n}): " + ", ".join(objetivos))
    print("=" * 66)

    estado = prog.cargar_estado()
    resultado = {"ciclo": ciclo, "hoy": hoy.isoformat(), "objetivos": objetivos,
                 "publicados": [], "ya_estaban": [], "pendientes": [], "omitidos": [],
                 "errores": [], "generados_sin_publicar": [], "republicacion": [],
                 "motivos": {}, "fuentes": {},
                 "modo_prueba": modo_prueba, "simulado": simulado, "forzar": forzar,
                 "fuente_modo": modo_fuente, "programacion": cfg,
                 "ultimo_intento": ultimo_intento, "sin_pronostico": False}

    for tag in objetivos:
        print(f"\n[{tag}]")
        ya = prog.publicado_en_ciclo(estado, tag, ciclo)
        if ya and not modo_prueba and not forzar:
            print("    ya se publico en este ciclo -> se omite (PMA_FORZAR=1 para volver a publicar).")
            resultado["ya_estaban"].append(tag)
            continue
        if ya and not modo_prueba:
            print("    ya estaba publicado en este ciclo: se vuelve a publicar (forzar).")
            resultado["republicacion"].append(tag)

        fuente, motivo, ruta_local = obtener_fuente(tag, ciclo, hoy, max_atras, modo_fuente)
        if fuente:
            resultado["fuentes"][tag] = fuente
        if motivo:
            resultado["motivos"][tag] = motivo
            resultado["omitidos" if motivo == "no_es_del_mes" else "pendientes"].append(tag)
            continue

        code = ejecutar_pipeline(tag, fuente, ruta_local)
        if code == 0 and modo_prueba:
            print(f"    OK generado {tag} (modo prueba, no publicado).")
            resultado["generados_sin_publicar"].append(tag)
        elif code == 0:
            print(f"    OK publicado {tag}.")
            resultado["publicados"].append(tag)
            estado["publicaciones"][tag] = {
                "ciclo": ciclo,
                "publicado_utc": iso(ahora_utc()),
                "emision": fuente["emision"],
                "mes_de_la_emision": fuente["mes_de_la_emision"],
                "tipo": fuente["tipo"],
                "archivo": fuente["archivo"],
                "url": fuente["url"],
                "subido_ideam_utc": fuente["subido_ideam_utc"],
                "bytes": fuente["bytes"],
                "sha256": fuente["sha256"],
                "run_id": os.environ.get("GITHUB_RUN_ID", "local"),
            }
            prog.guardar_estado(estado)   # se guarda de inmediato: lo publicado no se pierde
        else:
            print(f"    ERROR el pipeline fallo para {tag} (codigo {code}).")
            resultado["errores"].append(tag)
            resultado["motivos"][tag] = "error_pipeline"

    # Un mes que ya estaba publicado y solo fallo al REpublicarse no cuenta como "sin publicar".
    sin_publicar = [t for t in resultado["pendientes"] + resultado["errores"]
                    if t not in resultado["republicacion"]]
    if ultimo_intento and sin_publicar and not modo_prueba:
        resultado["sin_pronostico"] = True
    guardar_json(RESULT_FILE, resultado)

    print("\n" + "=" * 66)
    print("RESUMEN:")
    print(f"  Publicados ahora       : {resultado['publicados'] or '-'}")
    print(f"  Generados (modo prueba): {resultado['generados_sin_publicar'] or '-'}")
    print(f"  Ya estaban publicados  : {resultado['ya_estaban'] or '-'}")
    print(f"  Sin insumo del IDEAM   : {resultado['pendientes'] or '-'}")
    print(f"  Omitidos (solo_del_mes): {resultado['omitidos'] or '-'}")
    print(f"  Errores                : {resultado['errores'] or '-'}")
    for tag, f in resultado["fuentes"].items():
        print(f"  Fuente {tag}: {f['archivo']} | emision {f['emision'] or 'desconocida'} ({f['tipo']})")
    if resultado["sin_pronostico"]:
        print(f"  ULTIMO INTENTO del ciclo y quedan meses sin publicar: {sin_publicar}")
    print("=" * 66)

    sys.exit(2 if resultado["errores"] else (3 if resultado["pendientes"] else 0))


if __name__ == "__main__":
    main()
