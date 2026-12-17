import os
from dotenv import load_dotenv
import re
import time
import json
import logging
import requests
import yaml
import threading
import portalocker
import tempfile
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers.polling import PollingObserver as Observer
from cliente_logrelay import ClienteLogRelay, CredenciaisRecusadas
#from watchdog.observers import Observer

load_dotenv()

VARIAVEIS_DE_AMBIENTE = [os.getenv('CONFIGURATION_FILE'), os.getenv('LOG_PATH'),
                         os.getenv('STATE_DIR'), os.getenv('API_URL'), os.getenv('STATE_FILE'),
                         os.getenv('API_KEY'), os.getenv('API_FILE_PATH'),
                         os.getenv('API_USER'), os.getenv('API_PASSWORD')]

# Checar variaveis de ambiente
if not all(VARIAVEIS_DE_AMBIENTE):
    print("Erro ao iniciar MiniMim, configure o ambiente usando minicli -t")
    raise SystemExit()

caminho_de_configuracao = os.getenv('CONFIGURATION_FILE')
log_path                = os.getenv('LOG_PATH').split(',')
diretorio_de_estado     = os.getenv('STATE_DIR')
arquivo_de_estado       = os.getenv('STATE_FILE')
log_from_logging        = logging.getLogger(__name__)
url                     = os.getenv('API_URL')
apifile_path            = os.getenv('API_FILE_PATH', 'Configuration_Files/')
api_SS                  = os.getenv('API_SS_FILE', 'API_SS.json')
qtd                     = 0
batch_de_logs           = {}
ultimo_envio            = time.monotonic()
lock                    = threading.Lock()
session                 = requests.Session()
cliente                 = ClienteLogRelay(url, os.getenv("API_KEY"), os.getenv("API_USER"),
                                          os.getenv("API_PASSWORD"), session=session)

# Fecha o lote por tamanho; o que sobrar sai por tempo no --observe.
TAMANHO_DO_LOTE = 1000
INTERVALO_DE_ENVIO = 1.0

# Abre o arquivo de configuracao e compila os padroes para melhor desempenho.
# Tem mais processamento na primeira rodagem por compilar todas as regras de uma vez.
with portalocker.Lock(caminho_de_configuracao, mode='rb', timeout=1) as arquivo_de_configuracao_puro:
    configuracao = yaml.safe_load(arquivo_de_configuracao_puro)

# O indice de leitura e estado local: pode nao existir na primeira execucao.
try:
    if os.path.exists(arquivo_de_estado):
        with open(arquivo_de_estado, 'r') as arquivo_json:
            relacao_pos_file = json.load(arquivo_json)
    else:
        relacao_pos_file = {}
except Exception as e:
    print(f"Arquivo de estado corrompido, reiniciando o indice do zero. Error={e}")
    relacao_pos_file = {}

# relacao_pos_file diz ate onde o arquivo foi LIDO; so o ponteiro confirmado vai
# para o disco, e ele cobre apenas linhas entregues a API ou salvas para reenvio.
ponteiro_confirmado = dict(relacao_pos_file)
posicoes_do_lote = {}  # inode -> fim da ultima linha processada e ainda nao confirmada

regras = {
    servico: sorted(
        [
            {
                "id": id_padrao,
                "padrao": re.compile(regra["padrao"]),
                "extracao": re.compile(regra["extracao"]) if "extracao" in regra else None,
                "especificidade": regra.get("especificidade", 0),
            }
            for id_padrao, regra in padroes.items()
        ],
        key=lambda r: -r["especificidade"],
    )
    for servico, padroes in configuracao.items()
}


def cria_observer():
    event_handler = MyEventHandler()
    observer = Observer()

    for each in log_path:
        observer.schedule(event_handler, each, recursive=False)

    observer.start()

    print("Observando...")
    try:
        while True:
            time.sleep(0.5)
            envia_sobrando()
    except KeyboardInterrupt:
        observer.stop()
    finally:
        print("\nObservador Morto")
        observer.join()


