"""Wärmepumpen-Regelwerksmonitor: öffentliche CELLAR-Quellenprüfung (Prototyp)."""
import logging
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import requests
from flask import Flask, jsonify, request

app = Flask(__name__)
FRONTEND = "https://waermepumpen-monitoring.onrender.com"
CELLAR = "https://publications.europa.eu/resource/celex/"

@app.after_request
def cors(response):
    response.headers["Access-Control-Allow-Origin"] = FRONTEND
    response.headers["Vary"] = "Origin"
    return response

@app.get("/")
def home():
    return jsonify(status="online", application="Wärmepumpen-Regelwerksmonitor Österreich", message="Backend funktioniert")

@app.route("/api/test", methods=["GET", "POST"])
def test():
    if request.method == "GET":
        return jsonify(status="bereit", message="Test-Schnittstelle erreichbar")
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="JSON-Daten erwartet"), 400
    if data.get("test") is not True:
        return jsonify(error="Nur Testdaten erlaubt"), 403
    return jsonify(status="erfolgreich", message="Testdaten empfangen")


def xml_metadata(payload, celex):
    """Extract language-specific title and record dates without inferring legal status."""
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return {"format": "nicht als XML lesbar", "celex_im_metadatensatz": False}
    titles = []
    dates = {}
    values = []
    for elem in root.iter():
        local = elem.tag.rsplit("}", 1)[-1].lower()
        text = (elem.text or "").strip()
        values.extend(str(v) for v in elem.attrib.values())
        if text:
            values.append(text)
        if local in ("expression_title", "title") and len(text) > 30:
            lang = next((v for k, v in elem.attrib.items() if k.endswith("}lang")), "")
            titles.append((lang, text[:600]))
        if local in ("creationdate", "lastmodificationdate") and text:
            dates[local] = text
    title = next((t for lang, t in titles if lang.lower().startswith("de")), titles[0][1] if titles else None)
    year_number = celex[1:5] + "/" + str(int(celex[6:]))
    expected_type = "verordnung" if celex[5] == "R" else "richtlinie"
    title_match = bool(title and year_number in title and expected_type in title.lower())
    return {
        "format": "XML/RDF",
        "celex_im_metadatensatz": any(celex in value for value in values),
        "titel_kandidat": title,
        "titel_passt_zu_nummer_und_typ": title_match,
        "datensatz_erstellungsdatum": dates.get("creationdate"),
        "datensatz_letzte_aenderung": dates.get("lastmodificationdate"),
        "hinweis": "Datensatzdaten sind keine Inkrafttretens- oder Anwendungsdaten."
    }


@app.get("/api/cellar-diagnose")
def cellar_diagnose():
    """Read-only inspection of public RDF predicates; never return the entire document."""
    celex = (request.args.get("celex") or "32024R0573").strip().upper()
    if not re.fullmatch(r"3(?:19|20)\d{2}[RL]\d{4}", celex):
        return jsonify(error="CELEX-Format nicht unterstützt"), 400
    try:
        resp = requests.get(CELLAR + celex, headers={
            "Accept": "application/rdf+xml", "Accept-Language": "deu",
            "User-Agent": "Regelwerksmonitor-Test/1.0"}, timeout=20)
        resp.raise_for_status()
        if len(resp.content) > 4_000_000:
            return jsonify(status="zu_gross"), 413
        root = ET.fromstring(resp.content)
    except requests.RequestException as exc:
        app.logger.warning("CELLAR Diagnose Abruffehler: %s", type(exc).__name__)
        return jsonify(status="abruf_fehler", fehlertyp=type(exc).__name__), 502
    except ET.ParseError:
        return jsonify(status="kein_xml", content_type=resp.headers.get("Content-Type", "")), 502
    fields = {}
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        text = (el.text or "").strip()
        if text and len(text) <= 500:
            fields.setdefault(tag, [])
            if text not in fields[tag] and len(fields[tag]) < 3:
                fields[tag].append(text)
        for attr, value in el.attrib.items():
            key = tag + "/@" + attr.rsplit("}", 1)[-1]
            if len(value) <= 500:
                fields.setdefault(key, [])
                if value not in fields[key] and len(fields[key]) < 3:
                    fields[key].append(value)
    # Bound response size and only show likely relevant predicates.
    keywords = ("celex", "title", "date", "language", "identifier", "resource", "type", "label", "issued", "created", "subject")
    relevant = {k: v for k, v in fields.items() if any(word in k.lower() for word in keywords)}
    return jsonify(status="diagnose", celex_angefragt=celex,
                   content_type=resp.headers.get("Content-Type", ""),
                   praedikate={k: relevant[k] for k in sorted(relevant)[:35]},
                   hinweis="Diagnose öffentlich zugänglicher Metadaten; keine Rechtsprüfung und keine Speicherung.")


