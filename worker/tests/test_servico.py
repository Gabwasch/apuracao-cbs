"""Testes do loop do worker e do Graph sem rede (Supabase e SharePoint falsos)."""
import hashlib
import json
import sys
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "worker"))
sys.path.insert(0, str(RAIZ / "tools"))

from cbs import servico  # noqa: E402
from cbs.calculo import Parametros, Perfil  # noqa: E402
from cbs.graph import CopiaSharePoint, Graph  # noqa: E402
from cbs.processamento import reconferir  # noqa: E402
from gerar_pdfs_sinteticos import NotaFicticia, gerar_cpf, pdf_danfse  # noqa: E402
import random  # noqa: E402

CPF = gerar_cpf(random.Random(1))
COMP = date(2027, 1, 1)
P = Parametros(COMP, Decimal("0.088"), Decimal("0.30"), frozenset({"000001"}))
PERFIL = Perfil(redutor_art127=True, nanoempreendedor=False)
PARAMS = {"aliquota": Decimal("0.088"), "redutor_advocacia": Decimal("0.30"), "classificacoes": ["000001"]}


# --------------------------------------------------------------------------- fakes

class SupabaseFalso:
    def __init__(self, docs=(), notas=(), arquivos=None):
        self.fila = list(docs)
        self.notas = list(notas)
        self.arquivos = dict(arquivos or {})
        self.chamadas: list[tuple] = []
        self.vencidos: list[dict] = []
        self.pendentes_copia: list[dict] = []
        self.restauracoes: list[dict] = []
        self.sinais: list[dict] = []

    def rpc(self, f, **a):
        self.chamadas.append((f, a))
        if f == "worker_pegar_documento":
            return [self.fila.pop(0)] if self.fila else []
        if f == "worker_parametros":
            return PARAMS
        if f == "worker_vencidos":
            vivos = [d for d in self.vencidos if not any(c == ("worker_eliminar_documento", {"p_documento_id": d["id"]})
                                                         for c in self.chamadas)]
            return vivos[: a["p_limite"]]
        if f == "worker_pendentes_copia":
            return self.pendentes_copia
        if f == "worker_pegar_restauracoes":
            r, self.restauracoes = self.restauracoes, []
            return r
        if f == "worker_sinais_vida":
            return self.sinais
        if f == "worker_gravar_apuracao":
            return [{"apuracao_id": "ap1", "reaberta": False}]
        return None

    def select(self, tabela, **f):
        if tabela == "perfis":
            return [{"cpf": CPF, "redutor_art127": True, "nanoempreendedor": False}]
        if tabela == "notas" and "documento_id" in f:
            doc = f["documento_id"][3:]
            return [n for n in self.notas if n["documento_id"] == doc and n.get("corrigida_manualmente")]
        if tabela == "notas" and "competencia" in f:      # notas do mês para a apuração
            return [{"id": "n1", "chave_acesso": n["chave_acesso"], "numero": n["numero"],
                     "data_emissao": n["data_emissao"], "competencia": n["competencia"],
                     "base_calculo_cbs": n["base_calculo_cbs"], "valor_cbs_destacado": n["valor_cbs_destacado"],
                     "valor_cbs_esperado": Decimal("61.60"), "status_conferencia": "ok"} for n in self.notas]
        return []

    def baixar(self, bucket, caminho):
        if caminho not in self.arquivos:
            raise urllib.error.HTTPError("u", 404, "nf", {}, None)
        return self.arquivos[caminho]

    def subir(self, bucket, caminho, conteudo):
        self.chamadas.append(("subir", {"caminho": caminho}))
        self.arquivos[caminho] = conteudo

    def remover(self, bucket, caminho):
        self.chamadas.append(("remover", {"caminho": caminho}))
        self.arquivos.pop(caminho, None)

    def nomes(self):
        return [c[0] for c in self.chamadas]

    def args(self, nome):
        return [a for f, a in self.chamadas if f == nome]


class CopiaFalsa:
    def __init__(self, falhar=False):
        self.itens: dict[str, bytes] = {}
        self.eliminados: list[str] = []
        self.falhar = falhar

    def enviar(self, caminho, conteudo):
        if self.falhar:
            raise OSError("sharepoint fora")
        self.itens["item-" + caminho] = conteudo
        return "item-" + caminho

    def baixar(self, ref):
        return self.itens[ref]

    def eliminar(self, ref):
        self.eliminados.append(ref)
        self.itens.pop(ref, None)


