import hashlib
import hmac
import json
import os

import requests


class RespostaFalsa:
    def __init__(self, status_code=200, corpo=None, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._corpo = corpo or {}

    def json(self):
        return self._corpo

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"status {self.status_code}")


TOKEN_RECUSADO = RespostaFalsa(401, {"detail": "Token inválido ou expirado"}, {"WWW-Authenticate": "Bearer"})


class LogRelayFalso:
    """Substitui session.post: responde /token com tokens numerados e o envio com `respostas`."""

    def __init__(self, *respostas, token_status=200):
        self.respostas = list(respostas)
        self.token_status = token_status
        self.chamadas = []
        self.tokens_emitidos = 0

    def __call__(self, url, **kwargs):
        self.chamadas.append((url, kwargs))
        if url.endswith("/token"):
            if self.token_status != 200:
                return RespostaFalsa(self.token_status)
            self.tokens_emitidos += 1
            return RespostaFalsa(200, {"access_token": f"token-{self.tokens_emitidos}"})
        return self.respostas.pop(0) if self.respostas else RespostaFalsa(200)

    @property
    def envios(self):
        return [kw for url, kw in self.chamadas if not url.endswith("/token")]


# --- classificacao (pre_filtro) -------------------------------------------

def test_pre_filtro_usa_a_regra_mais_especifica(mm):
    mm.pre_filtro(['1.1.1.1 "GET /x" 500 -'], mm.regras, "apache")
    assert mm.qtd == 1
    assert mm.batch_de_logs[0][2] == "erro_500"  # chave = qtd antes do incremento


def test_pre_filtro_descarta_linha_sem_match(mm):
    mm.pre_filtro(["POST /x 200"], mm.regras, "apache")
    assert mm.qtd == 0
    assert mm.batch_de_logs == {}


def test_pre_filtro_ignora_servico_desconhecido(mm):
    mm.pre_filtro(["GET /x"], mm.regras, "nginx")
    assert mm.qtd == 0


def test_pre_filtro_fecha_lote_por_tamanho(mm, monkeypatch):
    enviados = []
    monkeypatch.setattr(mm, "TAMANHO_DO_LOTE", 3)
    monkeypatch.setattr(mm, "envio_para_API", lambda b: enviados.append(dict(b)))
    mm.pre_filtro([f"GET /{i}" for i in range(3)], mm.regras, "apache")
    assert len(enviados) == 1 and len(enviados[0]) == 3
    assert mm.qtd == 0 and mm.batch_de_logs == {}


# --- leitura incremental e indice -----------------------------------------

def test_popula_indice_le_so_linhas_completas(mm, tmp_path, monkeypatch):
    monkeypatch.setattr(mm, "TAMANHO_DO_LOTE", 1000)
    pasta = tmp_path / "apache"
    pasta.mkdir()
    log = pasta / "access.log"
    log.write_bytes(b"GET /a\nGET /b\nGET /incompleta")

    mm.popula_indice(str(log))
    assert mm.qtd == 2

    inode = str(os.stat(log).st_ino)
    assert mm.relacao_pos_file[inode] == len(b"GET /a\nGET /b\n")

    with open(log, "ab") as f:
        f.write(b" fim\n")
    mm.popula_indice(str(log))
    assert mm.qtd == 3


def test_popula_indice_reinicia_se_arquivo_encolher(mm, tmp_path, monkeypatch):
    monkeypatch.setattr(mm, "TAMANHO_DO_LOTE", 1000)
    pasta = tmp_path / "apache"
    pasta.mkdir()
    log = pasta / "access.log"
    log.write_bytes(b"GET /a\nGET /b\n")
    mm.popula_indice(str(log))

    log.write_bytes(b"GET /z\n")  # rotacao: arquivo menor que o ponteiro
    mm.popula_indice(str(log))
    assert mm.qtd == 3


# --- estado em disco -------------------------------------------------------