@app.get("/api/recherche")
def recherche():
    query = (request.args.get("q") or "").strip()
    if len(query) > 100:
        return jsonify(error="Bezeichnung zu lang"), 400
    match = re.fullmatch(r"(?:(?:EU|Verordnung|Richtlinie|VO|RL)[\s()/-]*)?(20\d{2})/(\d{1,4})", query, re.I)
    if not match:
        return jsonify(status="nicht_unterstuetzt", hinweis="Derzeit nur EU-Rechtsakte im Format EU 2024/573. Normen und österreichische Regelwerke folgen."), 422
    year, number = match.groups()
    # If the user specified a type, do not search the other type.
    lower = query.lower()
    kinds = [("R", "EU-Verordnung")] if "verordnung" in lower or re.search(r"\bvo\b", lower) else ([("L", "EU-Richtlinie")] if "richtlinie" in lower or re.search(r"\brl\b", lower) else [("R", "EU-Verordnung"), ("L", "EU-Richtlinie")])
    hits = []
    failures = []
    for letter, category in kinds:
        celex = f"3{year}{letter}{int(number):04d}"
        url = CELLAR + celex
        try:
            resp = requests.get(url, headers={"Accept": "application/rdf+xml", "Accept-Language": "deu", "User-Agent": "Regelwerksmonitor-Test/1.0"}, timeout=20, allow_redirects=True)
            app.logger.info("CELLAR %s HTTP=%s Content-Type=%s", celex, resp.status_code, resp.headers.get("Content-Type", ""))
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            if len(resp.content) > 4_000_000:
                failures.append(f"{celex}: Antwort zu groß")
                continue
            meta = xml_metadata(resp.content, celex)
            hit = {"bezeichnung": f"{category} {year}/{int(number)}", "kategorie": category, "celex": celex,
                   "quelle": url, "abgerufen_am": datetime.now(timezone.utc).date().isoformat(),
                   "pruefung_erforderlich": True, "metadaten": meta}
            hit["identitaet_bestaetigt"] = bool(meta["titel_passt_zu_nummer_und_typ"] or meta["celex_im_metadatensatz"])
            hits.append(hit)
        except requests.RequestException as exc:
            app.logger.warning("CELLAR-Abfrage %s fehlgeschlagen: %s", celex, str(exc))
            failures.append(f"{celex}: Abruf fehlgeschlagen")
    if not hits:
        return jsonify(status="nicht_verifiziert", hinweis="Kein auswertbarer CELLAR-Datensatz. Keine Daten übernommen.", fehler=failures), 503
    return jsonify(status="quellen_vorschlag", treffer=hits, pruefung_erforderlich=True,
                   hinweis="Nur Quellen- und Metadatenvorschlag. Titel, Ausgabe, Rechtsstand, Anwendungsfristen und technische Anforderungen sind nicht abschließend geprüft. Keine automatische Übernahme.")


