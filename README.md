# 🌧️ PMA Early Warnings — Recomendación Agroclimática Mensual

**Proyecto:** Plataforma de Monitoreo Agroclimático (PMA)
**Departamentos:** Caquetá · Amazonas · Putumayo
**Fuentes:** IDEAM (pronóstico mensual) + CHIRPS / AgERA5 (histórico)

Una vez al mes el proceso toma el pronóstico de precipitación del IDEAM **para el mes siguiente**,
lo cruza con la climatología histórica, genera los productos (cambio porcentual de
precipitación y riesgo climático según la categoría SPEI modal de años análogos) y
**publica los GeoTIFF en el GeoServer de AClimate**. Corre desatendido en GitHub Actions.

---

## ⚙️ Cómo funciona

El workflow `.github/workflows/pma-produccion.yml` publica **una sola vez al mes, el día
configurado en `config/programacion.txt`** (hoy, el día **13**).

1. **Chequeo diario.** El workflow se despierta todos los días (00:17 hora Colombia) y en
   unos segundos revisa si hoy toca publicar. Si no toca, termina ahí. Solo el día
   configurado continúa con el proceso completo.
2. **Mes objetivo** = mes siguiente al actual (en noviembre → diciembre; en diciembre → enero
   del año siguiente).
3. **Elige el pronóstico del IDEAM** para ese mes (`src/orquestador.py`):
   - si el IDEAM **ya subió la emisión de este mes**, se usa esa;
   - si **todavía no la ha subido**, se usa como respaldo el pronóstico para ese mismo mes
     que el IDEAM emitió **el mes anterior** (el "segundo mes" de esa emisión);
   - si el archivo disponible es más antiguo, no existe o el servidor del IDEAM no
     responde, no se publica y se reintenta (ver abajo).
4. **Genera y publica** con `src/resampling_PMA.py`.
5. **Registra** en `state/publicados.json` qué emisión se usó, guarda mapas, GeoTIFF y el
   archivo del IDEAM como artefacto de la corrida, agrega una línea a `logs/corridas.log`
   y **envía el correo**.

**No hay actualización automática.** Lo que se publica ese día queda como el pronóstico del
mes, aunque el IDEAM suba después su emisión nueva. El correo siempre indica con qué
pronóstico se generó. Si se quiere reemplazar a mano, ver *Ejecución manual*.

### De dónde sale el respaldo

El IDEAM publica cada mes 6 archivos, uno por mes pronosticado
(`ENSAMBLE_PREC_MENSUAL_MM_AAAA.nc`), y **reemplaza** los que ya existían. Por eso, mientras
no suba la emisión de diciembre, el archivo `…_01_2027.nc` que está en su servidor es el
pronóstico de enero que emitió en noviembre. El proceso reconoce la emisión por la **fecha
en que el IDEAM subió el archivo** (cabecera `Last-Modified`):

| Fecha de subida del archivo | Se interpreta como | Qué se hace |
| --- | --- | --- |
| Mes en curso | Emisión del mes (primer mes) | Se publica |
| Mes anterior | Emisión anterior (segundo mes) | Se publica como respaldo |
| Más antigua | El IDEAM se saltó una emisión | No se publica |

### Si el día de publicación algo falla

Hay **días de reintento** (`DIAS_REINTENTO`, hoy 2): si el 13 no se logra publicar, se
intenta de nuevo el 14 y el 15. Los reintentos solo ocurren cuando no se publicó; si el 13
salió bien, el 14 y el 15 el chequeo diario termina sin hacer nada.

### Para que GitHub no desactive el workflow

GitHub desactiva los workflows programados de un repositorio público cuando pasan
**60 días sin actividad**. Dos cosas lo evitan:

- Cada publicación mensual deja un commit (`state/publicados.json` + `logs/corridas.log`),
  así que normalmente hay movimiento cada ~30 días.
- Como respaldo, el chequeo diario deja un commit de *keepalive* en `logs/corridas.log`
  si el último commit del repositorio tiene **45 días o más** (por ejemplo, si un mes no
  se publicó). En meses normales no hace nada.

### Correos (a todos los de `config/destinatarios.txt`)

- **Pronóstico publicado:** explica los dos mapas, adjunta los 6 PNG e indica con qué
  pronóstico se generó, en una frase neutra y sin explicaciones: *"Estos resultados se
  generaron con el pronóstico del IDEAM para enero de 2027, emitido en noviembre de 2026"*,
  seguido del nombre del archivo y la ruta donde está disponible.
