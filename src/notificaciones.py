#!/usr/bin/env python3
"""
Arma los correos de la corrida a partir de outputs/resultado.json y decide cuales enviar.
Lo ejecuta el workflow (paso "Preparar correos") desde la raiz del repo.

Correos (todos van a config/destinatarios.txt):
  - Publicado       : se publico el pronostico. Explica los mapas e indica con que
                      pronostico del IDEAM se genero: mes pronosticado, mes en que se
                      emitio, nombre del archivo y su ruta. Solo el dato, sin explicaciones.
  - Retraso         : el dia de publicacion no se logro publicar y quedan reintentos.
                      Se envia UNA sola vez por ciclo.
  - No disponible   : se agotaron los intentos del ciclo sin publicar. Una vez por ciclo;
                      con este aviso el ciclo queda cerrado (no hay mas intentos automaticos).

El control de "una vez por ciclo" se guarda en state/publicados.json (clave "avisos").
Nunca se envian avisos de retraso/no disponible si el mes ya esta publicado en el ciclo
(por ejemplo, cuando falla una republicacion manual) ni en corridas de prueba o simuladas.

Salidas:
  - $GITHUB_OUTPUT        asuntos, cuerpos y banderas para los pasos de correo del workflow
  - outputs/correos/*.txt vista previa de los tres correos (queda en el artefacto)
  - $GITHUB_STEP_SUMMARY  resumen de la corrida (y el correo, en modo prueba)

Variables de entorno: MODO_PRUEBA ("true"), DESTINATARIOS (lista ya validada; vacia si no
hay a quien enviar), DEST_INVALIDOS (cuantas lineas invalidas se ignoraron).
"""
import os
import sys
import json

# programacion.py vive junto a este archivo: se asegura que se pueda importar
# sin importar desde que carpeta o como se lance el script.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import programacion as prog  # noqa: E402

RESULTADO = os.path.join(prog.RAIZ, "outputs", "resultado.json")
CORREOS_DIR = os.path.join(prog.RAIZ, "outputs", "correos")
ENLACE_ACLIMATE = "https://amazonia.aclimate.org/scenario"
FIRMA = "Programa Mundial de Alimentos (PMA)"
DEPTOS = "Caquetá, Amazonas y Putumayo"
MOTIVOS_IDEAM = ("sin_archivo", "ideam_sin_respuesta", "emision_antigua")


def pie_tecnico(texto, run_url):
    return ("\n\n---\n"
            f"Para quien administre el sistema: {texto}\n"
            f"Detalle de la corrida: {run_url}")


def parrafo_origen(tag, f):
    """
    Parrafo del correo que dice con que pronostico del IDEAM se genero el mes `tag`.
    Es neutro a proposito: solo el dato (mes pronosticado, mes de emision, archivo y ruta),
    sin explicar por que se uso una emision u otra.
    """
    if not f:
        return ""
    if f.get("emision"):
        intro = (f"Estos resultados se generaron con el pronóstico del IDEAM para {prog.largo(tag)}, "
                 f"emitido en {prog.largo(f['emision'])}.")
    else:
        intro = f"Estos resultados se generaron con el pronóstico del IDEAM para {prog.largo(tag)}."
    return "\n".join([intro,
                      f"Archivo: {f.get('archivo', '-')}",
                      f"Disponible en: {f.get('url', '-')}"])


def fuente_corta(f):
    """Una linea para la bitacora y el resumen."""
    if not f:
        return "-"
    etiqueta = {"del_mes": "emision del mes", "anterior": "respaldo: emision anterior",
                "antigua": "emision antigua", "desconocida": "emision sin confirmar"}
    return (f"{f.get('archivo', '-')} emision={f.get('emision') or 'desconocida'} "
            f"({etiqueta.get(f.get('tipo'), f.get('tipo'))})")