class MyEventHandler(FileSystemEventHandler):
    def __init__(self):
        # Posicao da ultima leitura: na primeira vez faz a ingestao inicial
        # e depois continua a partir de onde parou.
        self._pos = 0

    def on_any_event(self, event: FileSystemEvent) -> None:
        try:
            if (event.event_type == "modified" and not event.is_directory) or (event.event_type == "created" and not event.is_directory):
                popula_indice(event.src_path)
        except Exception as error:
            print(f"Error: {error}")
            return

def popula_indice(evento):
    try:
        inode_number = str(os.stat(evento).st_ino)
        if inode_number not in relacao_pos_file or os.path.getsize(evento) < relacao_pos_file[inode_number]:
            relacao_pos_file[inode_number] = 0
            ler_arquivo(evento)
        else:
            ler_arquivo(evento)
    except Exception as error:
        print(f"Error:{error}")
        return

def ler_arquivo(evento):
    try:
        with portalocker.Lock(evento, mode="rb",timeout=1 ) as file:
            inode_number = str(os.stat(evento).st_ino)
            pos_inicial = relacao_pos_file[inode_number]
            file.seek(pos_inicial)
            conteudo = file.read()

            ultima_quebra = conteudo.rfind(b"\n")
            if ultima_quebra == -1 and pos_inicial != 0:
                # ainda nao ha nenhuma linha completa, espera o proximo evento
                return

            completo = conteudo[:ultima_quebra + 1]

            # Guarda a posicao em bytes onde cada linha termina: e ate ali que o
            # ponteiro pode avancar quando o lote que a contem for entregue.
            novas_linhas, fins, fim = [], [], pos_inicial
            for linha_bruta in completo.splitlines(keepends=True):
                fim += len(linha_bruta)
                novas_linhas.append(linha_bruta.decode("utf-8", errors="replace"))
                fins.append(fim)

            with lock:
                relacao_pos_file[inode_number] = pos_inicial + len(completo)
            servico_do_evento = os.path.basename(os.path.dirname(evento))
            pre_filtro(novas_linhas, regras, servico_do_evento, inode_number, fins)

    except Exception:
        log_from_logging.exception("falha no pre_filtro, servico=%s", os.path.basename(os.path.dirname(evento)))

# Funções Auxiliares de escrita
def escreve_ponteiro(relacao_pos_file):
    arquivo_temp = None
    try:
        # Grava num arquivo temporario no mesmo diretorio e troca com os.replace,
        # que e atomico: nunca deixa o arquivo de indice pela metade.
        with tempfile.NamedTemporaryFile('w', dir=diretorio_de_estado, delete=False) as f_temp:
            arquivo_temp = f_temp
            json.dump(relacao_pos_file,f_temp)
            f_temp.flush()
            os.fsync(f_temp.fileno())

        os.replace(f_temp.name, arquivo_de_estado)
    except BaseException:
        if os.path.exists(arquivo_temp.name):
            os.remove(arquivo_temp.name)
        print("Dependencias apagadas, devido erro de escrita ao arquivo de estado")
        raise 


def soma_mais_um(zera: bool):
    """ Soma sequencial de linhas lidas """
    global qtd
    if zera:
        qtd = 0
    else:
        qtd+=1

def update_batch(ultimas_linhas, servico_do_evento, regra, campos):
    """ Adiciona as informações a batch de logs """
    global batch_de_logs
    batch_de_logs.update({qtd: [ultimas_linhas, servico_do_evento, regra, campos]})

def clear_batch():
    """ Limpa a batch de logs a nivel global """
    global batch_de_logs
    batch_de_logs.clear()

def despacha_lote():
    """ Envia o que estiver acumulado e reinicia o contador e o relogio """
    global ultimo_envio
    ultimo_envio = time.monotonic()
    try:
        if qtd:
            envio_para_API(batch_de_logs)
            clear_batch()
            soma_mais_um(True)

        # So chega aqui se o lote foi entregue ou salvo (uma falha levanta antes).
        if posicoes_do_lote:
            ponteiro_confirmado.update(posicoes_do_lote)
            escreve_ponteiro(ponteiro_confirmado)
            posicoes_do_lote.clear()

    except Exception as e:
        print(f"Depacha_lote, Error={e}")