- **Publicación retrasada:** el día de publicación no se logró publicar y quedan
  reintentos. Una sola vez por ciclo.
- **Pronóstico no disponible:** se agotaron los intentos del mes. Una sola vez por ciclo;
  después de este aviso ya no hay más intentos automáticos ese mes.

Los textos están en `src/notificaciones.py` (firma, enlace a AClimate, etc.).

La publicación es "todo o nada": antes de subir se verifica que existan los 6 stores
(3 departamentos × 2 variables); si falta alguno, no se sube nada. Cada subida a GeoServer
se reintenta hasta 3 veces.

---

## 📅 Cambiar el día de publicación (desde la web)

El día se cambia en **`config/programacion.txt`**. No hay que tocar el workflow.

```
DIA_PUBLICACION=13
DIAS_REINTENTO=2
```

1. En la página del repositorio abre la carpeta **`config`** y el archivo **`programacion.txt`**.
2. Haz clic en el **lápiz** (✏️ *Edit this file*).
3. Cambia el número de `DIA_PUBLICACION` (de **1 a 25**) y, si quieres, `DIAS_REINTENTO`
   (de **0 a 3**).
4. **Commit changes…** → *Commit directly to the `main` branch*.

El cambio aplica desde el siguiente chequeo diario. A tener en cuenta:

- Si en el mes en curso **ya se publicó**, el cambio empieza a regir el mes siguiente.
- Si **aún no se ha publicado** y pones un día que ya pasó, se publica en el siguiente
  chequeo diario (es decir, al día siguiente).
- Si el archivo queda mal escrito (por ejemplo `DIA_PUBLICACION=trece` o un día mayor a 25),
  la corrida aparece **en rojo** en la pestaña **Actions**, en el paso *"Leer
  config/programacion.txt"*, con un mensaje que dice qué línea corregir. No se publica nada
  hasta corregirlo.

> GitHub puede arrancar las corridas programadas con varias horas de retraso. Por eso el
> chequeo está programado en la madrugada: aunque se demore, cae dentro del día configurado.

---

## 📁 Estructura

```
.
├── .github/workflows/pma-produccion.yml  ← Workflow de producción (único)
├── src/programacion.py                   ← ¿Hoy toca publicar? Lee la configuración y el estado
├── src/orquestador.py                    ← Elige la emisión del IDEAM y lanza el proceso
├── src/resampling_PMA.py                 ← Procesa y publica UN mes
├── src/notificaciones.py                 ← Textos de los correos y control de avisos
├── config/programacion.txt               ← Día de publicación y días de reintento
├── config/destinatarios.txt              ← Correos que reciben las notificaciones
├── data/precip_spei_mensual.nc           ← Histórico CHIRPS/AgERA5 (mar-1981 a jun-2025)
├── data/departamentos.geojson            ← Límites de los 3 departamentos (Natural Earth 10m)
├── state/publicados.json                 ← Historial de lo publicado (lo actualiza el bot)
├── logs/corridas.log                     ← Bitácora (la actualiza el bot)
├── outputs/                              ← Salidas (se crea en cada corrida; no se versiona)
├── requirements.txt                      ← Versiones fijas (Python 3.12)
└── env.example.txt                       ← Plantilla de credenciales para correr en local
```

### Qué queda registrado de cada publicación

`state/publicados.json` guarda, por cada mes publicado, con qué se generó:

```json
"2027-01": {
  "ciclo": "2026-12",
  "publicado_utc": "2026-12-13T10:41:07Z",
  "emision": "2026-11",
  "mes_de_la_emision": 2,
  "tipo": "anterior",
  "archivo": "ENSAMBLE_PREC_MENSUAL_01_2027.nc",
  "url": "https://bart.ideam.gov.co/wrfideam/new_modelo/CPT/netcdf/PREC/ENSAMBLE_PREC_MENSUAL_01_2027.nc",
  "subido_ideam_utc": "2026-11-09T13:22:00Z",
  "bytes": 13631488,
  "sha256": "…",
  "run_id": "…"
}
```

`tipo` es `del_mes` (emisión del mes en curso) o `anterior` (respaldo). Como el IDEAM
reemplaza sus archivos, la copia exacta que se usó queda en el **artefacto de la corrida**
(`outputs/insumos/`, 90 días) y su huella `sha256` queda en este historial.

---

## 📧 Destinatarios de los correos

Todos los correos se envían a la lista de `config/destinatarios.txt`.
El archivo tiene **un correo por línea**; las líneas vacías y las que empiezan con `#` se ignoran.