@app.get("/api/textstellen")
def textstellen():
    """Read-only candidate passages from official CELLAR XHTML. No legal conclusions."""
    from bs4 import BeautifulSoup
    celex=(request.args.get("celex") or "").strip().upper()
    if not re.fullmatch(r"3(?:19|20)\d{2}[RL]\d{4}", celex):
        return jsonify(error="CELEX-Format nicht unterstützt"), 400
    try:
        resp=requests.get(CELLAR+celex,headers={
            "Accept":"application/xhtml+xml", "Accept-Language":"deu",
            "User-Agent":"Regelwerksmonitor-Test/1.0"},timeout=25)
        resp.raise_for_status()
        if len(resp.content)>6_000_000:
            return jsonify(status="zu_gross",hinweis="Dokument zu groß für diesen Test."),413
        content_type=resp.headers.get("Content-Type","").lower()
        if "html" not in content_type and "xml" not in content_type:
            return jsonify(status="format_nicht_unterstuetzt",content_type=content_type),422
        soup=BeautifulSoup(resp.content,"html.parser")
        for el in soup(["script","style","nav","footer"]):el.decompose()
        paragraphs=[]
        for el in soup.find_all(["p","li"]):
            text=" ".join(el.get_text(" ",strip=True).split())
            if 55<=len(text)<=1500 and any(k in text.lower() for k in
                ("wärmepump", "kältemittel", "treibhausgas", "in kraft", "gilt ab", "anhang iv", "verbot", "gwp")):
                if text not in paragraphs:paragraphs.append(text[:750])
            if len(paragraphs)>=12:break
        if not paragraphs:
            return jsonify(status="keine_textstellen",hinweis="XHTML abgerufen, aber keine geeigneten Textstellen erkannt. Keine Anforderungen abgeleitet.",content_type=content_type),422
        return jsonify(status="textstellen_vorschlag",celex=celex,quelle=CELLAR+celex,
            textstellen=[{"text":p,"pruefung_erforderlich":True} for p in paragraphs],
            hinweis="Ungeprüfte Textauszüge, keine rechtliche Bewertung. Artikel-/Anhangzuordnung, Fristen und Anwendbarkeit müssen anhand der amtlichen Fassung geprüft werden.")
    except requests.RequestException as exc:
        app.logger.warning("CELLAR XHTML Abruf %s: %s",celex,type(exc).__name__)
        return jsonify(status="nicht_verfuegbar",hinweis="XHTML derzeit nicht abrufbar; keine Angaben übernommen."),502


@app.get("/api/fundstellen")
def fundstellen():
    """Experimental heading-based excerpts; no automatic legal classification."""
    from bs4 import BeautifulSoup
    celex=(request.args.get("celex") or "").strip().upper()
    if not re.fullmatch(r"3(?:19|20)\d{2}[RL]\d{4}",celex):
        return jsonify(error="CELEX-Format nicht unterstützt"),400
    try:
        resp=requests.get(CELLAR+celex,headers={"Accept":"application/xhtml+xml","Accept-Language":"deu","User-Agent":"Regelwerksmonitor-Test/1.0"},timeout=25)
        resp.raise_for_status()
        if len(resp.content)>6_000_000:
            return jsonify(status="zu_gross"),413
        soup=BeautifulSoup(resp.content,"html.parser")
        for el in soup(["script","style","nav","footer"]):el.decompose()
        # Text nodes rather than naive keyword paragraphs, to locate section headings.
        lines=[" ".join(x.split()) for x in soup.stripped_strings]
        lines=[x for x in lines if x and len(x)<2500]
        targets=[("Artikel 5",r"^Artikel\s+5$"),("Artikel 10",r"^Artikel\s+10$"),("Artikel 11",r"^Artikel\s+11$"),("Anhang IV",r"^Anhang\s+IV$")]
        results=[]
        for label,pattern in targets:
            matches=[i for i,t in enumerate(lines) if re.match(pattern,t,re.I)]
            if not matches:continue
            i=matches[0]
            excerpts=[]
            for item in lines[i+1:i+35]:
                if re.match(r"^(Artikel\s+\d+|Anhang\s+[IVX]+)$",item,re.I):break
                if len(item)>45:excerpts.append(item[:550])
                if len(excerpts)>=3:break
            results.append({"fundstelle":label,"textauszuege":excerpts,"status":"ungepruefter_fundstellenkandidat"})
        return jsonify(status="fundstellen_vorschlag" if results else "keine_fundstellen",celex=celex,
            quelle=CELLAR+celex,fundstellen=results,
            hinweis="Heuristische Abschnittserkennung. Auszüge können Erwägungsgründe oder unvollständige Abschnitte enthalten. Keine verifizierten Pflichten, Fristen oder Grenzwerte; Originalfassung prüfen.")
    except requests.RequestException as exc:
        app.logger.warning("CELLAR Fundstellenabruf %s: %s",celex,type(exc).__name__)
        return jsonify(status="nicht_verfuegbar",hinweis="Dokument derzeit nicht abrufbar."),502


