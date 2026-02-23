import os, logging
from flask import Flask, request, jsonify
from dotenv import load_dotenv
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - [%(name)s] - %(message)s',
    handlers=[
        logging.FileHandler("legalbot_diagnostic.log", mode='a', encoding='utf-8'),
        logging.StreamHandler()
    ]
)

from rag_engine import RAGEngine

logger = logging.getLogger(__name__)

_rag_engine_instance = None

def get_rag_engine():
    global _rag_engine_instance
    if _rag_engine_instance is None:
        logger.info("Inicializando RAG Engine...")
        _rag_engine_instance = RAGEngine()
        logger.info("RAG Engine inicializado")
    return _rag_engine_instance

app = Flask(__name__)

RAPIDAPI_PROXY_SECRET = os.getenv("RAPIDAPI_PROXY_SECRET")

@app.before_request
def validate_rapidapi():
    if request.path == '/health':
        return
    if RAPIDAPI_PROXY_SECRET:
        incoming = request.headers.get("X-RapidAPI-Proxy-Secret")
        if incoming != RAPIDAPI_PROXY_SECRET:
            return jsonify({"error": "Acceso no autorizado"}), 403

@app.route('/health')
def health():
    return jsonify({"status": "ok", "service": "legalbot"}), 200

@app.route('/api/v1/consultar-reglamento', methods=['POST'])
def consultar_reglamento():
    data = request.json
    if not data or not data.get('mensaje'):
        return jsonify({"error": "El campo 'mensaje' es requerido"}), 400

    msg = data.get('mensaje')
    history = data.get('historial', [])
    filtro = data.get('reglamento', 'todos')

    engine = get_rag_engine()
    res = engine.get_response(msg, history, filtro_usuario=filtro)

    if "error" in res:
        return jsonify(res), 500

    return jsonify({
        "respuesta": res["respuesta"],
        "referencias": res.get("referencias", []),
        "agente": res.get("agent_used", "GENERAL")
    })

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', 5000)), debug=False)
