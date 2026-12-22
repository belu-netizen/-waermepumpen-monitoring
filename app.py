import os
from flask import Flask, jsonify, request

app = Flask(__name__)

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
            "error": "JSON-D
