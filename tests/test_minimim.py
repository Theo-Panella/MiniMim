import hashlib
import hmac
import json
import os

import requests


class RespostaFalsa:
    def __init__(self, status_code=200):
        self.status_code = status_code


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

def test_envio_assina_payload_com_timestamp(mm, monkeypatch):
    capturado = {}

    def post(url, json, headers, timeout):
        capturado.update(url=url, json=json, headers=headers)
        return RespostaFalsa(200)

    monkeypatch.setattr(mm.session, "post", post)
    lote = {1: ["GET /a", "apache", "qualquer_get"]}
    assert mm.envio_para_API(lote) is True

    ts = capturado["headers"]["TimeStamp"]
    corpo = json.dumps({"batch": lote}).encode() + ts.encode()
    esperado = hmac.new(b"chave-de-teste", corpo, hashlib.sha256).hexdigest()
    assert capturado["headers"]["Signature"] == esperado


def test_envio_salva_lote_quando_api_cai(mm, monkeypatch):
    def post(*a, **k):
        raise requests.exceptions.ConnectionError("fora do ar")

    monkeypatch.setattr(mm.session, "post", post)
    mm.batch_de_logs.update({1: ["GET /a", "apache", "qualquer_get"]})
    mm.envio_para_API(mm.batch_de_logs)
    assert os.path.exists(mm.apifile_path + mm.api_SS)


def test_envio_salva_lote_quando_api_responde_erro(mm, monkeypatch):
    monkeypatch.setattr(mm.session, "post", lambda *a, **k: RespostaFalsa(500))
    mm.batch_de_logs.update({1: ["GET /a", "apache", "qualquer_get"]})
    mm.envio_para_API(mm.batch_de_logs)
    assert os.path.exists(mm.apifile_path + mm.api_SS)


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