@app.get("/api/anforderungskandidaten")
def anforderungskandidaten():
    """Heuristic, source-linked text candidates; never assert legal applicability."""
    from bs4 import BeautifulSoup
    celex=(request.args.get("celex") or "").strip().upper()
    if not re.fullmatch(r"3(?:19|20)\d{2}[RL]\d{4}", celex):
        return jsonify(error="CELEX-Format nicht unterstützt"),400
    try:
        resp=requests.get(CELLAR+celex,headers={
            "Accept":"application/xhtml+xml", "Accept-Language":"deu",
            "User-Agent":"Regelwerksmonitor-Test/1.1"},timeout=25)
        resp.raise_for_status()
        if len(resp.content)>6_000_000:
            return jsonify(status="zu_gross",hinweis="Antwort zu groß"),413
        ctype=resp.headers.get("Content-Type","").lower()
        if not any(x in ctype for x in ("html","xml")):
            return jsonify(status="format_nicht_unterstuetzt",hinweis="Kein auswertbarer XHTML-Rechtstext"),422
        soup=BeautifulSoup(resp.content,"html.parser")
        for el in soup(["script","style","nav","footer"]):el.decompose()
        lines=[" ".join(t.split()) for t in soup.stripped_strings]
        lines=[t for t in lines if t and len(t)<4000]
        # Exact section headings only. Do not mistake mentions in the preamble for articles.
        headings=[("Anhang IV",r"^Anhang\s+IV$"),("Artikel 11",r"^Artikel\s+11$"),
                  ("Artikel 5",r"^Artikel\s+5$"),("Artikel 10",r"^Artikel\s+10$")]
        candidates=[]
        for section,pattern in headings:
            matches=[i for i,t in enumerate(lines) if re.fullmatch(pattern,t,re.I)]
            if not matches:continue
            # Multiple heading matches may occur; use first and label heuristic.
            start=matches[0]
            collected=[]
            for text in lines[start+1:start+220]:
                if re.fullmatch(r"(?:Artikel\s+\d+[a-z]?|Anhang\s+[IVX]+)",text,re.I):break
                if len(text)>=50:collected.append(text)
                if len(collected)>=65:break
            for text in collected:
                lower=text.lower()
                relevant=any(word in lower for word in (
                    "wärmepump", "kältemittel", "fluoriert", "dichtheits", "gwp", "treibhauspotential",
                    "treibhauspotenzial", "zertifizier", "inverkehrbring", "verbot", "ab dem", "ab 1."))
                if not relevant:continue
                dates=re.findall(r"\b(?:[0-3]?\d[.]\s*(?:Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)\s+20\d{2}|20\d{2})\b",text,re.I)
                gwp=re.findall(r"(?:GWP|Treibhauspotenzial|Treibhauspotential)[^.;:]{0,75}",text,re.I)
                category="Wärmepumpen" if "wärmepump" in lower else ("Kältemittel / F-Gase" if any(x in lower for x in ("kältemittel","fluoriert","gwp")) else "Anlagen / Personal")
                candidates.append({"fundstelle":section,"betroffen":category,
                    "textauszug":text[:850],"datumsnennungen":list(dict.fromkeys(dates))[:6],
                    "gwp_textstellen":list(dict.fromkeys(gwp))[:3],
                    "quelle":CELLAR+celex,"status":"Ungeprüfter Textkandidat"})
                if len(candidates)>=60:break
            if len(candidates)>=60:break
        return jsonify(status="kandidaten" if candidates else "keine_kandidaten",
            celex=celex,quelle=CELLAR+celex,kandidaten=candidates,
            hinweis="Heuristische Textsuche. Datumszahlen können historische Jahresangaben sein; GWP-Textstellen sind keine bestätigten Grenzwerte. Fundstellen und Anwendbarkeit anhand der amtlichen Fassung prüfen.")
    except requests.RequestException as exc:
        app.logger.warning("CELLAR Kandidatenabruf %s: %s",celex,type(exc).__name__)
        return jsonify(status="nicht_verfuegbar",hinweis="CELLAR-Rechtstext derzeit nicht abrufbar."),502


