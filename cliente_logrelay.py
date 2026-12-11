"""Cliente do LogRelay.

Cada lote vai com dois comprovantes:
- Authorization: Bearer <JWT>, obtido em POST /token com usuario e senha (Basic).
  O token e reaproveitado entre os lotes e renovado quando o LogRelay o recusa.
- TimeStamp + Signature: HMAC-SHA256 de (corpo + TimeStamp) com a API_KEY.
"""
import hashlib
import hmac
import json
from datetime import datetime, timezone

import requests


class CredenciaisRecusadas(requests.exceptions.RequestException):
    """O LogRelay recusou o usuario ou a senha em POST /token."""


class ClienteLogRelay:
    def __init__(self, url, secret_key, usuario, senha, session=None, timeout=5):
        self.url = url
        self.url_token = url.rstrip("/") + "/token"
        self.secret_key = secret_key.encode("utf-8")
        self.usuario = usuario
        self.senha = senha
        self.session = session or requests.Session()
        self.timeout = timeout
        self.token = None

    def novo_token(self):
        resposta = self.session.post(self.url_token, auth=(self.usuario, self.senha), timeout=self.timeout)
        if resposta.status_code == 401:
            raise CredenciaisRecusadas("usuario ou senha recusados pelo LogRelay", response=resposta)
        resposta.raise_for_status()
        return resposta.json()["access_token"]

    def envia(self, batch):
        """Envia um lote e devolve a resposta do LogRelay."""
        # Serializa uma vez so: a assinatura vale para os bytes exatos enviados
        corpo = json.dumps({"batch": batch}).encode("utf-8")

        for tentativa in range(2):
            if self.token is None:
                self.token = self.novo_token()

            time_stamp = datetime.now(timezone.utc).isoformat()
            assinatura = hmac.new(self.secret_key, corpo + time_stamp.encode("utf-8"), hashlib.sha256).hexdigest()
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.token}",
                "TimeStamp": time_stamp,
                "Signature": assinatura,
            }
            resposta = self.session.post(self.url, data=corpo, headers=headers, timeout=self.timeout)

            # O LogRelay so manda "WWW-Authenticate: Bearer" quando o problema e o token
            # (vencido ou revogado); erro de HMAC nao se resolve com token novo.
            if tentativa == 0 and resposta.status_code == 401 and resposta.headers.get("WWW-Authenticate") == "Bearer":
                self.token = None
                continue
            return resposta