def causa_tecnica(motivo, objetivo, f):
    f = f or {}
    if motivo == "ideam_sin_respuesta":
        return f"el servidor del IDEAM no respondió al descargar el pronóstico de {objetivo}"
    if motivo == "sin_archivo":
        return f"el IDEAM no tiene ningún archivo para {objetivo}"
    if motivo == "emision_antigua":
        return (f"el archivo del IDEAM para {objetivo} ({f.get('archivo', '-')}) es de la emisión "
                f"{f.get('emision', '?')}, más antigua de lo permitido como respaldo")
    return f"falló el procesamiento o la publicación de {objetivo}; ver el log"


def main():
    run_url = "{}/{}/actions/runs/{}".format(
        os.environ.get("GITHUB_SERVER_URL", "https://github.com"),
        os.environ.get("GITHUB_REPOSITORY", "pmasattsv/pma-pipeline-mensual"),
        os.environ.get("GITHUB_RUN_ID", "local"))

    try:
        with open(RESULTADO, encoding="utf-8") as f:
            r = json.load(f)
        falla_temprana = False
    except (FileNotFoundError, json.JSONDecodeError):
        r, falla_temprana = {}, True

    modo_prueba = (os.environ.get("MODO_PRUEBA", "").strip().lower() == "true"
                   or bool(r.get("modo_prueba")))
    destinatarios = os.environ.get("DESTINATARIOS")          # None = corrida local
    hay_destinatarios = destinatarios is None or bool(destinatarios.strip())
    dest_invalidos = int(os.environ.get("DEST_INVALIDOS") or 0)

    hoy = prog.hoy_colombia()
    try:
        cfg = r.get("programacion") or prog.leer_programacion()
    except ValueError:
        cfg = {"dia": prog.DIA_DEFECTO, "reintentos": prog.REINTENTOS_DEFECTO}
    dia, ultimo_dia = cfg["dia"], cfg["dia"] + cfg["reintentos"]

    ciclo = r.get("ciclo") or f"{hoy.year}-{hoy.month:02d}"
    objetivo = (r.get("objetivos") or [prog.sumar(ciclo, 1)])[0]
    publicados = r.get("publicados", [])
    pendientes = r.get("pendientes", [])
    errores = r.get("errores", [])
    omitidos = r.get("omitidos", [])
    fuentes = r.get("fuentes", {})
    motivos = r.get("motivos", {})
    simulado = bool(r.get("simulado"))
    if falla_temprana:
        errores = ["la corrida fallo antes de terminar (no se genero resultado.json)"]
        ultimo_intento = hoy.day >= ultimo_dia
    else:
        ultimo_intento = bool(r.get("ultimo_intento"))
    motivo = "falla_temprana" if falla_temprana else motivos.get(objetivo, "error_pipeline")
    por_ideam = motivo in MOTIVOS_IDEAM

    # ---------------- Decidir que se notifica ----------------
    notificar_error = notificar_alerta = False
    if (pendientes or errores) and not modo_prueba and not simulado:
        est = prog.cargar_estado()
        avisos = est["avisos"].setdefault(ciclo, {})
        if prog.publicado_en_ciclo(est, objetivo, ciclo):
            pass   # el mes ya esta publicado: lo que fallo fue una republicacion, no se avisa
        elif ultimo_intento and not avisos.get("sin_pronostico"):
            notificar_alerta = True
        elif not ultimo_intento and not avisos.get("error"):
            notificar_error = True
        if not hay_destinatarios:
            # Sin destinatarios validos no se puede enviar: no se marca como avisado.
            notificar_error = notificar_alerta = False
        if notificar_alerta or notificar_error:
            avisos["sin_pronostico" if notificar_alerta else "error"] = True
            prog.guardar_estado(est)

    # ---------------- Notas para quien administra (van al resumen de la corrida, no al correo) ----------------
    notas = [fuentes[t]["aviso"] for t in r.get("objetivos", []) if fuentes.get(t, {}).get("aviso")]
    if dest_invalidos:
        notas.append(f"se ignoraron {dest_invalidos} línea(s) inválida(s) de config/destinatarios.txt")

    # ---------------- Correo: pronostico publicado ----------------
    pub_corto = " y ".join(prog.corto(p) for p in publicados) or prog.corto(objetivo)
    pub_largo = " y ".join(prog.largo(p) for p in publicados) or prog.largo(objetivo)
    origen = "\n\n".join(p for p in (parrafo_origen(t, fuentes.get(t))
                                     for t in (publicados or [objetivo])) if p)
    asunto_ok = f"Pronóstico agroclimático de {pub_corto} – {DEPTOS}"
    cuerpo_ok = f"""Cordial saludo,

Compartimos el pronóstico agroclimático para {pub_largo} en los departamentos de {DEPTOS}.

{origen or 'Estos resultados se generaron con el pronóstico de precipitación del IDEAM.'}

En los adjuntos encontrará dos mapas por departamento:

• Cambio porcentual de la precipitación: compara la lluvia pronosticada para el mes con el promedio histórico de ese mismo mes. Los valores negativos (tonos naranja y rojo) indican menos lluvia de lo normal; los positivos (tonos verde y azul), más lluvia de lo normal.

• Riesgo agroclimático: clasifica cada zona como Verano (seco), Normal o Invierno (húmedo), a partir de los años del registro histórico cuyo comportamiento de lluvia fue más parecido al pronosticado.

Estos mapas son una orientación para la planificación y deben usarse junto con la información local y los boletines oficiales.

Fuentes: pronóstico de precipitación del IDEAM; registro histórico CHIRPS y AgERA5 (1981–2025).
Los mapas también se pueden consultar en AClimate Amazonía: {ENLACE_ACLIMATE}

Este es un mensaje automático.

{FIRMA}"""

    # ---------------- Correo: publicacion retrasada ----------------
    fin_ciclo = f"{ultimo_dia} de {prog.nombre_mes(ciclo)}"
    asunto_retraso = f"Pronóstico agroclimático de {prog.corto(objetivo)} – publicación retrasada"
    if falla_temprana:
        causa = f"la corrida del ciclo {ciclo} falló antes de terminar"
    else:
        causa = causa_tecnica(motivo, objetivo, fuentes.get(objetivo)) + f" (ciclo {ciclo})"
    cuerpo_retraso = f"""Cordial saludo,

El pronóstico agroclimático de {prog.largo(objetivo)} para {DEPTOS} presentó un inconveniente técnico durante su generación y su publicación se retrasará.

El sistema lo intentará de nuevo automáticamente hasta el {fin_ciclo} y, en cuanto quede disponible, recibirá el correo habitual con los mapas. No es necesario que haga nada.

Este es un mensaje automático.

{FIRMA}""" + pie_tecnico(
        f"{causa}. Este aviso se envía una sola vez por ciclo; hay reintentos automáticos "
        f"hasta el día {ultimo_dia}.", run_url)

    # ---------------- Correo: no disponible este mes ----------------
    siguiente = prog.sumar(objetivo, 1)
    if por_ideam:
        razon = "porque no fue posible obtener del IDEAM el pronóstico de precipitación en el que se basa"
        si_luego = "Si el pronóstico del IDEAM queda disponible más adelante, podrá generarse y se lo enviaremos."
    else:
        razon = "por un inconveniente técnico que no se pudo resolver dentro del periodo de publicación"
        si_luego = "Si el inconveniente se resuelve, el pronóstico podrá generarse y se lo enviaremos."
    asunto_sin = f"Pronóstico agroclimático de {prog.corto(objetivo)} – no disponible este mes"
    cuerpo_sin = f"""Cordial saludo,

Le informamos que este mes no se publicará el pronóstico agroclimático de {prog.largo(objetivo)} para {DEPTOS}, {razon}.

{si_luego} De lo contrario, la próxima publicación será la de {prog.largo(siguiente)}, el {dia} de {prog.nombre_mes(prog.sumar(ciclo, 1))}.

Este es un mensaje automático.

{FIRMA}""" + pie_tecnico(
        f"se agotaron los intentos del ciclo {ciclo} (días {dia} al {ultimo_dia}) sin publicar "
        f"{objetivo}: {causa}. Ya no habrá más intentos automáticos este mes; si se resuelve, "
        "se puede lanzar a mano desde Actions (Run workflow).", run_url)

    # ---------------- Resumen para el log, la bitacora y la pagina de la corrida ----------------
    fuente_txt = "; ".join(fuente_corta(fuentes[t]) for t in r.get("objetivos", []) if t in fuentes) or "-"
    j = lambda k: ", ".join(r.get(k, [])) or "-"
    resumen = "\n".join([
        f"Ciclo de ejecucion:      {ciclo}{' (mes base simulado)' if simulado else ''}",
        f"Mes objetivo:            {objetivo}",
        f"Fuente IDEAM:            {fuente_txt}",
        f"Publicados ahora:        {j('publicados')}",
        f"Generados (modo prueba): {j('generados_sin_publicar')}",
        f"Ya estaban publicados:   {j('ya_estaban')}",
        f"Sin insumo del IDEAM:    {j('pendientes')}",
        f"Omitidos (solo_del_mes): {', '.join(omitidos) or '-'}",
        f"Errores:                 {', '.join(errores) or '-'}",
        f"Modo prueba:             {modo_prueba}",
        f"Ultimo intento de ciclo: {ultimo_intento}",
        f"Correo retraso:          {'se envia' if notificar_error else 'no'}",
        f"Correo no disponible:    {'se envia' if notificar_alerta else 'no'}",
    ] + [f"Nota:                    {n}" for n in notas])
    print(resumen)

    # Vista previa de los correos (queda en el artefacto de la corrida)
    os.makedirs(CORREOS_DIR, exist_ok=True)
    se_envia_ok = bool(publicados) and not modo_prueba
    previas = [("1_publicado.txt", asunto_ok, cuerpo_ok, se_envia_ok),
               ("2_retraso.txt", asunto_retraso, cuerpo_retraso, notificar_error),
               ("3_no_disponible.txt", asunto_sin, cuerpo_sin, notificar_alerta)]
    for nombre, asunto, cuerpo, se_envia in previas:
        with open(os.path.join(CORREOS_DIR, nombre), "w", encoding="utf-8") as f:
            f.write(f"[{'SE ENVIA en esta corrida' if se_envia else 'vista previa: NO se envia en esta corrida'}]\n"
                    f"Asunto: {asunto}\n\n{cuerpo}\n")

    pagina = os.environ.get("GITHUB_STEP_SUMMARY")
    if pagina:
        generado = publicados or r.get("generados_sin_publicar", [])
        with open(pagina, "a", encoding="utf-8") as f:
            f.write(f"### Resultado del ciclo {ciclo}\n\n```\n{resumen}\n```\n")
            if generado:
                titulo = "Correo enviado" if se_envia_ok else "Vista previa del correo (no se envió)"
                f.write(f"\n### {titulo}\n\n```\nAsunto: {asunto_ok}\n\n{cuerpo_ok}\n```\n")

    salidas = {
        "periodo": ciclo,
        "publicados": str(len(publicados)),
        "pendientes": str(len(pendientes)),
        "errores": str(len(errores)),
        "fuente": fuente_txt,
        "notificar_error": str(notificar_error).lower(),
        "notificar_alerta": str(notificar_alerta).lower(),
        "asunto_ok": asunto_ok, "cuerpo_ok": cuerpo_ok,
        "asunto_retraso": asunto_retraso, "cuerpo_retraso": cuerpo_retraso,
        "asunto_sin": asunto_sin, "cuerpo_sin": cuerpo_sin,
    }
    destino = os.environ.get("GITHUB_OUTPUT")
    with (open(destino, "a", encoding="utf-8") if destino else open(os.devnull, "w")) as f:
        for k, v in salidas.items():
            f.write(f"{k}<<__FIN_{k}__\n{v}\n__FIN_{k}__\n")
    if not destino:
        for k, v in salidas.items():
            print(f"\n===== {k} =====\n{v}")


if __name__ == "__main__":
    main()
