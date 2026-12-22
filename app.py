"""Regelwerksmonitor: Test-API und erste EUR-Lex-Quellenrecherche."""
import os
import re
from flask import Flask, jsonify, request
import requests
from bs4 import BeautifulSoup

app = Flask(__name__)
FRONTEND = "https://waermepumpen-monitoring.onrender.com"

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

@app.get("/api/recherche")
def recherche():
    query = (request.args.get("q") or "").strip()
    if len(query) > 100:
        return jsonify(error="Bezeichnung zu lang"), 400
    # Vorerst ausschließlich eindeutig bezeichnete EU-Verordnungen/Richtlinien.
    match = re.fullmatch(r"(?:(?:EU|Verordnung|Richtlinie|VO|RL)[\s()/-]*)?(20\d{2})/(\d{1,4})", query, flags=re.I)
    if not match:
        return jsonify(status="nicht_unterstützt", hinweis="Derzeit nur EU 2024/573 oder EU 2024/1275 im Format EU JJJJ/NNNN. Normen und österreichische Gesetze folgen."), 422
    year, number = match.groups()
    candidates = []
    for kind, category in (("reg", "EU-Verordnung"), ("dir", "EU-Richtlinie")):
        url = f"https://eur-lex.europa.eu/legal-content/DE/TXT/HTML/?uri=CELEX:3{year}{'R' if kind == 'reg' else 'L'}{int(number):04d}"
        try:
            resp = requests.get(url, timeout=12, headers={"User-Agent": "Regelwerksmonitor-Prototyp/1.0", "Accept-Language": "de"})
            resp.raise_for_status()
            app.logger.warning(
                "EUR-Lex Diagnose: HTTP=%s URL=%s CELEX-im-Text=%s",
                resp.status_code,
                resp.url,
                "32024R0573" in resp.text
            )

            soup = BeautifulSoup(resp.text, "html.parser")
            content = soup.get_text(" ", strip=True)
            # Nur dann als Treffer behandeln, wenn CELEX und Typ im Dokument vorkommen.
            celex = f"3{year}{'R' if kind == 'reg' else 'L'}{int(number):04d}"
            if celex not in content and celex not in resp.text:
                continue
            title = soup.title.get_text(" ", strip=True) if soup.title else ""
            candidates.append({"bezeichnung": f"{category} {year}/{int(number)}", "kategorie": category, "quelle": url, "seitentitel": title[:300], "celex": celex})
        except (requests.RequestException, ValueError) as exc:
            app.logger.warning(
                "EUR-Lex-Abruf fehlgeschlagen: %s | %s",
                url,
                str(exc)
            )
            continue
    if not candidates:
        return jsonify(status="nicht_verifiziert", hinweis="Offizielle Quelle derzeit nicht eindeutig abrufbar. Bitte manuell prüfen."), 503
    return jsonify(status="quellen_vorschlag", treffer=candidates, pruefung_erforderlich=True,
                   hinweis="Noch keine automatische Rechtsprüfung. Ausgabe, Anwendungsfristen, Status und Anforderungen müssen vor Übernahme verifiziert werden.")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 10000)))