def envia_sobrando():
    """ Despacha o lote incompleto quando o intervalo vence; chamado pelo observer """
    with lock:
        if (qtd or posicoes_do_lote) and time.monotonic() - ultimo_envio >= INTERVALO_DE_ENVIO:
            despacha_lote()

def finaliza_envio():
    """ Despacha o resto sem esperar o intervalo; usado no fim da carga inicial """
    with lock:
        despacha_lote()

def pre_filtro(ultimas_linhas, regras, servico_do_evento, inode=None, fins=None):
    """Classifica cada linha nova lida do log; o primeiro match (mais especifico) vence."""
    try:
        with lock:
            regras_do_servico = regras.get(servico_do_evento)
            if regras_do_servico is None:
                return

            if len(ultimas_linhas) >= 1:
                for indice, cada_linha in enumerate(ultimas_linhas):
                    linha = cada_linha.strip()
                    for regra in regras_do_servico:
                        if regra["padrao"].search(linha):
                            campos = {}
                            if regra["extracao"]:
                                m = regra["extracao"].match(linha)
                                if m:
                                    # Grupo opcional que nao casou vem como None
                                    campos = {k: v for k, v in m.groupdict().items() if v is not None}
                                else:
                                    log_from_logging.warning("regra %s filtrou mas nao extraiu: %s", regra["id"], linha)
                            update_batch(linha, servico_do_evento, regra["id"], campos)
                            soma_mais_um(False)
                            break
                    # Linha processada, com ou sem match: entra na proxima confirmacao.
                    if inode is not None:
                        posicoes_do_lote[inode] = fins[indice]
                    if qtd >= TAMANHO_DO_LOTE:
                        despacha_lote()

    except Exception:
        log_from_logging.exception("falha no pre_filtro, servico=%s", servico_do_evento)

def salvar_logs(apifile_path,api_SS):
    """Acrescenta a batch atual ao arquivo de lotes pendentes, sem duplicar a mesma batch."""
    caminho_completo = apifile_path + api_SS

    # JSON so aceita chaves string: normaliza a batch pelo mesmo caminho antes de comparar,
    # senao as chaves inteiras nunca batem com o que foi lido do disco.
    batch_normalizada = json.loads(json.dumps(batch_de_logs))

    if os.path.exists(caminho_completo):
        try:
            with portalocker.Lock(caminho_completo, mode='rb', timeout=1) as apifile_SS:
                lotes_salvos = json.load(apifile_SS)
        except json.JSONDecodeError:
            lotes_salvos = []
        if not isinstance(lotes_salvos, list):
            # Formato antigo (um unico lote salvo como dict): descarta e comeca a lista do zero.
            lotes_salvos = []
    else:
        lotes_salvos = []

    if batch_normalizada in lotes_salvos:
        print("batch ja cadastrada")
        return

    lotes_salvos.append(batch_normalizada)

    with tempfile.NamedTemporaryFile(mode="w", dir=apifile_path, delete=False) as f_temp:
        json.dump(lotes_salvos, f_temp)
        f_temp.flush()
        os.fsync(f_temp.fileno())
    os.replace(f_temp.name, caminho_completo)

    print("=="*40)
    print("Os logs filtrados foram salvos e estão arquivados")
    print("rode [minicli -sta] para enviar para api quando estiver online")

def envio_para_API(batch_de_logs):
    """Envia o log classificado para o centralizador (token JWT + HMAC, ver cliente_logrelay)."""
    try:
        response = cliente.envia(batch_de_logs)
        if response.status_code == 200:
            return True
        else:
            print(f"Falha ao enviar, Status code: {response.status_code}")
            salvar_logs(apifile_path,api_SS)

    except CredenciaisRecusadas:
        print("O LogRelay recusou API_USER/API_PASSWORD, rode minicli -ac")
        salvar_logs(apifile_path,api_SS)

    except requests.exceptions.ConnectionError as error:
        print(f"API fora do ar, error={error}")
        salvar_logs(apifile_path,api_SS)

    except requests.exceptions.RequestException as error:
        print(f"API fora do ar, error={error}")
        salvar_logs(apifile_path,api_SS)
        
if __name__ == "__main__":
    cria_observer()