class AV:
    def escanear(self, c):
        return "Eicar-Test-Signature" if b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in c else None


def _doc(pdf: bytes, i=1, status="processando"):
    return {"id": f"d{i}", "user_id": "u1", "caminho_storage": f"u1/d{i}.pdf", "tentativas": 1,
            "sha256": hashlib.sha256(pdf).hexdigest(), "status": status}


# --------------------------------------------------------------------------- reconferir (correção manual)

def _nota_corrigida(**mudar):
    boa = NotaFicticia(CPF, 7).chave_acesso()
    n = {"documento_id": "d1", "corrigida_manualmente": True, "chave_acesso": boa, "numero": "7",
         "data_emissao": "2027-01-10", "competencia": "2027-01-01", "municipio_ibge": "4314902",
         "valor_servico": Decimal("1000.00"), "base_calculo_cbs": Decimal("1000.00"),
         "aliquota_cbs_destacada": Decimal("0.088"), "valor_cbs_destacado": Decimal("61.60"),
         "class_tributaria": "000001"}
    n.update(mudar)
    return n


def test_reconferir_nota_corrigida_ok():
    r = reconferir(_nota_corrigida(), cpf_usuario=CPF, perfil=PERFIL, parametros_de=lambda c: P)
    assert r.status == "processado" and r.nota["status_conferencia"] == "ok"
    assert r.nota["valor_cbs_esperado"] == "61.60"


def test_reconferir_chave_ainda_invalida_continua_em_revisao():
    boa = NotaFicticia(CPF, 7).chave_acesso()
    r = reconferir(_nota_corrigida(chave_acesso=boa[:-1] + str((int(boa[-1]) + 1) % 10)),
                   cpf_usuario=CPF, perfil=PERFIL, parametros_de=lambda c: P)
    assert r.status == "revisao" and "dígito verificador" in r.motivo
    assert r.nota["status_conferencia"] == "revisao"


def test_reconferir_campo_vazio_e_outro_prestador():
    r = reconferir(_nota_corrigida(valor_cbs_destacado=None), cpf_usuario=CPF, perfil=PERFIL,
                   parametros_de=lambda c: P)
    assert r.status == "revisao" and "valor_cbs_destacado" in r.motivo
    outro = NotaFicticia(gerar_cpf(random.Random(2)), 7).chave_acesso()
    r = reconferir(_nota_corrigida(chave_acesso=outro), cpf_usuario=CPF, perfil=PERFIL, parametros_de=lambda c: P)
    assert r.status == "rejeitado"


def test_worker_nao_rele_o_pdf_de_nota_corrigida():
    sb = SupabaseFalso(docs=[_doc(b"x")], notas=[_nota_corrigida()])   # sem arquivo no storage
    assert servico.processar_um(sb, AV(), "w", {}) is True
    (g,) = sb.args("worker_gravar_resultado")
    assert g["p_status"] == "processado" and g["p_nota"]["status_conferencia"] == "ok"
    assert g["p_eliminar_em"] == "2032-12-31"
    assert "worker_gravar_apuracao" in sb.nomes()


# --------------------------------------------------------------------------- processamento normal

def test_processa_grava_prazo_e_copia_no_sharepoint():
    pdf = pdf_danfse(NotaFicticia(CPF, 3))
    sb = SupabaseFalso(docs=[_doc(pdf)], arquivos={"u1/d1.pdf": pdf})
    copia = CopiaFalsa()
    servico.processar_um(sb, AV(), "w", {}, copia)
    (g,) = sb.args("worker_gravar_resultado")
    assert g["p_status"] == "processado" and g["p_eliminar_em"] == "2032-12-31"
    assert copia.itens["item-u1/d1.pdf"] == pdf
    assert sb.args("worker_registrar_copia") == [{"p_documento_id": "d1", "p_ref": "item-u1/d1.pdf"}]


def test_falha_no_sharepoint_nao_atrapalha_o_processamento():
    pdf = pdf_danfse(NotaFicticia(CPF, 3))
    sb = SupabaseFalso(docs=[_doc(pdf)], arquivos={"u1/d1.pdf": pdf})
    servico.processar_um(sb, AV(), "w", {}, CopiaFalsa(falhar=True))
    assert sb.args("worker_gravar_resultado")[0]["p_status"] == "processado"
    assert sb.args("worker_registrar_copia") == []


