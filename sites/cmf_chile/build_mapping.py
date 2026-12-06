"""Genera connector/catalog/cmf_chile/mapping.json desde el reverse engineering de www.cmfchile.cl.
Solo consultas públicas de lectura sin login ni captcha (la búsqueda global de hechos esenciales, hechos2.php, lleva captcha y queda fuera)."""
import json
from pathlib import Path

O = "https://www.cmfchile.cl/institucional"
ENT = O + "/mercados/entidad.php?vig=VI&control=svs"
RUT = {"descripcion": "RUT de la entidad sin dígito verificador ni puntos, p. ej. 96874030", "requerido": True}
TIPO = {"descripcion": "Código del tipo de entidad: RVEMI emisores de valores, BANCO bancos, CSVID seguros de vida, CSGEN seguros generales, RGAFM adm. de fondos mutuos, RGAFI adm. de fondos de inversión, COBOL corredores de bolsa, CLARI clasificadoras de riesgo", "requerido": True, "ejemplo": "RVEMI"}
MERCADO = {"descripcion": "Mercado del tipo de entidad: V valores (RVEMI, RGAFM, COBOL...), S seguros (CSVID, CSGEN), B bancos (BANCO)", "requerido": True, "ejemplo": "V"}


def paso(i, method, url, query, body=None):
    return {"har_index": i, "method": method, "url": url, "query": query, "verb": "read", "role": "business_read",
            "body": body, "depends_on": [], "decided_by": "reverse engineering"}


acciones = {
    "Buscar entidad fiscalizada": {
        "tool": "buscar_entidad", "verbo": "read", "filtro": "Nombre o RUT a buscar dentro del listado (sin distinguir mayúsculas ni tildes)",
        "descripcion": "Lista las entidades fiscalizadas por la CMF de un tipo (emisores, bancos, aseguradoras, fondos...) con su RUT y vigencia; con filtro devuelve solo las que coinciden. Sirve para obtener el RUT que piden las demás tools",
        "parametros": {"entidad": TIPO | {"descripcion": TIPO["descripcion"]}, "mercado": MERCADO, "Estado": {"descripcion": "Obligatorio: VI vigentes, NV no vigentes, TO todas", "requerido": True, "ejemplo": "VI"}},
        "pasos": [paso(1, "GET", O + "/mercados/descargar_consulta", ["mercado", "entidad", "Estado"])]},
    "Ver ficha de identificación de la entidad": {
        "tool": "ver_ficha_entidad", "verbo": "read",
        "descripcion": "Ficha de identificación de una entidad fiscalizada: razón social, RUT, vigencia, domicilio, teléfono, sitio web, número y fecha de inscripción en el registro",
        "parametros": {"rut": RUT, "tipoentidad": TIPO, "mercado": MERCADO},
        "pasos": [paso(2, "GET", ENT + "&pestania=1", ["rut", "tipoentidad", "mercado"])]},
    "Ver hechos esenciales de una entidad": {
        "tool": "ver_hechos_esenciales_entidad", "verbo": "read", "filtro": True,
        "descripcion": "Hechos esenciales que una entidad comunicó a la CMF (fecha y hora, número de documento, materia) en los últimos N días o entre dos fechas",
        "parametros": {"rut": RUT, "tipoentidad": TIPO, "mercado": MERCADO,
                       "dias": {"descripcion": "Últimos N días (por defecto 365)"},
                       "dd": {"descripcion": "Día desde (dd), si se usa rango"}, "mm": {"descripcion": "Mes desde (mm)"}, "aa": {"descripcion": "Año desde (aaaa)"},
                       "dd2": {"descripcion": "Día hasta (dd)"}, "mm2": {"descripcion": "Mes hasta (mm)"}, "aa2": {"descripcion": "Año hasta (aaaa)"}},
        "pasos": [paso(3, "POST", ENT + "&pestania=25", ["rut", "tipoentidad", "mercado"],
                       {"dd": "", "mm": "", "aa": "", "dd2": "", "mm2": "", "aa2": "", "dias": "365", "entidad": "", "formulario": "1"})]},
    "Ver 12 mayores accionistas": {
        "tool": "ver_mayores_accionistas", "verbo": "read",
        "descripcion": "Los 12 mayores accionistas de una sociedad emisora con acciones suscritas, pagadas y % de propiedad, del último trimestre informado o de un período (mes 03, 06, 09 o 12 y año)",
        "parametros": {"rut": RUT, "tipoentidad": TIPO, "mercado": MERCADO,
                       "mm": {"descripcion": "Mes del período: 03, 06, 09 o 12 (vacío = último informado)"}, "aa": {"descripcion": "Año del período (aaaa)"}},
        "pasos": [paso(4, "GET", ENT + "&pestania=5", ["rut", "tipoentidad", "mercado", "mm", "aa"])]},
    "Ver sanciones de una entidad": {
        "tool": "ver_sanciones_entidad", "verbo": "read",
        "descripcion": "Sanciones que la CMF aplicó a una entidad (número de resolución, fecha, materia, archivo) en los últimos N días o entre dos fechas",
        "parametros": {"rut": RUT, "tipoentidad": TIPO, "mercado": MERCADO,
                       "dias": {"descripcion": "Últimos N días, p. ej. 3650 para 10 años", "ejemplo": "3650"},
                       "fecha_inicio": {"descripcion": "Fecha desde dd/mm/aaaa"}, "fecha_fin": {"descripcion": "Fecha hasta dd/mm/aaaa"}},
        "pasos": [paso(5, "GET", ENT + "&pestania=36&formulario=1", ["rut", "tipoentidad", "mercado", "dias", "fecha_inicio", "fecha_fin"])]},
    "Ver directores y ejecutivos": {
        "tool": "ver_directores_entidad", "verbo": "read",
        "descripcion": "Registro de directores, administradores y liquidadores vigentes de una entidad, con cargo y fecha de nombramiento",
        "parametros": {"rut": RUT, "tipoentidad": TIPO, "mercado": MERCADO},
        "pasos": [paso(6, "GET", ENT + "&pestania=46", ["rut", "tipoentidad", "mercado"])]},
    "Ver hechos esenciales recientes del mercado": {
        "tool": "hechos_esenciales_recientes", "verbo": "read", "filtro": "Texto para dejar solo los hechos de una entidad o materia (p. ej. 'dividendos')",
        "descripcion": "Hechos esenciales recibidos por la CMF en los últimos 7 días de todas las entidades (fecha y hora, número de documento, entidad, materia); se actualiza cada minuto",
        "pasos": [paso(7, "GET", O + "/hechos/hechos_portada.php", [])]},
    "Ver sanciones cursadas por la CMF": {
        "tool": "listar_sanciones_cmf", "verbo": "read", "filtro": "Texto para dejar solo las sanciones de una entidad, persona o materia",
        "descripcion": "Listado de resoluciones de sanción cursadas por la CMF (fecha, resolución, sancionado, materia), del más reciente al más antiguo",
        "pasos": [paso(8, "GET", O + "/sanciones/sanciones_portada.php", [])]},
}

mapping = {"site": "www.cmfchile.cl", "decided_by": "reverse engineering", "acciones": acciones, "formularios_sin_ejecutar": []}
out = Path(__file__).resolve().parents[2] / "connector/catalog/cmf_chile/mapping.json"
out.write_text(json.dumps(mapping, ensure_ascii=False, indent=2) + "\n")
print(f"{len(acciones)} acciones en {out}")