```
# Destinatarios de las notificaciones del proceso PMA (exito, error y alertas).
d.agudelo@cgiar.org
otra.persona@ejemplo.org
```

### Agregar o quitar correos desde la web de GitHub

No hace falta instalar nada ni clonar el repositorio:

1. En la página del repositorio, abre la carpeta **`config`** y luego el archivo **`destinatarios.txt`**.
2. Haz clic en el **lápiz** (✏️ *Edit this file*), arriba a la derecha del contenido.
3. Edita la lista:
   - **Agregar:** escribe el correo nuevo en una línea nueva, al final.
   - **Quitar:** borra la línea completa de ese correo.
   - **Pausar temporalmente:** pon `#` al inicio de la línea (por ejemplo `# persona@ejemplo.org`)
     y para reactivarlo quita el `#`.
4. Haz clic en **Commit changes…**, escribe un mensaje corto, deja marcada la opción
   **Commit directly to the `main` branch** y confirma con **Commit changes**.

El cambio aplica desde la **siguiente corrida**; no hay que tocar nada más.

**Reglas:**

- Un solo correo por línea: no separes varios con comas ni punto y coma en la misma línea.
- Debe quedar **al menos un correo** sin `#`. Si el archivo queda sin ningún correo válido,
  la corrida falla al inicio y no se publica.
- Si **una línea** está mal escrita (sin `@`, con espacios, etc.), esa línea se **ignora**,
  la corrida continúa con las demás y queda una advertencia en la corrida (pestaña **Actions**).
- Los correos repetidos se envían una sola vez.

> ⚠️ Si el repositorio es público, estos correos quedan visibles para cualquiera.

---

## 🔐 Secrets (Settings → Secrets and variables → Actions)

| Secret             | Contenido                                                     |
| ------------------ | ------------------------------------------------------------- |
| `GEO_URL`          | URL REST del GeoServer de AClimate                            |
| `GEO_WORKSPACE`    | Workspace donde están los mosaicos                            |
| `GEO_USER`         | Usuario del GeoServer                                         |
| `GEO_PWD`          | Contraseña del GeoServer                                      |
| `GEO_STORE_PREFIX` | (opcional) prefijo de los stores; por defecto = workspace     |
| `GEO_FILE_PREFIX`  | (opcional) prefijo de los granules; por defecto = workspace   |
| `MAIL_USER`        | Correo emisor de notificaciones                               |
| `MAIL_PASSWORD`    | Contraseña del correo (Gmail: **App Password** con 2FA)       |

Los stores esperados en GeoServer se llaman `{GEO_STORE_PREFIX}_st_{departamento}_{variable}`,
con departamento ∈ {caqueta, amazonas, putumayo} y variable ∈ {pct_change, spei}.

---

## ▶️ Ejecución manual y pruebas

**Actions → PMA - Produccion → Run workflow.** Una corrida manual se ejecuta siempre, sin
importar el día. Opciones (todas opcionales):

| Opción          | Uso                                                                                     |
| --------------- | --------------------------------------------------------------------------------------- |
| `skip_publish`  | **Modo prueba**: genera mapas y el texto del correo, sin publicar, sin tocar el estado y sin enviar correos |
| `fuente`        | `auto` (por defecto): emisión del mes si existe; si no, la anterior. `solo_del_mes`: solo procesa si el IDEAM ya subió la emisión del mes |
| `forzar`        | Vuelve a publicar un mes que ya está publicado en este ciclo (y reenvía el correo)       |
| `base_month/year` | Simula otro mes base (se procesa el siguiente a ese)                                  |

En **modo prueba**, el texto del correo aparece en el resumen de la corrida (pestaña
*Summary*) y en el artefacto (`outputs/correos/`), junto con los mapas.

**Casos frecuentes**

- *Publicar ya, sin esperar al día configurado:* Run workflow sin marcar nada.
- *El IDEAM subió su emisión después de que publicamos con la anterior y queremos
  reemplazar:* Run workflow con `forzar` marcado y `fuente = solo_del_mes`. Si el IDEAM
  aún no la ha subido, no hace nada.
- *Probar cada camino sin publicar* (`skip_publish` marcado): con `base_month` se elige el
  mes base. El resultado depende de qué tenga el IDEAM en ese momento: emisión del mes,
  respaldo o "emisión demasiado antigua".

### En local