@app.get("/api/anhang-iv-tabellen")
def anhang_iv_tabellen():
    """Extract raw table rows after an Annex IV heading, not legal conclusions."""
    from bs4 import BeautifulSoup
    celex=(request.args.get("celex") or "").strip().upper()
    if not re.fullmatch(r"3(?:19|20)\d{2}[RL]\d{4}",celex):
        return jsonify(error="Ungültiges CELEX-Format"),400
    try:
        resp=requests.get(CELLAR+celex,headers={"Accept":"application/xhtml+xml","Accept-Language":"deu","User-Agent":"Regelwerksmonitor-Test/1.2"},timeout=25)
        resp.raise_for_status()
        if len(resp.content)>6_000_000:return jsonify(status="zu_gross"),413
        soup=BeautifulSoup(resp.content,"html.parser")
        for el in soup(["script","style","nav","footer"]):el.decompose()
        headings=[el for el in soup.find_all(True) if el.name not in ("script","style") and el.get_text(" ",strip=True).lower()=="anhang iv" and len(el.find_all(True))<4]
        if not headings:return jsonify(status="keine_anhang_ueberschrift",zeilen=[],hinweis="Anhang IV konnte im XHTML nicht sicher abgegrenzt werden."),200
        heading=headings[-1]
        rows=[]
        for element in heading.next_elements:
            if getattr(element,"name",None) and element is not heading and element.get_text(" ",strip=True).lower() in ("anhang v","anhang vi") and len(element.find_all(True))<4:break
            if getattr(element,"name",None)!="tr":continue
            cells=element.find_all(["td","th"],recursive=False)
            if len(cells)<2:continue
            texts=[" ".join(c.get_text(" ",strip=True).split())[:650] for c in cells]
            if not any(texts):continue
            rows.append({"spalten":texts,"fundstelle":"Anhang IV","status":"Ungeprüfter Tabellenrohdatensatz"})
            if len(rows)>=100:break
        return jsonify(status="tabellen_rohdaten" if rows else "keine_tabellenzeilen",celex=celex,quelle=CELLAR+celex,zeilen=rows,
          hinweis="Ungeprüfte Tabellenrohwerte aus XHTML. Spaltenüberschriften, zusammengeführte Zellen, Fristen, Ausnahmen und GWP-Grenzen müssen am amtlichen Original geprüft werden.")
    except requests.RequestException as exc:
        app.logger.warning("CELLAR Anhang-IV-Tabellen %s: %s",celex,type(exc).__name__)
        return jsonify(status="nicht_verfuegbar",hinweis="CELLAR momentan nicht abrufbar"),502


# RIS OGD v2.6: read-only search of public Austrian legislation.
RIS_API = "https://data.bka.gv.at/ris/api/v2.6"

