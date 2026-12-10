"""Jugadores de Boca y los otros clubes en los que jugaron, desde Wikidata (datos libres, CC0).

Se usa para la «Grilla bostera». Se baja una vez por semana a datos/wikidata/jugadores_boca.json.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import urllib.parse

from comun import DATOS, ahora, config, guardar_json, http_get, leer_json, log

ARCHIVO = DATOS / "wikidata" / "jugadores_boca.json"
BOCA = "Q170703"
DIAS = 7
MIN_JUGADORES_CLUB = 8   # clubes con menos jugadores compartidos no sirven para la grilla

# Con p:/ps: entran todas las afirmaciones de "miembro del equipo", no solo las de mejor rango: si un jugador tiene
# su club actual marcado como preferido, wdt:P54 devuelve solo ese y el jugador (o sus otros clubes) quedaba afuera.
CONSULTA = """SELECT ?p ?pLabel (GROUP_CONCAT(DISTINCT STRAFTER(STR(?c), "entity/"); separator="|") AS ?clubes) WHERE {
  ?p p:P54 ?sb . ?sb ps:P54 wd:%s . ?sb wikibase:rank ?rb . FILTER(?rb != wikibase:DeprecatedRank)
  ?p p:P106/ps:P106 wd:Q937857 .
  OPTIONAL { ?p p:P54 ?sc . ?sc ps:P54 ?c . ?sc wikibase:rank ?rc . FILTER(?rc != wikibase:DeprecatedRank) }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "es,en". }
} GROUP BY ?p ?pLabel""" % BOCA
VERSION = 5  # al cambiar la consulta, se vuelve a bajar sin esperar la semana

# A muchos jugadores Wikidata no les tiene cargado Boca (Benedetto, Fabra, Merentiel...). A los de la base de
# Historia de Boca que no vinieron en la consulta de arriba se los busca por fecha de nacimiento y apellido.
CONSULTA_FECHAS = """SELECT ?p (GROUP_CONCAT(DISTINCT ?lab; separator="|") AS ?labs) ?d
  (GROUP_CONCAT(DISTINCT STRAFTER(STR(?c), "entity/"); separator="|") AS ?clubes) WHERE {
  VALUES ?d { %s }
  ?p wdt:P569 ?d . ?p p:P106/ps:P106 wd:Q937857 .
  ?p rdfs:label ?lab . FILTER(LANG(?lab) IN ("es", "en"))
  OPTIONAL { ?p p:P54 ?s . ?s ps:P54 ?c . ?s wikibase:rank ?r . FILTER(?r != wikibase:DeprecatedRank) }
} GROUP BY ?p ?d"""
FECHAS_POR_CONSULTA = 50

# A muchos les falta la selección en Wikidata (Benedetto, Tevez...). Las categorías de Wikipedia en inglés
# "<País> men's international footballers" (jugadores con partidos en la selección mayor) completan ese dato.
PAISES_EN = {"Argentina": "Argentina", "Uruguay": "Uruguay", "Colombia": "Colombia", "Paraguay": "Paraguay",
             "Brasil": "Brazil", "Italia": "Italy", "Perú": "Peru", "Chile": "Chile", "Ecuador": "Ecuador",
             "Bolivia": "Bolivia", "Venezuela": "Venezuela", "México": "Mexico", "España": "Spain"}


def _ua() -> str:
    return f"RinconBosteroBot/1.0 ({config().get('sitio', {}).get('url', '')}; grilla de jugadores) python-urllib"


def nombre_corto(etiqueta: str) -> str:
    """'Club Atlético River Plate' → 'River Plate'; 'selección de fútbol de Argentina' → 'Selección Argentina'."""
    t = etiqueta.strip()
    m = re.match(r"(?i)selecci[oó]n de f[uú]tbol del? (.+)$", t)
    if m:
        pais = m.group(1)
        gent = {"Argentina": "Argentina", "Uruguay": "uruguaya", "Paraguay": "paraguaya", "Colombia": "colombiana",
                "Brasil": "brasileña", "Chile": "chilena", "Perú": "peruana", "Bolivia": "boliviana",
                "Ecuador": "ecuatoriana", "Venezuela": "venezolana", "México": "mexicana"}.get(pais)
        return f"Selección {gent}" if gent else f"Selección de {pais}"
    for pref in ("Club Atlético ", "Club Deportivo ", "Club Social y Deportivo ", "Club de Fútbol ", "Club de Futbol ", "Asociación Atlética ",
                 "Club de Gimnasia y Esgrima ", "Club Ferro Carril ", "Club "):
        if t.startswith(pref) and len(t) > len(pref) + 3:
            t = t[len(pref):]
            break
    t = re.sub(r"\s+(Fútbol Club|Football Club|Futebol Clube|F\.C\.|FC|Club de Fútbol)$", "", t)
    arreglos = {"Gimnasia y Esgrima La Plata": "Gimnasia (LP)", "La Plata": "Gimnasia (LP)",
                "Estudiantes de La Plata": "Estudiantes (LP)", "San Lorenzo de Almagro": "San Lorenzo",
                "Newell’s Old Boys": "Newell's", "Newell's Old Boys": "Newell's", "Oeste": "Ferro",
                "Clube de Regatas do Flamengo": "Flamengo", "Sport Club Corinthians Paulista": "Corinthians",
                "Inter de Milán": "Inter", "A.S. Roma": "Roma", "A.C. Milan": "Milan", "Real Zaragoza": "Zaragoza",
                "Villarreal": "Villarreal", "Atlético de Madrid": "Atlético Madrid", "Colo-Colo": "Colo Colo",
                "Universidad Católica": "U. Católica (Chile)", "Quilmes Atlético": "Quilmes",
                "Talleres de Córdoba": "Talleres", "Genoa Cricket & Football": "Genoa"}
    return arreglos.get(t, t)


def _palabras(texto: str) -> set[str]:
    from comun import normalizar
    return {x for x in re.sub(r"[^a-z ]", " ", normalizar(texto or "")).split() if len(x) > 2}


def _sparql(consulta: str) -> list[dict]:
    url = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(consulta)
    datos = json.loads(http_get(url, intentos=2, timeout=90, headers={
        "User-Agent": _ua(), "Accept": "application/sparql-results+json"}).decode("utf-8"))
    return datos.get("results", {}).get("bindings", [])


def internacionales(pais_en: str) -> set[str]:
    """Los QID de Wikidata de los artículos de la categoría de internacionales de ese país (Wikipedia en inglés)."""
    qids, cont = set(), {}
    for _ in range(20):
        params = {"action": "query", "format": "json", "generator": "categorymembers", "gcmnamespace": "0",
                  "gcmlimit": "500", "prop": "pageprops", "ppprop": "wikibase_item",
                  "gcmtitle": f"Category:{pais_en} men's international footballers", **cont}
        j = json.loads(http_get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params), intentos=2,
                                timeout=30, headers={"User-Agent": _ua()}).decode("utf-8"))
        for p in ((j.get("query") or {}).get("pages") or {}).values():
            q = (p.get("pageprops") or {}).get("wikibase_item")
            if q:
                qids.add(q)
        cont = j.get("continue") or {}
        if not cont:
            break
    return qids


def faltantes_de_historia(nombres_wikidata: list[str]) -> list[list]:
    """Jugadores de Historia de Boca que la consulta principal no trajo, buscados en Wikidata por fecha de
    nacimiento + apellido. Devuelve [nombre en Wikidata, [clubes], QID]."""
    import time
    try:
        import jugadores_hdb
        hdb = jugadores_hdb.jugadores()
    except Exception as e:
        log(f"Wikidata: no pude leer la base de Historia de Boca ({e})")
        return []
    ya = [_palabras(n) for n in nombres_wikidata]
    buscar: dict[str, list[tuple[set, set]]] = {}  # fecha → [(apellidos, nombres)]
    for j in hdb.values():
        m = re.fullmatch(r"(\d\d)/(\d\d)/(\d{4})", j.get("nac") or "")
        ap, _, no = (j.get("an") or "").partition(",")
        apellidos, nombres = _palabras(ap), _palabras(no)
        if not m or not apellidos or not (j.get("pj") or 0):
            continue
        if any(apellidos & w and (not nombres or nombres & w) for w in ya):
            continue  # ya está
        buscar.setdefault(f"{m.group(3)}-{m.group(2)}-{m.group(1)}", []).append((apellidos, nombres))
    fechas = sorted(buscar)
    salida = []
    for i in range(0, len(fechas), FECHAS_POR_CONSULTA):
        tanda = fechas[i:i + FECHAS_POR_CONSULTA]
        valores = " ".join(f'"{f}T00:00:00Z"^^xsd:dateTime' for f in tanda)
        try:
            filas = _sparql(CONSULTA_FECHAS % valores)
        except Exception as e:
            log(f"Wikidata: falló una tanda de fechas de nacimiento ({e})")
            continue
        por_fecha: dict[str, list] = {}
        for b in filas:
            por_fecha.setdefault(b["d"]["value"][:10], []).append(b)
        for f in tanda:
            for apellidos, nombres in buscar[f]:
                cand = []
                for b in por_fecha.get(f, []):
                    etiquetas = [x for x in b["labs"]["value"].split("|") if x]
                    buena = next((x for x in etiquetas if apellidos & _palabras(x)), None)
                    if buena:
                        cand.append((buena, b))
                if len(cand) == 1:
                    nombre, b = cand[0]
                    clubes = [c for c in (b.get("clubes") or {}).get("value", "").split("|") if c and c != BOCA]
                    salida.append([nombre, sorted(set(clubes)), b["p"]["value"].rsplit("/", 1)[-1]])
        time.sleep(1)
    log(f"Wikidata: {len(salida)} jugadores de Historia de Boca sumados por fecha de nacimiento "
        f"(de {sum(len(v) for v in buscar.values())} que faltaban)")
    return salida


def actualizar(forzar: bool = False) -> bool:
    previo = leer_json(ARCHIVO, {}) or {}
    if (not forzar and previo.get("version") == VERSION
            and previo.get("consultado", "") > (ahora() - dt.timedelta(days=DIAS)).isoformat()):
        return False
    url = "https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(CONSULTA)
    try:
        datos = json.loads(http_get(url, intentos=2, timeout=90, headers={
            "User-Agent": _ua(), "Accept": "application/sparql-results+json"}).decode("utf-8"))
    except Exception as e:
        log(f"Wikidata: no pude bajar los jugadores ({e}). Queda la copia anterior.")
        return False
    filas = datos.get("results", {}).get("bindings", [])
    jugadores, cuenta = [], {}
    for b in filas:
        nombre = (b.get("pLabel") or {}).get("value", "").strip()
        if not nombre or re.fullmatch(r"Q\d+", nombre):
            continue
        clubes = sorted({c for c in (b.get("clubes") or {}).get("value", "").split("|") if c and c != BOCA})
        jugadores.append([nombre, clubes, (b.get("p") or {}).get("value", "").rsplit("/", 1)[-1]])
    vistos = {x[0] for x in jugadores}
    jugadores += [x for x in faltantes_de_historia([x[0] for x in jugadores]) if x[0] not in vistos]
    for _, clubes, _q in jugadores:
        for c in clubes:
            cuenta[c] = cuenta.get(c, 0) + 1
    if len(jugadores) < max(300, int(len(previo.get("jugadores") or []) * 0.9)):  # algo salió mal: no piso una copia buena
        log(f"Wikidata: vinieron solo {len(jugadores)} jugadores. Queda la copia anterior.")
        return False
    utiles = [c for c, n in cuenta.items() if n >= MIN_JUGADORES_CLUB]
    etiquetas = {}
    for i in range(0, len(utiles), 50):
        u = ("https://www.wikidata.org/w/api.php?action=wbgetentities&props=labels&languages=es|en&format=json&ids="
             + "|".join(utiles[i:i + 50]))
        try:
            ents = json.loads(http_get(u, intentos=2, timeout=30, headers={"User-Agent": _ua()}).decode()).get("entities", {})
        except Exception as e:
            log(f"Wikidata: no pude leer los nombres de los clubes ({e}).")
            return False
        for q, ent in ents.items():
            lab = (ent.get("labels") or {})
            etiquetas[q] = (lab.get("es") or lab.get("en") or {}).get("value", "")
    clubes, selecciones = {}, {}
    for q in utiles:
        et = etiquetas.get(q, "")
        if not et or re.search(r"(?i)sub-?\d|olímpic|juvenil|reserva|femenin|B$", et):
            continue
        clubes[q] = {"nombre": nombre_corto(et), "jugadores": cuenta[q]}
        m = re.match(r"(?i)selecci[oó]n de f[uú]tbol del? (.+)$", et.strip())
        if m and m.group(1) in PAISES_EN:
            selecciones[q] = PAISES_EN[m.group(1)]
    for q, pais in selecciones.items():
        try:
            miembros = internacionales(pais)
        except Exception as e:
            log(f"Wikipedia: no pude leer los internacionales de {pais} ({e})")
            continue
        sumados = 0
        for x in jugadores:
            if x[2] in miembros and q not in x[1]:
                x[1] = sorted(x[1] + [q])
                sumados += 1
        clubes[q]["jugadores"] += sumados
        log(f"Wikipedia: {sumados} jugadores de Boca sumados a {clubes[q]['nombre']}")
    salida = {"_fuente": "Wikidata (CC0). Jugadores con «miembro del equipo deportivo: Club Atlético Boca Juniors».",
              "consultado": ahora().isoformat(), "version": VERSION, "clubes": clubes,
              "jugadores": [[n, [c for c in cs if c in clubes]] for n, cs, _q in sorted(jugadores)]}
    guardar_json(ARCHIVO, salida)
    log(f"Wikidata: {len(jugadores)} jugadores de Boca, {len(clubes)} clubes para la grilla")
    return True


def ejecutar() -> None:
    actualizar()


if __name__ == "__main__":
    actualizar(forzar=True)