def test_escreve_ponteiro_grava_json_e_nao_deixa_temporarios(mm):
    mm.escreve_ponteiro({"123": 42})
    with open(mm.arquivo_de_estado) as f:
        assert json.load(f) == {"123": 42}
    assert os.listdir(mm.diretorio_de_estado) == ["filestate.json"]


def test_salvar_logs_nao_duplica_a_mesma_batch(mm):
    mm.batch_de_logs.update({1: ["GET /a", "apache", "qualquer_get"]})
    mm.salvar_logs(mm.apifile_path, mm.api_SS)
    mm.salvar_logs(mm.apifile_path, mm.api_SS)
    with open(mm.apifile_path + mm.api_SS) as f:
        assert len(json.load(f)) == 1


# --- envio e assinatura ----------------------------------------------------

def test_envio_pede_token_e_assina_os_bytes_enviados(mm, monkeypatch):
    api = LogRelayFalso()
    monkeypatch.setattr(mm.session, "post", api)
    lote = {1: ["GET /a", "apache", "qualquer_get"]}

    assert mm.envio_para_API(lote) is True

    url_token, kw_token = api.chamadas[0]
    assert url_token == "http://api.invalida.test/logs/token"
    assert kw_token["auth"] == ("agente", "senha-de-teste")

    envio = api.envios[0]
    headers = envio["headers"]
    assert headers["Authorization"] == "Bearer token-1"
    assert envio["data"] == json.dumps({"batch": lote}).encode()
    esperado = hmac.new(b"chave-de-teste", envio["data"] + headers["TimeStamp"].encode(), hashlib.sha256).hexdigest()
    assert headers["Signature"] == esperado


def test_envio_reaproveita_o_token(mm, monkeypatch):
    api = LogRelayFalso()
    monkeypatch.setattr(mm.session, "post", api)

    mm.envio_para_API({1: ["GET /a", "apache", "qualquer_get"]})
    mm.envio_para_API({1: ["GET /b", "apache", "qualquer_get"]})

    assert api.tokens_emitidos == 1
    assert [e["headers"]["Authorization"] for e in api.envios] == ["Bearer token-1"] * 2


def test_envio_renova_token_recusado_e_reenvia(mm, monkeypatch):
    api = LogRelayFalso(TOKEN_RECUSADO, RespostaFalsa(200))
    monkeypatch.setattr(mm.session, "post", api)

    assert mm.envio_para_API({1: ["GET /a", "apache", "qualquer_get"]}) is True
    assert [e["headers"]["Authorization"] for e in api.envios] == ["Bearer token-1", "Bearer token-2"]
    assert not os.path.exists(mm.apifile_path + mm.api_SS)


def test_envio_nao_renova_token_em_erro_de_hmac(mm, monkeypatch):
    api = LogRelayFalso(RespostaFalsa(401, {"detail": "Assinatura HMAC inválida"}))
    monkeypatch.setattr(mm.session, "post", api)
    mm.batch_de_logs.update({1: ["GET /a", "apache", "qualquer_get"]})

    mm.envio_para_API(mm.batch_de_logs)

    assert api.tokens_emitidos == 1 and len(api.envios) == 1
    assert os.path.exists(mm.apifile_path + mm.api_SS)


def test_envio_salva_lote_quando_senha_e_recusada(mm, monkeypatch):
    api = LogRelayFalso(token_status=401)
    monkeypatch.setattr(mm.session, "post", api)
    mm.batch_de_logs.update({1: ["GET /a", "apache", "qualquer_get"]})

    mm.envio_para_API(mm.batch_de_logs)

    assert api.envios == []
    assert os.path.exists(mm.apifile_path + mm.api_SS)


def test_envio_salva_lote_quando_api_cai(mm, monkeypatch):
    def post(*a, **k):
        raise requests.exceptions.ConnectionError("fora do ar")

    monkeypatch.setattr(mm.session, "post", post)
    mm.batch_de_logs.update({1: ["GET /a", "apache", "qualquer_get"]})
    mm.envio_para_API(mm.batch_de_logs)
    assert os.path.exists(mm.apifile_path + mm.api_SS)