def test_infectado_e_apagado_do_storage_e_nao_vai_para_a_copia():
    pdf = b"%PDF-1.4\n" + b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*" + b"\n%%EOF"
    sb = SupabaseFalso(docs=[_doc(pdf)], arquivos={"u1/d1.pdf": pdf})
    copia = CopiaFalsa()
    servico.processar_um(sb, AV(), "w", {}, copia)
    assert "u1/d1.pdf" not in sb.arquivos
    assert sb.args("worker_marcar_arquivo_removido") == [{"p_documento_id": "d1", "p_motivo": "antivirus"}]
    (g,) = sb.args("worker_gravar_resultado")
    assert g["p_status"] == "rejeitado"
    assert copia.itens == {}


def test_prazo_de_eliminacao():
    assert servico.prazo_eliminacao("processado", date(2027, 3, 1)) == date(2032, 12, 31)
    assert servico.prazo_eliminacao("rejeitado", None, date(2027, 1, 10)) == date(2027, 4, 10)
    assert servico.prazo_eliminacao("revisao", None, date(2027, 1, 10)) == date(2032, 12, 31)


# --------------------------------------------------------------------------- cópia, restauração, retenção

def test_copiar_pendentes_e_restaurar_com_conferencia_do_sha():
    pdf = b"%PDF-conteudo"
    d = _doc(pdf)
    sb = SupabaseFalso(arquivos={"u1/d1.pdf": pdf})
    sb.pendentes_copia = [d]
    copia = CopiaFalsa()
    assert servico.copiar_pendentes(sb, copia) == 1

    del sb.arquivos["u1/d1.pdf"]                        # sumiu do storage
    sb.restauracoes = [{**d, "copia_externa_ref": "item-u1/d1.pdf"}]
    assert servico.restaurar_pendentes(sb, copia) == 1
    assert sb.arquivos["u1/d1.pdf"] == pdf
    assert sb.args("worker_concluir_restauracao") == [{"p_documento_id": "d1", "p_ok": True}]

    copia.itens["item-u1/d1.pdf"] = b"%PDF-adulterado"  # cópia não confere com o sha do envio
    del sb.arquivos["u1/d1.pdf"]
    sb.restauracoes = [{**d, "copia_externa_ref": "item-u1/d1.pdf"}]
    assert servico.restaurar_pendentes(sb, copia) == 0
    assert "u1/d1.pdf" not in sb.arquivos
    assert sb.args("worker_concluir_restauracao")[-1] == {"p_documento_id": "d1", "p_ok": False}


def test_eliminar_apaga_storage_copia_e_banco():
    sb = SupabaseFalso(arquivos={"u1/d1.pdf": b"a", "u1/d2.pdf": b"b"})
    sb.vencidos = [{**_doc(b"a", 1), "copia_externa_ref": "item-1"}, {**_doc(b"b", 2), "copia_externa_ref": None}]
    copia = CopiaFalsa()
    copia.itens["item-1"] = b"a"
    assert servico.eliminar(date(2033, 1, 1), sb, copia) == 2
    assert copia.eliminados == ["item-1"] and sb.arquivos == {}
    assert [a["p_documento_id"] for a in sb.args("worker_eliminar_documento")] == ["d1", "d2"]


def test_eliminar_nao_apaga_se_a_copia_existe_mas_sharepoint_nao_configurado():
    sb = SupabaseFalso(arquivos={"u1/d1.pdf": b"a"})
    sb.vencidos = [{**_doc(b"a", 1), "copia_externa_ref": "item-1"}]
    assert servico.eliminar(date(2033, 1, 1), sb, copia=False) == 0
    assert sb.args("worker_eliminar_documento") == [] and "u1/d1.pdf" in sb.arquivos


# --------------------------------------------------------------------------- sinal de vida

class AvisosFalsos:
    def __init__(self):
        self.enviados = []

    def enviar(self, assunto, texto, para=None):
        self.enviados.append((assunto, texto))


