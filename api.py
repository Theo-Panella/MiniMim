from datetime import datetime, timezone

from flask import Flask, jsonify, request
from pydantic import BaseModel, ValidationError

#====================================================================================
# Modelo do corpo da requisicao.
# O Minimim envia {"log": "<linha>"}; os demais campos sao opcionais.
class LogRecebido(BaseModel):
    batch: dict
#====================================================================================


app = Flask(__name__)


#====================================================================================
# Recepcao dos logs
# O Flask nao injeta o corpo pelo type hint: e preciso ler e validar na mao.
@app.post("/")
def receber_log():
    corpo = request.get_json(silent=False)
    if not isinstance(corpo, dict):
        return jsonify({"status": "erro", "detalhe": "corpo deve ser um objeto JSON"}), 400

    try:
        entrada = LogRecebido.model_validate(corpo)
    except ValidationError as erro:
        detalhe = erro.errors(include_url=False, include_context=False)
        return jsonify({"status": "erro", "detalhe": detalhe}), 400

    momento = datetime.now(timezone.utc).isoformat()
    linha = f"{momento} {entrada}"

    print(f"Log recebido: {linha}")

    return jsonify({"status": "ok", "recebido_em": momento}) 
#====================================================================================


#====================================================================================
# Token falso: o MiniMim pede um token antes de enviar, como no LogRelay.
# Aqui qualquer usuario e senha servem e o token nao e conferido.
@app.post("/token")
def emitir_token():
    return jsonify({"access_token": "token-de-teste", "token_type": "bearer", "expires_in": 3600})
#====================================================================================


#====================================================================================
# Healthcheck simples
@app.get("/")
def healthcheck():
    return jsonify({"status": "online", "servico": "Centralizador de Logs"})
#====================================================================================


if __name__ == "__main__":
    # A porta 8000 e a que o MiniMim usa em envio_para_API.
    app.run(host="127.0.0.1", port=8000, debug=True)