def test_envio_salva_lote_quando_api_responde_erro(mm, monkeypatch):
    monkeypatch.setattr(mm.session, "post", LogRelayFalso(RespostaFalsa(500)))
    mm.batch_de_logs.update({1: ["GET /a", "apache", "qualquer_get"]})
    mm.envio_para_API(mm.batch_de_logs)
    assert os.path.exists(mm.apifile_path + mm.api_SS)


def test_reenvio_de_pendentes_usa_token(mm, monkeypatch):
    import minicli

    pendentes = [{"1": ["GET /a", "apache", "qualquer_get"]}, {"1": ["GET /b", "apache", "qualquer_get"]}]
    with open(mm.apifile_path + mm.api_SS, "w") as f:
        json.dump(pendentes, f)
    api = LogRelayFalso()
    monkeypatch.setattr(requests.Session, "post", lambda self, url, **kw: api(url, **kw))

    minicli.envia_lotes_pendentes(mm.apifile_path, mm.api_SS)

    assert api.tokens_emitidos == 1
    assert [json.loads(e["data"])["batch"] for e in api.envios] == pendentes
    with open(mm.apifile_path + mm.api_SS) as f:
        assert json.load(f) == []


# --- despacho --------------------------------------------------------------

def test_envia_sobrando_respeita_o_intervalo(mm, monkeypatch):
    enviados = []
    monkeypatch.setattr(mm, "envio_para_API", lambda b: enviados.append(1))
    mm.pre_filtro(["GET /a"], mm.regras, "apache")

    mm.envia_sobrando()  # intervalo ainda nao venceu
    assert enviados == []

    monkeypatch.setattr(mm, "ultimo_envio", mm.time.monotonic() - 10)
    mm.envia_sobrando()
    assert enviados == [1] and mm.qtd == 0

# --- ponteiro confirmado ---------------------------------------------------

def _log(tmp_path, conteudo, servico="apache"):
    pasta = tmp_path / servico
    pasta.mkdir()
    log = pasta / "access.log"
    log.write_bytes(conteudo)
    return log


def _ponteiro_em_disco(mm):
    if not os.path.exists(mm.arquivo_de_estado):
        return None
    with open(mm.arquivo_de_estado) as f:
        return list(json.load(f).values())


def test_ponteiro_so_cobre_as_linhas_ja_enviadas(mm, tmp_path, monkeypatch):
    gravados = []
    monkeypatch.setattr(mm, "TAMANHO_DO_LOTE", 2)
    monkeypatch.setattr(mm, "envio_para_API", lambda b: gravados.append(_ponteiro_em_disco(mm)))
    log = _log(tmp_path, b"GET /a\nPOST /x\nGET /b\nGET /c\r\nGET /d\nGET /e\n")

    mm.popula_indice(str(log))

    fim_b = len(b"GET /a\nPOST /x\nGET /b\n")
    fim_d = fim_b + len(b"GET /c\r\nGET /d\n")
    assert gravados == [None, [fim_b]]
    assert _ponteiro_em_disco(mm) == [fim_d]  # GET /e ainda esta no lote

    mm.finaliza_envio()
    assert _ponteiro_em_disco(mm) == [os.path.getsize(log)]


def test_ponteiro_nao_avanca_se_o_lote_nao_for_salvo(mm, tmp_path, monkeypatch):
    def falha(b):
        raise OSError("disco cheio")

    monkeypatch.setattr(mm, "envio_para_API", falha)
    mm.popula_indice(str(_log(tmp_path, b"GET /a\n")))
    mm.finaliza_envio()
    assert _ponteiro_em_disco(mm) is None and mm.qtd == 1


def test_ponteiro_ignora_servico_sem_regras(mm, tmp_path):
    mm.popula_indice(str(_log(tmp_path, b"GET /a\n", servico="nginx")))
    mm.finaliza_envio()
    assert _ponteiro_em_disco(mm) is None
