"""Prepara o ambiente antes de importar MiniMim.

MiniMim le variaveis de ambiente e o filter.yaml ao ser importado (e da
SystemExit se faltar algo), entao o ambiente de teste precisa existir antes do
primeiro `import MiniMim`.
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

_BASE = Path(tempfile.mkdtemp(prefix="minimim_test_"))
(_BASE / "state").mkdir()
(_BASE / "logs" / "apache").mkdir(parents=True)

_FILTER = _BASE / "filter.yaml"
_FILTER.write_text(
    "apache:\n"
    "  erro_500:\n"
    "    padrao: ' 500 '\n"
    "    especificidade: 10\n"
    "  qualquer_get:\n"
    "    padrao: 'GET'\n"
    "    especificidade: 1\n",
    encoding="utf-8",
)

os.environ.update({
    "CONFIGURATION_FILE": str(_FILTER),
    "LOG_PATH": str(_BASE / "logs" / "apache"),
    "STATE_DIR": str(_BASE / "state"),
    "STATE_FILE": str(_BASE / "state" / "filestate.json"),
    "API_URL": "http://api.invalida.test/logs",
    "API_KEY": "chave-de-teste",
    "API_USER": "agente",
    "API_PASSWORD": "senha-de-teste",
    "API_FILE_PATH": str(_BASE / "state") + os.sep,
    "API_SS_FILE": "API_SS.json",
})

import MiniMim  # noqa: E402


@pytest.fixture
def mm(tmp_path, monkeypatch):
    """MiniMim com estado global zerado e diretorios isolados por teste."""
    estado = tmp_path / "state"
    estado.mkdir()
    monkeypatch.setattr(MiniMim, "diretorio_de_estado", str(estado))
    monkeypatch.setattr(MiniMim, "arquivo_de_estado", str(estado / "filestate.json"))
    monkeypatch.setattr(MiniMim, "apifile_path", str(estado) + os.sep)
    monkeypatch.setattr(MiniMim, "relacao_pos_file", {})
    monkeypatch.setattr(MiniMim, "ponteiro_confirmado", {})
    monkeypatch.setattr(MiniMim, "posicoes_do_lote", {})
    monkeypatch.setattr(MiniMim, "batch_de_logs", {})
    monkeypatch.setattr(MiniMim, "qtd", 0)
    monkeypatch.setattr(MiniMim.cliente, "token", None)
    return MiniMim