def test_alerta_de_worker_parado_no_maximo_um_por_hora(tmp_path):
    agora = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)
    sb = SupabaseFalso()
    sb.sinais = [{"worker": "vps-1", "ultimo_sinal": (agora - timedelta(minutes=3)).isoformat()},
                 {"worker": "vps-2", "ultimo_sinal": (agora - timedelta(minutes=15)).isoformat()}]
    av, estado = AvisosFalsos(), tmp_path / "alerta"
    assert servico.verificar(agora, sb, av, estado) == ["vps-2"]
    assert len(av.enviados) == 1 and "vps-2" in av.enviados[0][1]
    servico.verificar(agora + timedelta(minutes=5), sb, av, estado)
    assert len(av.enviados) == 1                          # não repete antes de 1 hora
    servico.verificar(agora + timedelta(minutes=61), sb, av, estado)
    assert len(av.enviados) == 2
    sb.sinais = [{"worker": "vps-1", "ultimo_sinal": agora.isoformat()}]
    assert servico.verificar(agora, sb, av, estado) == []


# --------------------------------------------------------------------------- Graph / SharePoint

class Resposta:
    def __init__(self, corpo: bytes):
        self.corpo = corpo

    def read(self):
        return self.corpo

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_graph_com_certificado_e_caminhos_do_sharepoint():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    chave = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = chave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption())
    pedidos = []

    def abrir(req, timeout=None):
        pedidos.append(req)
        url = req.full_url
        if "oauth2" in url:
            campos = urllib.parse.parse_qs(req.data.decode())
            assert "client_secret" not in campos
            cab = json.loads(_b64dec(campos["client_assertion"][0].split(".")[0]))
            assert cab["alg"] == "RS256" and cab["x5t"]
            return Resposta(json.dumps({"access_token": "tok", "expires_in": 3600}).encode())
        if req.get_method() == "PUT":
            return Resposta(json.dumps({"id": "ITEM1"}).encode())
        if "downloadUrl" in url:
            return Resposta(json.dumps({"id": "ITEM1", "@microsoft.graph.downloadUrl": "https://dl/x"}).encode())
        if url == "https://dl/x":
            assert "Authorization" not in req.headers
            return Resposta(b"%PDF-1")
        if url.endswith("/permanentDelete"):
            return Resposta(b"")
        raise AssertionError(url)

    g = Graph("tenant", "cliente", chave_pem=pem, thumbprint="AB" * 20, abrir=abrir)
    c = CopiaSharePoint(g, "contoso.sharepoint.com,1,2")
    assert c.enviar("u1/d1.pdf", b"%PDF-1") == "ITEM1"
    put = next(p for p in pedidos if p.get_method() == "PUT")
    assert "/root:/apuracao-cbs/u1/d1.pdf:/content" in put.full_url and put.headers["Authorization"] == "Bearer tok"
    assert c.baixar("ITEM1") == b"%PDF-1"
    c.eliminar("ITEM1")
    assert sum("oauth2" in p.full_url for p in pedidos) == 1        # token reaproveitado


def _b64dec(s):
    import base64
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def test_graph_exige_certificado_ou_segredo():
    with pytest.raises(ValueError):
        Graph("t", "c")


# --------------------------------------------------------------------------- agendador

def test_agendador_fecha_mes_anterior_no_dia_1_e_nao_repete():
    from cbs.agendador import FUSO, tarefas_devidas
    agora = datetime(2027, 2, 1, 6, 1, tzinfo=FUSO)
    t = tarefas_devidas(agora, set())
    assert ["fechar", "2027-01"] in [a for _, a in t] and ["eliminar"] in [a for _, a in t]
    feitas = {k for k, _ in t}
    assert tarefas_devidas(agora + timedelta(minutes=1), feitas) == []
    assert [a for _, a in tarefas_devidas(agora + timedelta(minutes=5), feitas)] == [["verificar"]]
    cedo = datetime(2027, 2, 2, 2, 0, tzinfo=FUSO)
    assert [a for _, a in tarefas_devidas(cedo, set())] == [["verificar"]]


def test_agendador_cobra_de_hora_em_hora_no_horario_comercial():
    from cbs.agendador import FUSO, tarefas_devidas
    t = tarefas_devidas(datetime(2027, 2, 3, 8, 0, tzinfo=FUSO), {"eliminar:2027-02-03"})
    assert ["cobrar"] in [a for _, a in t]
    feitas = {k for k, _ in t}
    assert ["cobrar"] not in [a for _, a in tarefas_devidas(datetime(2027, 2, 3, 8, 40, tzinfo=FUSO), feitas)]
    assert ["cobrar"] in [a for _, a in tarefas_devidas(datetime(2027, 2, 3, 9, 0, tzinfo=FUSO), feitas)]
    assert ["cobrar"] not in [a for _, a in tarefas_devidas(datetime(2027, 2, 3, 22, 0, tzinfo=FUSO), feitas)]


