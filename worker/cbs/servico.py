"""Loop do worker: fila do banco -> download do storage -> processar() -> gravar resultado -> apuração.

Fala com o Supabase só pela API (PostgREST + Storage) com a chave secret (service_role), que fica
SÓ na VPS (variável de ambiente, nunca no portal nem no git). O pdf e o texto ficam só na memória.

Uso (a partir da pasta worker/):
    python -m cbs.servico rodar                 # loop contínuo (fila + cópia de segurança + restaurações)
    python -m cbs.servico fechar 2027-01        # fechamento mensal (na VPS: cron dia 1º 06:00)
    python -m cbs.servico eliminar              # retenção: apaga o que venceu (na VPS: cron diário 03:00)
    python -m cbs.servico verificar             # alerta se algum worker ficou 10 min sem sinal (cron 5 min)
    python -m cbs.servico cobrar                # lembrete do envio do mês ao associado / alerta ao admin
    python -m cbs.servico copiar                # cópia de segurança do que ainda não foi copiado
    python -m cbs.servico restaurar <doc_id>    # traz o pdf de volta da cópia para o storage

Variáveis: SUPABASE_URL, SUPABASE_SECRET_KEY, CBS_WORKER_NOME (opcional),
           CLAMAV_HOST/CLAMAV_PORT (produção) ou CBS_MODO=demo (antivírus só reconhece EICAR),
           CBS_RETENCAO_ANOS (5), CBS_RETENCAO_REJEITADO_DIAS (90), CBS_ALERTA_MINUTOS (10);
           cópia no SharePoint e avisos por e-mail: ver cbs/graph.py (ausentes = desligados);
           AVISOS_COBRANCA (e-mails do admin de notas que recebem quem não enviou; padrão AVISOS_DESTINO),
           CBS_DOMINIO (link do portal nos e-mails).
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from .calculo import INICIO_COBRANCA, NotaApurada, Parametros, Perfil, apurar
from .graph import avisos_do_ambiente, copia_do_ambiente
from .processamento import processar, reconferir

log = logging.getLogger("cbs.worker")
MAX_TENTATIVAS = 3
VERSAO_REGRAS = "v1"


# --------------------------------------------------------------------------- antivírus

class ClamAV:
    """clamd por socket TCP (comando INSTREAM). Indisponível -> exceção -> documento volta para a fila."""

    def __init__(self, host: str, port: int = 3310, timeout: float = 30):
        self.host, self.port, self.timeout = host, port, timeout

    def escanear(self, conteudo: bytes) -> str | None:
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
            s.sendall(b"zINSTREAM\0")
            for i in range(0, len(conteudo), 65536):
                bloco = conteudo[i:i + 65536]
                s.sendall(struct.pack(">I", len(bloco)) + bloco)
            s.sendall(struct.pack(">I", 0))
            resp = b""
            while not resp.endswith(b"\0"):
                parte = s.recv(4096)
                if not parte:
                    break
                resp += parte
        texto = resp.rstrip(b"\0").decode("utf-8", "replace")
        if texto.endswith("OK"):
            return None
        if "FOUND" in texto:
            return texto.split(":", 1)[-1].replace("FOUND", "").strip() or "ameaça"
        raise RuntimeError(f"resposta inesperada do clamd: {texto[:80]}")


class AntivirusDemo:
    """SÓ PARA DEMO LOCAL: reconhece apenas a assinatura de teste EICAR. Produção usa ClamAV."""

    def escanear(self, conteudo: bytes) -> str | None:
        return "Eicar-Test-Signature" if b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in conteudo else None


def antivirus_do_ambiente():
    if os.environ.get("CLAMAV_HOST"):
        return ClamAV(os.environ["CLAMAV_HOST"], int(os.environ.get("CLAMAV_PORT", "3310")))
    if os.environ.get("CBS_MODO") == "demo":
        log.warning("MODO DEMO: antivírus simulado (só EICAR). Não usar com notas reais.")
        return AntivirusDemo()
    raise SystemExit("defina CLAMAV_HOST (produção) ou CBS_MODO=demo")


# --------------------------------------------------------------------------- cliente Supabase (stdlib)

def tipo_do_caminho(caminho: str) -> str:
    return "application/xml" if caminho.lower().endswith(".xml") else "application/pdf"

class Supabase:
    def __init__(self, url: str, chave: str, timeout: float = 30):
        self.url, self.timeout = url.rstrip("/"), timeout
        self._h = {"apikey": chave, "Authorization": f"Bearer {chave}"}

    def _req(self, metodo: str, caminho: str, corpo=None, cru=False, binario: bytes | None = None,
             extra: dict | None = None):
        dados = None if corpo is None else json.dumps(corpo, default=str).encode()
        h = dict(self._h)
        if dados is not None:
            h["Content-Type"] = "application/json"
        if binario is not None:
            dados, h["Content-Type"] = binario, tipo_do_caminho(caminho)
        h.update(extra or {})
        req = urllib.request.Request(self.url + caminho, data=dados, method=metodo, headers=h)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            conteudo = r.read()
        if cru:
            return conteudo
        return json.loads(conteudo, parse_float=Decimal) if conteudo else None

    def rpc(self, funcao: str, **args):
        return self._req("POST", f"/rest/v1/rpc/{funcao}", args)

    def select(self, tabela: str, **filtros):
        q = urllib.parse.urlencode(filtros, safe="(),.:*")
        return self._req("GET", f"/rest/v1/{tabela}?{q}")

    def baixar(self, bucket: str, caminho: str) -> bytes:
        return self._req("GET", f"/storage/v1/object/authenticated/{bucket}/{urllib.parse.quote(caminho)}", cru=True)

    def subir(self, bucket: str, caminho: str, conteudo: bytes) -> None:
        self._req("POST", f"/storage/v1/object/{bucket}/{urllib.parse.quote(caminho)}", cru=True,
                  binario=conteudo, extra={"x-upsert": "true"})

    def remover(self, bucket: str, caminho: str) -> None:
        self._req("DELETE", f"/storage/v1/object/{bucket}", {"prefixes": [caminho]})


# --------------------------------------------------------------------------- retenção

def prazo_eliminacao(status: str, competencia: date | None, hoje: date | None = None) -> date:
    """Prazo padrão (a confirmar pelo DPO): 5 anos contados do fim do ano da competência.
    Rejeitado (não entra em nada): 90 dias. Sem competência (revisão sem dados): conta do ano do envio."""
    hoje = hoje or date.today()
    if status == "rejeitado":
        return hoje + timedelta(days=int(os.environ.get("CBS_RETENCAO_REJEITADO_DIAS", "90")))
    ano = (competencia or hoje).year
    return date(ano + int(os.environ.get("CBS_RETENCAO_ANOS", "5")), 12, 31)


# --------------------------------------------------------------------------- regras

def _parametros(sb: Supabase, cache: dict, competencia: date) -> Parametros:
    if competencia not in cache:
        dados = sb.rpc("worker_parametros", p_competencia=competencia.isoformat())
        cache[competencia] = Parametros.do_banco(competencia, dados or {},
                                                 os.environ.get("CBS_ARREDONDAMENTO", "half_up"))
    return cache[competencia]


def _perfil(sb: Supabase, user_id: str) -> tuple[str | None, Perfil]:
    linhas = sb.select("perfis", user_id=f"eq.{user_id}", select="cpf,redutor_art127,nanoempreendedor")
    if not linhas:
        raise RuntimeError("perfil não encontrado")
    p = linhas[0]
    return p["cpf"], Perfil(bool(p["redutor_art127"]), bool(p["nanoempreendedor"]))


def recalcular_apuracao(sb: Supabase, user_id: str, competencia: date, fechar: bool, cache: dict) -> dict | None:
    """Recalcula a apuração do mês do usuário. Só notas ok/divergente entram; revisão fica de fora."""
    comp = competencia.replace(day=1)
    _, perfil = _perfil(sb, user_id)
    linhas = sb.select("notas", user_id=f"eq.{user_id}", competencia=f"eq.{comp.isoformat()}",
                       status_conferencia="in.(ok,divergente)",
                       select="id,chave_acesso,numero,data_emissao,competencia,base_calculo_cbs,"
                              "valor_cbs_destacado,valor_cbs_esperado,status_conferencia")
    notas = [NotaApurada(
        nota_id=l["id"], chave_acesso=l["chave_acesso"], numero=l["numero"],
        data_emissao=date.fromisoformat(l["data_emissao"]), competencia=date.fromisoformat(l["competencia"]),
        base_calculo_cbs=Decimal(str(l["base_calculo_cbs"])), valor_cbs_destacado=Decimal(str(l["valor_cbs_destacado"])),
        valor_cbs_esperado=None if l["valor_cbs_esperado"] is None else Decimal(str(l["valor_cbs_esperado"])),
        status_conferencia=l["status_conferencia"]) for l in linhas]

    atual = sb.select("apuracoes", user_id=f"eq.{user_id}", competencia=f"eq.{comp.isoformat()}",
                      select="status,memoria_hash", order="versao.desc", limit="1")
    p = _parametros(sb, cache, comp)
    gerado = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    ap = apurar(comp, notas, p, perfil, VERSAO_REGRAS, gerado)
    if atual and atual[0]["status"] in ("fechada", "conferida", "paga"):
        # hash sem o carimbo de tempo: só reabre se o conteúdo mudou de verdade
        if _hash_sem_data(ap) == _hash_memoria_salva(sb, user_id, comp):
            return None
    if not notas and not atual:
        return None
    r = sb.rpc("worker_gravar_apuracao", p_user_id=user_id, p_competencia=comp.isoformat(), p_qtd=ap["qtd_notas"],
               p_total_destacado=str(ap["total_cbs_destacado"]), p_total_esperado=str(ap["total_cbs_esperado"]),
               p_memoria=ap["memoria_calculo"], p_hash=ap["memoria_hash"], p_fechar=fechar)
    return r[0] if r else None


def _hash_sem_data(ap: dict) -> str:
    import hashlib
    m = dict(ap["memoria_calculo"]); m.pop("gerado_em", None)
    return hashlib.sha256(json.dumps(m, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def _hash_memoria_salva(sb: Supabase, user_id: str, comp: date) -> str | None:
    l = sb.select("apuracoes", user_id=f"eq.{user_id}", competencia=f"eq.{comp.isoformat()}",
                  select="memoria_calculo", order="versao.desc", limit="1")
    if not l or not l[0]["memoria_calculo"]:
        return None
    return _hash_sem_data({"memoria_calculo": l[0]["memoria_calculo"]})


# --------------------------------------------------------------------------- um ciclo

def _gravar(sb: Supabase, doc_id: str, status: str, motivo, nota) -> None:
    comp = date.fromisoformat(nota["competencia"]) if nota and nota.get("competencia") else None
    sb.rpc("worker_gravar_resultado", p_documento_id=doc_id, p_status=status, p_motivo=motivo,
           p_nota=nota, p_eliminar_em=prazo_eliminacao(status, comp).isoformat())


def _copiar(sb: Supabase, copia, d: dict, conteudo: bytes) -> bool:
    try:
        ext = d["caminho_storage"].rsplit(".", 1)[-1] if "." in d["caminho_storage"] else "pdf"
        ref = copia.enviar(f"{d['user_id']}/{d['id']}.{ext}", conteudo)
        sb.rpc("worker_registrar_copia", p_documento_id=d["id"], p_ref=ref)
        return True
    except Exception as exc:  # noqa: BLE001 — a cópia é refeita depois pelo ciclo de pendentes
        log.error("cópia de segurança do documento %s falhou: %s", d["id"], type(exc).__name__)
        return False


def processar_um(sb: Supabase, av, nome: str, cache: dict, copia=None) -> bool:
    docs = sb.rpc("worker_pegar_documento", p_worker=nome)
    if not docs:
        return False
    d = docs[0]
    doc_id, tent = d["id"], int(d["tentativas"])
    try:
        cpf, perfil = _perfil(sb, d["user_id"])
        corrigida = sb.select("notas", documento_id=f"eq.{doc_id}", corrigida_manualmente="eq.true", select="*")
        if corrigida and cpf:
            # correção manual do advogado: confere de novo a partir dos campos, sem reler o pdf
            r = reconferir(corrigida[0], cpf_usuario=cpf, perfil=perfil,
                           parametros_de=lambda c: _parametros(sb, cache, c))
            _gravar(sb, doc_id, r.status, r.motivo, r.nota)
            log.info("documento %s (corrigido) -> %s", doc_id, r.status)
            if r.nota and r.nota.get("competencia") and date.fromisoformat(r.nota["competencia"]) >= INICIO_COBRANCA:
                recalcular_apuracao(sb, d["user_id"], date.fromisoformat(r.nota["competencia"]), False, cache)
            return True
        try:
            conteudo = sb.baixar("notas", d["caminho_storage"])
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404) and tent < 10:
                # o registro chega antes do arquivo (upload em andamento): devolve para a fila
                sb.rpc("worker_gravar_resultado", p_documento_id=doc_id, p_status="pendente",
                       p_motivo="aguardando o arquivo", p_nota=None, p_eliminar_em=None)
                time.sleep(1)
                return True
            raise
        if not cpf:
            res_status, motivo, nota = "rejeitado", "cadastre seu CPF no perfil antes de enviar notas", None
        else:
            r = processar(conteudo, cpf_usuario=cpf, perfil=perfil, antivirus=av,
                          parametros_de=lambda c: _parametros(sb, cache, c), sha256_informado=d["sha256"])
            res_status, motivo, nota = r.status, r.motivo, r.nota
            if r.infectado:
                log.warning("documento %s bloqueado pelo antivírus: arquivo apagado do storage", doc_id)
                sb.remover("notas", d["caminho_storage"])
                sb.rpc("worker_marcar_arquivo_removido", p_documento_id=doc_id, p_motivo="antivirus")
        _gravar(sb, doc_id, res_status, motivo, nota)
        log.info("documento %s -> %s", doc_id, res_status)
        if copia and res_status in ("processado", "revisao"):
            _copiar(sb, copia, d, conteudo)
        del conteudo
        if nota and nota.get("competencia") and date.fromisoformat(nota["competencia"]) >= INICIO_COBRANCA:
            recalcular_apuracao(sb, d["user_id"], date.fromisoformat(nota["competencia"]), False, cache)
    except Exception as exc:  # noqa: BLE001 — qualquer falha: retentativa e, na 3ª, rejeita
        final = tent >= MAX_TENTATIVAS
        log.error("documento %s falhou (tentativa %s): %s", doc_id, tent, type(exc).__name__)
        sb.rpc("worker_gravar_resultado", p_documento_id=doc_id,
               p_status="rejeitado" if final else "pendente",
               p_motivo="falha no processamento; tente reenviar" if final else None,
               p_nota=None, p_eliminar_em=None)
    return True


# --------------------------------------------------------------------------- cópia e restauração

def copiar_pendentes(sb: Supabase, copia, limite: int = 5) -> int:
    """Copia para o SharePoint o que passou pelo antivírus e ainda não tem cópia (ex.: SharePoint fora do ar
    na hora do processamento, ou documentos de antes da cópia ser ligada)."""
    feitos = 0
    for d in sb.rpc("worker_pendentes_copia", p_limite=limite) or []:
        try:
            conteudo = sb.baixar("notas", d["caminho_storage"])
        except urllib.error.HTTPError as exc:
            log.error("documento %s sem arquivo no storage para copiar (%s)", d["id"], exc.code)
            continue
        feitos += _copiar(sb, copia, d, conteudo)
    return feitos


def restaurar_pendentes(sb: Supabase, copia, limite: int = 5) -> int:
    """Traz de volta da cópia os arquivos que sumiram do storage (pedido feito pela Edge Function ou à mão).
    O sha256 é conferido com o registrado no envio antes de devolver o arquivo."""
    import hashlib
    feitos = 0
    for d in sb.rpc("worker_pegar_restauracoes", p_limite=limite) or []:
        ok = False
        try:
            conteudo = copia.baixar(d["copia_externa_ref"])
            if hashlib.sha256(conteudo).hexdigest() != d["sha256"]:
                log.error("restauração do documento %s: cópia com sha256 diferente; não restaurado", d["id"])
            else:
                sb.subir("notas", d["caminho_storage"], conteudo)
                ok = True
                feitos += 1
                log.info("documento %s restaurado da cópia de segurança", d["id"])
        except Exception as exc:  # noqa: BLE001
            log.error("restauração do documento %s falhou: %s", d["id"], type(exc).__name__)
        sb.rpc("worker_concluir_restauracao", p_documento_id=d["id"], p_ok=ok)
    return feitos


def rodar(intervalo: float = 2.0) -> None:
    sb = Supabase(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
    av = antivirus_do_ambiente()
    copia = copia_do_ambiente()
    nome = os.environ.get("CBS_WORKER_NOME", socket.gethostname())
    log.info("worker %s iniciado (cópia de segurança %s)", nome, "LIGADA" if copia else "desligada")
    cache: dict = {}
    proxima_manutencao = 0.0
    while True:
        try:
            trabalhou = processar_um(sb, av, nome, cache, copia)
            if not trabalhou and copia and time.monotonic() >= proxima_manutencao:
                restaurar_pendentes(sb, copia)
                copiar_pendentes(sb, copia)
                proxima_manutencao = time.monotonic() + 30
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            # Supabase fora do ar/reiniciando: não derruba o worker; o alerta vem da falta de sinal de vida
            log.error("Supabase indisponível: %s", type(exc).__name__)
            trabalhou = False
            time.sleep(min(30, intervalo * 5))
        if not trabalhou:
            cache.clear()
            time.sleep(intervalo)


def fechar(competencia: str) -> None:
    sb = Supabase(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
    comp = date.fromisoformat(competencia + "-01" if len(competencia) == 7 else competencia).replace(day=1)
    usuarios = {l["user_id"] for l in sb.select("notas", competencia=f"eq.{comp.isoformat()}", select="user_id")}
    cache: dict = {}
    for u in sorted(usuarios):
        r = recalcular_apuracao(sb, u, comp, True, cache)
        log.info("apuração %s de %s: %s", comp.isoformat(), u[:8], "fechada" if r else "sem mudança")


def eliminar(hoje: date | None = None, sb: Supabase | None = None, copia=None) -> int:
    """Retenção: apaga do storage, da cópia externa e do banco o que passou do prazo. A auditoria guarda só ids.
    Se a cópia externa estiver configurada mas falhar, o documento NÃO é apagado (tenta de novo amanhã)."""
    sb = sb or Supabase(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
    copia = copia if copia is not None else copia_do_ambiente()
    hoje = hoje or date.today()
    total = 0
    while True:
        lote = sb.rpc("worker_vencidos", p_hoje=hoje.isoformat(), p_limite=100) or []
        if not lote:
            break
        apagados_no_lote = 0
        for d in lote:
            try:
                if d.get("copia_externa_ref"):
                    if not copia:
                        log.error("documento %s tem cópia externa, mas o SharePoint não está configurado", d["id"])
                        continue
                    copia.eliminar(d["copia_externa_ref"])
                sb.remover("notas", d["caminho_storage"])
                sb.rpc("worker_eliminar_documento", p_documento_id=d["id"])
                apagados_no_lote += 1
            except Exception as exc:  # noqa: BLE001
                log.error("eliminação do documento %s falhou: %s", d["id"], type(exc).__name__)
        total += apagados_no_lote
        if apagados_no_lote == 0:
            break
    log.info("retenção: %s documento(s) eliminado(s)", total)
    return total


def verificar(agora: datetime | None = None, sb: Supabase | None = None, avisos=None,
              estado: Path | None = None) -> list[str]:
    """Alerta (e-mail da TI) se algum worker passou do limite sem sinal de vida. No máximo 1 alerta por hora."""
    sb = sb or Supabase(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
    agora = agora or datetime.now(timezone.utc)
    limite = timedelta(minutes=int(os.environ.get("CBS_ALERTA_MINUTOS", "10")))
    sinais = sb.rpc("worker_sinais_vida") or []
    parados = [s["worker"] for s in sinais
               if agora - datetime.fromisoformat(s["ultimo_sinal"].replace("Z", "+00:00")) > limite]
    if not sinais:
        parados = ["(nenhum worker registrou sinal de vida)"]
    if not parados:
        return []
    msg = (f"Worker(s) sem sinal de vida há mais de {int(limite.total_seconds() // 60)} min: "
           f"{', '.join(parados)}. As notas enviadas ficam na fila até o worker voltar.")
    log.error(msg)
    estado = estado or Path(os.environ.get("CBS_ESTADO_ALERTA", Path.home() / ".cbs_ultimo_alerta"))
    try:
        ultimo = float(estado.read_text())
    except (OSError, ValueError):
        ultimo = 0.0
    avisos = avisos if avisos is not None else avisos_do_ambiente()
    if avisos and agora.timestamp() - ultimo >= 3600:
        avisos.enviar("[Apuração CBS] worker parado", msg)
        estado.write_text(str(agora.timestamp()))
    return parados


# --------------------------------------------------------------------------- envio do mês: lembrete e cobrança

MESES = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
         "outubro", "novembro", "dezembro")
ASSINATURA = "\n\nMensagem automática do portal Apuração CBS. Não responda este e-mail."


def _brl(v) -> str:
    s = f"{Decimal(str(v)):,.2f}"
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


def _dm(d: date) -> str:
    return d.strftime("%d/%m")


def _link_portal() -> str:
    dom = os.environ.get("CBS_DOMINIO")
    return f"\nPortal: https://{dom}" if dom else ""


def _competencia(mes: date) -> date:
    """A nota enviada no mês M é de competência M-1 (serviços de dezembro, envio e pagamento em janeiro)."""
    return (mes.replace(day=1) - timedelta(days=1)).replace(day=1)


def _mes_ano(d: date) -> str:
    return f"{MESES[d.month - 1]}/{d.year}"


def texto_lembrete(nome: str | None, valor, mes: date, abre: date, fecha: date) -> str:
    partes = [f"Olá{', ' + nome if nome else ''}.",
              f"O envio da nota fiscal de competência {_mes_ano(_competencia(mes))} (serviços de "
              f"{MESES[_competencia(mes).month - 1]}) vai de {_dm(abre)} até o fim do dia {_dm(fecha)} "
              f"(1º e 2º dias úteis de {MESES[mes.month - 1]})."]
    if valor is not None:
        partes.append(f"Valor da nota a emitir: {_brl(valor)}.")
    else:
        partes.append("O valor desta nota AINDA NÃO FOI INFORMADO. Entre no portal e clique em "
                      "\"Solicitar revisão do valor\"; o Departamento Pessoal responde em até 1 dia útil.")
    partes.append("Envie o PDF ou o XML da NFS-e pelo portal." + _link_portal())
    return "\n\n".join(partes) + ASSINATURA


def texto_cobranca(nome: str | None, valor, mes: date, fecha: date) -> str:
    comp = _competencia(mes)
    partes = [f"Olá{', ' + nome if nome else ''}.",
              f"O prazo para enviar a nota fiscal de competência {_mes_ano(comp)} terminou em {_dm(fecha)} e ainda "
              "não recebemos a sua nota.",
              "Envie a nota o quanto antes pelo portal: o envio continua aceito, mas fica marcado como fora do prazo."]
    if valor is not None:
        partes.append(f"Valor da nota a emitir: {_brl(valor)}.")
    else:
        partes.append("O valor desta nota ainda não foi informado: clique em \"Solicitar revisão do valor\" no portal; "
                      "o Departamento Pessoal responde em até 1 dia útil.")
    partes.append("Se você já enviou, desconsidere esta mensagem." + _link_portal())
    return "\n\n".join(partes) + ASSINATURA


def _cobrar_atrasados(sb: Supabase, avisos, linhas: list, mes: date, fecha: date) -> int:
    n = 0
    for l in linhas:
        if l["situacao"] != "atrasado" or l.get("cobranca_enviada") or not l.get("email"):
            continue
        try:
            avisos.enviar(f"[Apuração CBS] Nota de competência {_mes_ano(_competencia(mes))} não recebida",
                          texto_cobranca(l.get("nome"), l.get("valor"), mes, fecha), para=[l["email"]])
        except Exception as exc:  # noqa: BLE001 — tenta de novo na próxima hora
            log.error("cobrança de %s não enviada: %s", str(l["user_id"])[:8], type(exc).__name__)
            continue
        sb.rpc("worker_registrar_aviso", p_mes=mes.isoformat(), p_tipo="cobranca", p_user_id=l["user_id"])
        n += 1
    return n


def cobrar(hoje: date | None = None, sb: Supabase | None = None, avisos=None) -> dict:
    """Roda de hora em hora (agendador). Tudo é idempotente pelo banco (cada aviso sai uma vez só):
      * no período de envio (1º ao 2º dia útil): lembrete a cada associado que ainda não enviou;
      * vencido o prazo: e-mail de cobrança a cada associado que não enviou e
        UM e-mail ao Departamento Pessoal com quem não enviou (e quem está sem valor);
      * a qualquer hora: pedidos de revisão do valor ainda não avisados vão para o admin."""
    from zoneinfo import ZoneInfo
    sb = sb or Supabase(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
    avisos = avisos if avisos is not None else avisos_do_ambiente()
    hoje = hoje or datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    feito = {"lembretes": 0, "cobrancas": 0, "alerta_admin": False, "solicitacoes": 0}
    if not avisos:
        log.warning("e-mail de avisos não configurado: lembretes e cobrança do envio do mês desligados")
        return feito
    admins = [e.strip() for e in os.environ.get("AVISOS_COBRANCA", "").split(",") if e.strip()] or None
    mes = hoje.replace(day=1)
    linhas = sb.rpc("worker_envios_do_mes", p_mes=mes.isoformat()) or []
    if linhas:
        abre, fecha = date.fromisoformat(str(linhas[0]["abre"])), date.fromisoformat(str(linhas[0]["fecha"]))
        if abre <= hoje <= fecha:
            for l in linhas:
                if l["situacao"] != "no_prazo" or l["lembrete_enviado"] or not l.get("email"):
                    continue
                try:
                    avisos.enviar(f"[Apuração CBS] Nota de competência {_mes_ano(_competencia(mes))}: envio até {_dm(fecha)}",
                                  texto_lembrete(l.get("nome"), l.get("valor"), mes, abre, fecha), para=[l["email"]])
                except Exception as exc:  # noqa: BLE001 — tenta de novo na próxima hora
                    log.error("lembrete de %s não enviado: %s", str(l["user_id"])[:8], type(exc).__name__)
                    continue
                sb.rpc("worker_registrar_aviso", p_mes=mes.isoformat(), p_tipo="lembrete", p_user_id=l["user_id"])
                feito["lembretes"] += 1
        elif hoje > fecha:
            feito["cobrancas"] = _cobrar_atrasados(sb, avisos, linhas, mes, fecha)
        if hoje > fecha and not linhas[0]["alerta_enviado"]:
            faltam = [l for l in linhas if l["situacao"] == "atrasado"]
            sem_valor = [l for l in linhas if l.get("valor") is None]
            if faltam or sem_valor:
                txt = [f"Prazo de envio das notas de competência {_mes_ano(_competencia(mes))} venceu em {_dm(fecha)}."]
                if faltam:
                    txt.append(f"{len(faltam)} associado(s) ainda NÃO enviaram a nota:\n" + "\n".join(
                        f"  - {l.get('nome') or 'sem nome'}: "
                        + (_brl(l['valor']) if l.get("valor") is not None else "valor não informado") for l in faltam))
                if sem_valor:
                    txt.append(f"{len(sem_valor)} associado(s) estão SEM valor informado para o mês:\n"
                               + "\n".join(f"  - {l.get('nome') or 'sem nome'}" for l in sem_valor))
                txt.append("Detalhes na tela \"Envios do mês\" do portal." + _link_portal())
                avisos.enviar(f"[Apuração CBS] Notas de competência {_mes_ano(_competencia(mes))} não enviadas no prazo",
                              "\n\n".join(txt) + ASSINATURA, para=admins)
                feito["alerta_admin"] = True
            sb.rpc("worker_registrar_aviso", p_mes=mes.isoformat(), p_tipo="alerta_admin", p_user_id=None)

    pedidos = sb.rpc("worker_solicitacoes_pendentes") or []
    if pedidos:
        def mes_de(p):
            d = date.fromisoformat(str(p["mes"])[:10])
            return f"nota de competência {_mes_ano(_competencia(d))} (envio em {_mes_ano(d)})"
        avisos.enviar("[Apuração CBS] Pedido de revisão do valor da nota",
                      "Associado(s) pediram a revisão (ou o cadastro) do valor da nota do mês:\n\n"
                      + "\n".join(f"  - {p.get('nome') or 'sem nome'}: {mes_de(p)}" for p in pedidos)
                      + "\n\nO associado foi informado de que a resposta sai em até 1 dia útil. Informe o valor na "
                        "tela \"Envios do mês\" do portal." + _link_portal() + ASSINATURA,
                      para=admins)
        sb.rpc("worker_marcar_solicitacoes_avisadas", p_ids=[p["id"] for p in pedidos])
        feito["solicitacoes"] = len(pedidos)
    return feito


def _cli_supabase_e_copia():
    sb = Supabase(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SECRET_KEY"])
    copia = copia_do_ambiente()
    if not copia:
        raise SystemExit("cópia de segurança não configurada (ver cbs/graph.py)")
    return sb, copia


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cmd = sys.argv[1] if len(sys.argv) >= 2 else ""
    if cmd == "rodar":
        rodar()
    elif cmd == "fechar" and len(sys.argv) == 3:
        fechar(sys.argv[2])
    elif cmd == "eliminar":
        eliminar()
    elif cmd == "verificar":
        sys.exit(1 if verificar() else 0)
    elif cmd == "cobrar":
        log.info("envio do mês: %s", cobrar())
    elif cmd == "copiar":
        sb_, copia_ = _cli_supabase_e_copia()
        while copiar_pendentes(sb_, copia_, limite=50):
            pass
    elif cmd == "restaurar" and len(sys.argv) == 3:
        sb_, copia_ = _cli_supabase_e_copia()
        if not sb_.rpc("worker_solicitar_restauracao", p_documento_id=sys.argv[2]):
            raise SystemExit("documento sem cópia de segurança (ou arquivo removido pelo antivírus)")
        restaurar_pendentes(sb_, copia_, limite=100)
    else:
        print(__doc__)
        sys.exit(2)
