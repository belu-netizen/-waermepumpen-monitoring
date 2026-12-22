import os
from flask import Flask, jsonify, request

app = Flask(__name__)

@app.after_request
def add_cors_headers(response):
    response.headers["Access-Control-Allow-Origin"] = (
        "https://waermepumpen-monitoring.onrender.com"
    )
    response.headers["Vary"] = "Origin"
    return response


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "online",
        "application": "Wärmepumpen-Regelwerksmonitor Österreich",
        "message": "Backend funktioniert"
    })


@app.route("/api/test", methods=["GET", "POST"])
def test():
    if request.method == "GET":
        return jsonify({
            "status": "bereit",
            "message": "Test-Schnittstelle erreichbar"
        })

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({
            "error": "JSON-Daten erwartet"
        }), 400

    if data.get("test") is not True:
        return jsonify({
            "error": "Nur Testdaten erlaubt"
        }), 403

    return jsonify({
        "status": "erfolgreich",
        "message": "Testdaten empfangen"
    })


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