# --------------------------------------------------------------------------- envio do mês

class AvisosFalsos:
    destino = ["ti@exemplo.test"]

    def __init__(self, falhar_para=()):
        self.enviados: list[tuple] = []
        self.falhar_para = set(falhar_para)

    def enviar(self, assunto, texto, para=None):
        if para and set(para) & self.falhar_para:
            raise OSError("smtp fora")
        self.enviados.append((assunto, texto, para))


class SupabaseEnvios:
    def __init__(self, linhas, pedidos=()):
        self.linhas, self.pedidos = linhas, list(pedidos)
        self.avisos: set = set()
        self.marcados: list = []

    def rpc(self, f, **a):
        if f == "worker_envios_do_mes":
            return [{**l, "lembrete_enviado": ("lembrete", l["user_id"]) in self.avisos,
                     "alerta_enviado": ("alerta_admin", None) in self.avisos,
                     "cobranca_enviada": ("cobranca", l["user_id"]) in self.avisos} for l in self.linhas]
        if f == "worker_registrar_aviso":
            novo = (a["p_tipo"], a["p_user_id"]) not in self.avisos
            self.avisos.add((a["p_tipo"], a["p_user_id"]))
            return novo
        if f == "worker_solicitacoes_pendentes":
            return [p for p in self.pedidos if p["id"] not in self.marcados]
        if f == "worker_marcar_solicitacoes_avisadas":
            self.marcados += a["p_ids"]
            return None
        raise AssertionError(f)


def _linha(uid, situacao, valor=None, email=None):
    # fevereiro/2027: 01/02 e 03/02 (02/02 é feriado em Porto Alegre)
    return {"user_id": uid, "nome": f"Adv {uid}", "email": email if email is not None else f"{uid}@exemplo.test",
            "valor": None if valor is None else Decimal(valor), "situacao": situacao,
            "abre": "2027-02-01", "fecha": "2027-02-03"}


def test_lembrete_no_periodo_de_envio_uma_vez_e_com_aviso_de_valor_faltando(monkeypatch):
    monkeypatch.setenv("CBS_DOMINIO", "cbs.exemplo.test")
    sb = SupabaseEnvios([_linha("a", "no_prazo", "1500.50"), _linha("b", "no_prazo"),
                         _linha("c", "enviado", "10"), _linha("d", "no_prazo", email="")])
    av = AvisosFalsos()
    r = servico.cobrar(date(2027, 2, 1), sb, av)
    assert r["lembretes"] == 2 and not r["alerta_admin"]
    por = {e[2][0]: e[1] for e in av.enviados}
    assert set(por) == {"a@exemplo.test", "b@exemplo.test"}
    assert "R$ 1.500,50" in por["a@exemplo.test"] and "01/02" in por["a@exemplo.test"] and "03/02" in por["a@exemplo.test"]
    assert "AINDA NÃO FOI INFORMADO" in por["b@exemplo.test"] and "Solicitar revisão do valor" in por["b@exemplo.test"]
    assert "https://cbs.exemplo.test" in por["a@exemplo.test"]
    servico.cobrar(date(2027, 2, 3), sb, av)       # 2º dia útil: não repete
    assert len(av.enviados) == 2


def test_falha_no_email_de_um_nao_marca_e_tenta_de_novo():
    sb = SupabaseEnvios([_linha("a", "no_prazo", "1"), _linha("b", "no_prazo", "2")])
    av = AvisosFalsos(falhar_para={"a@exemplo.test"})
    assert servico.cobrar(date(2027, 2, 1), sb, av)["lembretes"] == 1
    av.falhar_para.clear()
    assert servico.cobrar(date(2027, 2, 1), sb, av)["lembretes"] == 1
    assert sorted(e[2][0] for e in av.enviados) == ["a@exemplo.test", "b@exemplo.test"]