@app.get("/api/ris-recherche")
def ris_recherche():
    """Return source-linked candidates, never automatically assert current legal status."""
    q = (request.args.get("q") or "").strip()
    scope = (request.args.get("bereich") or "bund").strip().lower()
    if not (3 <= len(q) <= 100) or any(ord(c) < 32 for c in q):
        return jsonify(error="Bitte einen Suchbegriff mit 3 bis 100 Zeichen eingeben."), 400
    if scope not in ("bund", "land"):
        return jsonify(error="bereich muss bund oder land sein"), 400
    endpoint = "Bundesrecht" if scope == "bund" else "Landesrecht"
    params = {"Applikation": "BrKons" if scope == "bund" else "LrKons", "Titel": q, "DokumenteProSeite": "Ten", "Seitennummer": 1}
    try:
        r = requests.get(RIS_API + "/" + endpoint, params=params,
                         headers={"Accept": "application/json", "User-Agent": "Waermepumpen-Regelwerksmonitor/1.0 (RIS-Quellenrecherche)"},
                         timeout=20)
        r.raise_for_status()
        if len(r.content) > 2_000_000:
            return jsonify(status="zu_gross", hinweis="RIS-Antwort zu groß"), 413
        result = r.json()
    except (requests.RequestException, ValueError) as exc:
        app.logger.warning("RIS Suche fehlgeschlagen: %s", type(exc).__name__)
        return jsonify(status="abruf_fehler", hinweis="RIS derzeit nicht auswertbar. Keine Daten übernommen."), 502
    root = result.get("OgdSearchResult", {}) if isinstance(result, dict) else {}
    docs = root.get("OgdDocumentResults", {}) if isinstance(root, dict) else {}
    refs = docs.get("OgdDocumentReference", []) if isinstance(docs, dict) else []
    if isinstance(refs, dict):
        refs = [refs]
    hits = []
    for item in refs[:10] if isinstance(refs, list) else []:
        if not isinstance(item, dict):
            continue
        meta = item.get("Data", {}).get("Metadaten", {})
        legal = meta.get("Bundesrecht" if scope == "bund" else "Landesrecht", {})
        general = meta.get("Allgemein", {})
        if not isinstance(legal, dict):
            legal = {}
        if not isinstance(general, dict):
            general = {}
        title = legal.get("Kurztitel") or legal.get("Titel") or ""
        url = legal.get("Eli") or general.get("DokumentUrl") or ""
        if not isinstance(title, str) or not title.strip():
            continue
        if not isinstance(url, str) or not url.startswith("https://") or not (url.startswith("https://www.ris.bka.gv.at/") or url.startswith("https://ris.bka.gv.at/") or url.startswith("https://ogd.ris.bka.gv.at/")):
            url = "https://www.ris.bka.gv.at/"
        hits.append({"bezeichnung": title[:400], "kategorie": "Bundesrecht" if scope == "bund" else "Landesrecht",
                     "quelle": url, "metadaten": {"titel_kandidat": title[:400]},
                     "identitaet_bestaetigt": False, "pruefung_erforderlich": True})
    return jsonify(status="ris_quellenvorschlaege", treffer=hits, abgerufen_am=datetime.now(timezone.utc).date().isoformat(),
                   quelle="RIS OGD API v2.6 (Bundeskanzleramt), CC BY 4.0",
                   hinweis="Ungeprüfte RIS-Suchtreffer. Geltende Fassung, Landeszuordnung, Inkrafttreten und technische Anforderungen anhand der amtlichen Quelle prüfen.")


