from flask import Blueprint, request, jsonify

bp = Blueprint("ai", __name__)

@bp.route("/analyze", methods=["POST"])
def analyze():
    data = request.json
    symptoms = data.get("symptoms", [])
    if "fever" in symptoms and "cough" in symptoms:
        return jsonify({"specialization":"Pulmonology","advice":"Consult a chest specialist"})
    elif "chest pain" in symptoms:
        return jsonify({"specialization":"Cardiology","advice":"Consult a cardiologist"})
    else:
        return jsonify({"specialization":"General","advice":"Consult a general physician"})