```bash
pip install -r requirements.txt
export PMA_MONTH=12 PMA_YEAR=2026 PMA_SKIP_PUBLISH=1
python src/resampling_PMA.py            # un mes puntual, sin publicar (descarga el archivo)
# o el ciclo completo, sin publicar:
PMA_SKIP_PUBLISH=1 python src/orquestador.py
python src/notificaciones.py            # muestra los correos que se enviarían
python src/programacion.py              # ¿hoy tocaría publicar?
```

Para publicar desde local exporta `GEO_URL`, `GEO_WORKSPACE`, `GEO_USER` y `GEO_PWD`
(o copia `env.example.txt` a `env.txt` para las credenciales).

### Variables de entorno

| Variable                | Default                     | Descripción                                          |
| ----------------------- | --------------------------- | ---------------------------------------------------- |
| `PMA_MONTH/PMA_YEAR`    | — (requeridas en el script) | Mes objetivo de `resampling_PMA.py`                  |
| `PMA_DEPARTMENTS`       | `Caquetá,Amazonas,Putumayo` | Departamentos a procesar                             |
| `PMA_K`                 | `3`                         | Nº de años análogos para la moda SPEI                |
| `PMA_N_MESES`           | `1`                         | Meses hacia adelante que procesa el orquestador      |
| `PMA_FUENTE`            | `auto`                      | `auto` o `solo_del_mes` (ver arriba)                 |
| `PMA_MAX_MESES_ATRAS`   | `1`                         | Antigüedad máxima de la emisión usada como respaldo  |
| `PMA_FORZAR`            | vacío                       | `1` = republica aunque el mes ya esté publicado      |
| `PMA_SKIP_PUBLISH`      | vacío                       | `1` = no publica (modo prueba)                       |
| `PMA_ESPERA_SUBIDA_MIN` | `30`                        | Si el IDEAM modificó el archivo hace menos de N min, espera y lo descarga de nuevo |
| `PMA_MIN_COBERTURA`     | `0.5`                       | Fracción mínima de píxeles con dato por departamento |
| `PMA_HTTP_RETRIES/BACKOFF` | `5` / `30`               | Reintentos y espera (s) de la descarga del IDEAM     |
| `PMA_GEO_RETRIES/BACKOFF`  | `3` / `20`               | Reintentos y espera (s) de cada subida a GeoServer   |
| `PMA_IDEAM_BASE_URL`    | servidor del IDEAM          | Sobrescribe la URL base (pruebas)                    |
| `PMA_HOY`               | hoy (hora Colombia)         | Simula otra fecha `AAAA-MM-DD` (solo pruebas)        |

---

## 📦 Productos generados (por departamento y mes)

| Archivo                                   | Contenido                                           |
| ----------------------------------------- | --------------------------------------------------- |
| `cambio_pct_MM_YYYY_{depto}.tif`          | Cambio % de precipitación vs climatología           |
| `spei_moda_MM_YYYY_{depto}.tif`           | Categoría SPEI modal (1 seco, 2 normal, 3 húmedo)   |
| `mapa_cambio_pct_MM_YYYY_{depto}.png`     | Mapa del cambio porcentual                          |
| `mapa_riesgo_clima_MM_YYYY_{depto}.png`   | Mapa de riesgo climático (categoría SPEI)           |
| `qc_pixels_MM_YYYY_{depto}.png`           | Diagnóstico de píxeles corregidos por el QC         |
| `insumos/ENSAMBLE_PREC_MENSUAL_MM_YYYY.nc`| Copia del archivo del IDEAM con el que se generó    |
| `correos/*.txt`                           | Texto de los correos de la corrida                  |
| `resultado.json`                          | Resultado de la corrida y procedencia del pronóstico |

Los mapas llevan, sobre el marco, la emisión del IDEAM con la que se generaron
(por ejemplo *"Pronóstico de precipitación: IDEAM, emisión de noviembre de 2026"*).

Los GeoTIFF (EPSG:4326, float32, LZW) se publican como granules
`{GEO_FILE_PREFIX}_st_{depto}_{variable}_YYYYMM.tif` y quedan disponibles vía WMS/WCS en AClimate.

---

## Datos

- `data/departamentos.geojson` se extrajo de Natural Earth 10m admin-1
  (`ne_10m_admin_1_states_provinces`, campos `name` → `departamento` e `iso_3166_2`).
- El histórico cubre marzo de 1981 a junio de 2025, así que la climatología usa 44 o 45 años
  según el mes.

## Licencia

Uso libre para instituciones y personas interesadas en servicios agroclimáticos.
Si lo usas o adaptas, cita el repositorio y las fuentes originales (IDEAM, CHIRPS, AgERA5, Natural Earth).