@app.get("/api/ris-anforderungen")
def ris_anforderungen():
    """Evidence-first pilot: inspect paragraph documents, not arbitrary keyword excerpts."""
    from bs4 import BeautifulSoup
    from urllib.parse import urlparse
    import time
    q = (request.args.get("q") or "").strip()
    scope = (request.args.get("bereich") or "bund").strip().lower()
    if not 3 <= len(q) <= 100 or scope not in ("bund", "land"):
        return jsonify(error="Ungültige Suche"), 400
    params = {"Applikation": "BrKons" if scope == "bund" else "LrKons", "Titel": q,
              "DokumenteProSeite": "Ten", "Seitennummer": 1}
    try:
        r = requests.get(RIS_API + ("/Bundesrecht" if scope == "bund" else "/Landesrecht"),
                         params=params, headers={"Accept": "application/json", "User-Agent": "Waermepumpen-Regelwerksmonitor/1.2"}, timeout=20)
        r.raise_for_status()
        if len(r.content) > 2_000_000: return jsonify(error="RIS-Antwort zu groß"), 413
        refs = r.json().get("OgdSearchResult", {}).get("OgdDocumentResults", {}).get("OgdDocumentReference", [])
        if isinstance(refs, dict): refs = [refs]
        candidates, inspected = [], 0
        for ref in refs[:10]:
            meta = ref.get("Data", {}).get("Metadaten", {})
            legal = meta.get("Bundesrecht" if scope == "bund" else "Landesrecht", {})
            title = legal.get("Kurztitel") or legal.get("Titel") or ""
            if not title or q.casefold() not in title.casefold(): continue
            document_id = str(meta.get("Technisch", {}).get("ID") or "")
            # Skip the base norm's P0 heading, and inspect only distinct paragraph documents.
            source = legal.get("Eli") or meta.get("Allgemein", {}).get("DokumentUrl") or ""
            paragraph = re.search(r"/P(\d+[a-z]?)/", source, re.I)
            if not paragraph or paragraph.group(1) == "0": continue
            content = ref.get("Data", {}).get("Dokumentliste", {}).get("ContentReference", {})
            if isinstance(content, list): content = content[0] if content else {}
            urls = content.get("Urls", {}).get("ContentUrl", [])
            if isinstance(urls, dict): urls = [urls]
            html_url = next((u.get("Url") for u in urls if isinstance(u, dict) and str(u.get("DataType", "")).lower() == "html"), None)
            if not isinstance(html_url, str) or not html_url.startswith("https://") or urlparse(html_url).hostname not in ("www.ris.bka.gv.at", "ris.bka.gv.at", "ogd.ris.bka.gv.at"):
                continue
            time.sleep(2)  # RIS rate guidance: at most 0.5 requests per second.
            doc = requests.get(html_url, timeout=20, headers={"User-Agent": "Waermepumpen-Regelwerksmonitor/1.2"})
            doc.raise_for_status()
            if len(doc.content) > 1_500_000: continue
            soup = BeautifulSoup(doc.content, "html.parser")
            for el in soup(["script", "style", "nav", "footer"]): el.decompose()
            inspected += 1
            # Reject headers, cross-references and repeal/transition passages as requirements.
            sentences = re.split(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ§])", " ".join(soup.stripped_strings))
            obligations = ("muss ", "müssen ", "ist sicherzustellen", "sind zu ", "hat zu ", "dürfen nur", "darf nur", "ist verpflichtet", "sind verpflichtet", "ist verboten", "sind verboten")
            exclusions = ("bleiben bis zum inkrafttreten", "aufgehoben", "zuletzt geändert", "bundesgesetzblatt", "verordnung der bundesminister")
            for sentence in sentences:
                text = " ".join(sentence.split())
                lower = text.casefold()
                if not (65 <= len(text) <= 950): continue
                if not any(x in lower for x in obligations) or any(x in lower for x in exclusions): continue
                candidates.append({"fundstelle": "§ " + paragraph.group(1), "textauszug": text,
                                   "quelle": source, "dokument_id": document_id,
                                   "themenbereich": "Manuell zuzuordnen", "betroffene_anlagen": "Anwendungsbereich prüfen",
                                   "fristen_grenzwerte": "Nicht verifiziert", "status": "Ungeprüfter Pflichtsatz-Kandidat"})
                if len(candidates) >= 12: break
            if inspected >= 3 or len(candidates) >= 12: break
        return jsonify(status="kandidaten" if candidates else "keine_kandidaten", kandidaten=candidates,
                       dokumente_geprueft=inspected, vollstaendig=False,
                       hinweis="Pilot: höchstens drei Paragrafendokumente der ersten RIS-Ergebnisse geprüft. Nur sprachlich erkannte Pflichtsätze, keine bestätigten technischen Anforderungen. Nicht als vollständige Rechtsprüfung verwenden.")
    except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
        app.logger.warning("RIS paragraph pilot: %s", type(exc).__name__)
        return jsonify(status="abruf_fehler", hinweis="RIS-Dokumente derzeit nicht auswertbar."), 502

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "10000")))