def test_vencido_o_prazo_avisa_o_admin_uma_vez(monkeypatch):
    monkeypatch.setenv("AVISOS_COBRANCA", "financeiro@exemplo.test, socio@exemplo.test")
    sb = SupabaseEnvios([_linha("a", "atrasado", "900"), _linha("b", "atrasado"),
                         _linha("c", "enviado_atrasado", "5"), _linha("d", "enviado", "5")])
    av = AvisosFalsos()
    assert servico.cobrar(date(2027, 2, 2), sb, av)["alerta_admin"] is False    # feriado: ainda no prazo
    assert servico.cobrar(date(2027, 2, 4), sb, av)["alerta_admin"] is True
    alerta = [e for e in av.enviados if "não enviadas" in e[0]]
    assert len(alerta) == 1 and alerta[0][2] == ["financeiro@exemplo.test", "socio@exemplo.test"]
    texto = alerta[0][1]
    assert "Adv a: R$ 900,00" in texto and "Adv b: valor não informado" in texto and "Adv c" not in texto
    assert "SEM valor informado" in texto
    servico.cobrar(date(2027, 2, 5), sb, av)
    assert len([e for e in av.enviados if "não enviadas" in e[0]]) == 1


def test_pedidos_de_revisao_vao_para_o_admin_e_sao_marcados():
    sb = SupabaseEnvios([], pedidos=[{"id": "s1", "user_id": "a", "nome": "Adv a", "mes": "2027-02-01"}])
    av = AvisosFalsos()
    assert servico.cobrar(date(2027, 1, 20), sb, av)["solicitacoes"] == 1
    assert "Adv a: nota de competência janeiro/2027 (envio em fevereiro/2027)" in av.enviados[0][1] and av.enviados[0][2] is None   # None = destino padrão
    assert servico.cobrar(date(2027, 1, 20), sb, av)["solicitacoes"] == 0


def test_sem_email_configurado_nao_faz_nada(monkeypatch):
    for v in ("GRAPH_AVISOS_TENANT_ID", "GRAPH_AVISOS_CLIENT_ID", "AVISOS_REMETENTE", "AVISOS_DESTINO"):
        monkeypatch.delenv(v, raising=False)
    sb = SupabaseEnvios([_linha("a", "no_prazo")])
    assert servico.cobrar(date(2027, 2, 1), sb, None) == {"lembretes": 0, "cobrancas": 0, "alerta_admin": False,
                                                          "solicitacoes": 0}
    assert sb.avisos == set()


def test_lembrete_fala_da_competencia_do_mes_anterior():
    txt = servico.texto_lembrete("Ana", None, date(2027, 1, 1), date(2027, 1, 4), date(2027, 1, 5))
    assert "competência dezembro/2026" in txt and "04/01" in txt and "05/01" in txt
    assert "Departamento Pessoal responde em até 1 dia útil" in txt
    assert servico._competencia(date(2027, 3, 1)) == date(2027, 2, 1)


def test_vencido_o_prazo_cobra_cada_associado_que_nao_enviou_uma_vez(monkeypatch):
    monkeypatch.setenv("AVISOS_COBRANCA", "dp@exemplo.test")
    sb = SupabaseEnvios([_linha("a", "atrasado", "900"), _linha("b", "atrasado"), _linha("c", "enviado_atrasado", "5"),
                         _linha("d", "atrasado", email="")])
    av = AvisosFalsos(falhar_para={"b@exemplo.test"})
    assert servico.cobrar(date(2027, 2, 2), sb, av)["cobrancas"] == 0           # ainda no prazo
    assert servico.cobrar(date(2027, 2, 4), sb, av)["cobrancas"] == 1           # b falhou: tenta de novo depois
    av.falhar_para.clear()
    assert servico.cobrar(date(2027, 2, 4), sb, av)["cobrancas"] == 1
    assert servico.cobrar(date(2027, 2, 5), sb, av)["cobrancas"] == 0           # uma vez só
    cobr = {e[2][0]: e[1] for e in av.enviados if "não recebida" in e[0]}
    assert set(cobr) == {"a@exemplo.test", "b@exemplo.test"}
    assert "competência janeiro/2027" in cobr["a@exemplo.test"] and "R$ 900,00" in cobr["a@exemplo.test"]
    assert "Solicitar revisão do valor" in cobr["b@exemplo.test"]
    assert len([e for e in av.enviados if "não enviadas" in e[0]]) == 1         # alerta ao DP continua 1
