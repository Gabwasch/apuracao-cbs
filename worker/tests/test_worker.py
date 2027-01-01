import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(RAIZ / "worker"))
sys.path.insert(0, str(RAIZ / "tools"))

from cbs.calculo import NotaApurada, Parametros, Perfil, apurar, cbs_esperada, conferir  # noqa: E402
from cbs.documentos_fiscais import cpf_valido, dv_mod11, ler_chave, montar_chave  # noqa: E402
from cbs.extracao import extrair_campos, ler_texto, numero_br  # noqa: E402
from cbs.processamento import processar  # noqa: E402
from cbs.validacao import ArquivoRejeitado, validar_bytes  # noqa: E402
from gerar_pdfs_sinteticos import NotaFicticia, gerar_cpf, pdf_danfse, xml_nfse  # noqa: E402
import random  # noqa: E402

COMP = date(2027, 1, 1)
CPF = gerar_cpf(random.Random(1))
OUTRO_CPF = gerar_cpf(random.Random(2))
# Parâmetros FICTÍCIOS de teste (os reais vêm da área tributária)
P = Parametros(COMP, Decimal("0.088"), Decimal("0.30"), frozenset({"000001"}))
COM_REDUTOR = Perfil(redutor_art127=True, nanoempreendedor=False)
SEM_REDUTOR = Perfil(redutor_art127=False, nanoempreendedor=False)


class AntivirusLimpo:
    def escanear(self, conteudo):
        return None


class AntivirusEicar:
    def escanear(self, conteudo):
        return "Eicar-Test-Signature" if b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in conteudo else None


def rodar(pdf, perfil=COM_REDUTOR, cpf=CPF, av=None, **kw):
    return processar(pdf, cpf_usuario=cpf, perfil=perfil, antivirus=av or AntivirusLimpo(),
                     parametros_de=lambda c: P, **kw)


# --------------------------------------------------------------------------- identificadores

def test_cpf():
    assert cpf_valido(CPF) and not cpf_valido("11111111111") and not cpf_valido("123")


def test_chave_dv_e_estrutura():
    ch = montar_chave("4314902", "1", "1", CPF, 42, "2701", 123)
    assert len(ch) == 50
    lida = ler_chave(ch)
    assert lida.cpf_prestador == CPF and lida.ano_mes == "2701"
    errada = ch[:-1] + str((int(ch[-1]) + 1) % 10)
    with pytest.raises(ValueError, match="dígito verificador"):
        ler_chave(errada)
    with pytest.raises(ValueError, match="50"):
        ler_chave(ch[:-2])


def test_dv_resto_0_ou_1_vira_zero():
    assert dv_mod11("0" * 49) == 0


# --------------------------------------------------------------------------- arquivo

def test_rejeita_nao_pdf_mesmo_renomeado():
    with pytest.raises(ArquivoRejeitado, match="não é um pdf nem um xml"):
        validar_bytes(b"MZ\x90\x00 executavel renomeado.pdf")
    assert rodar(b"PK\x03\x04zip").status == "rejeitado"


def test_rejeita_acima_de_5mb():
    r = rodar(b"%PDF-" + b"0" * (5 * 1024 * 1024))
    assert r.status == "rejeitado" and "5 MB" in r.motivo


def test_rejeita_eicar():
    eicar = rb"%PDF-1.4 X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    r = rodar(eicar, av=AntivirusEicar())
    assert r.status == "rejeitado" and r.infectado and "antivírus" in r.motivo


def test_rejeita_pdf_com_senha():
    pdf = pdf_danfse(NotaFicticia(CPF, 1), senha="segredo")
    r = rodar(pdf)
    assert r.status == "rejeitado" and "senha" in r.motivo


def test_rejeita_mais_de_10_paginas():
    pdf = pdf_danfse(NotaFicticia(CPF, 1), paginas_extra=10)
    r = rodar(pdf)
    assert r.status == "rejeitado" and "10 páginas" in r.motivo


def test_rejeita_sha_diferente_do_registrado():
    pdf = pdf_danfse(NotaFicticia(CPF, 1))
    assert rodar(pdf, sha256_informado="0" * 64).motivo == "arquivo diferente do registrado no envio"


def test_pdf_corrompido_vira_erro_tecnico():
    with pytest.raises(RuntimeError):
        ler_texto(b"%PDF-1.4 lixo sem estrutura")


# --------------------------------------------------------------------------- extração

def test_extrai_campos_do_danfse():
    pdf = pdf_danfse(NotaFicticia(CPF, 7, dia=15, valor=Decimal("12345.67")))
    n = extrair_campos(ler_texto(pdf))
    assert n.faltando == []
    assert n.numero == "7" and n.competencia == COMP and n.data_emissao == date(2027, 1, 15)
    assert n.valor_servico == Decimal("12345.67") and n.base_calculo_cbs == Decimal("12345.67")
    assert n.aliquota_cbs_destacada == Decimal("0.088")
    assert n.cpf_prestador == CPF and n.class_tributaria == "000001"


def test_layout_desconhecido_vai_para_revisao():
    from reportlab.pdfgen import canvas
    import io
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(40, 800, "Nota Fiscal Municipal Modelo Antigo 123")
    c.save()
    r = rodar(buf.getvalue())
    assert r.status == "revisao" and "layout" in r.motivo


def test_numero_br():
    assert numero_br("R$ 1.234,56") == Decimal("1234.56") and numero_br("10,00") == Decimal("10.00")


# --------------------------------------------------------------------------- cálculo

def test_cbs_esperada_com_e_sem_redutor():
    assert cbs_esperada(Decimal("1000.00"), P, COM_REDUTOR) == Decimal("61.60")
    assert cbs_esperada(Decimal("1000.00"), P, SEM_REDUTOR) == Decimal("88.00")


def test_arredondamento_configuravel():
    # 1000.25 * 0.088 * 0.7 = 61.6154 -> 61.62 em qualquer modo; caso de meio exato:
    p_meio = Parametros(COMP, Decimal("0.1"), Decimal("0"), frozenset({"000001"}))
    base = Decimal("0.25")  # 0.025 -> half_up 0.03 / half_even 0.02
    assert cbs_esperada(base, p_meio, COM_REDUTOR) == Decimal("0.03")
    p_even = Parametros(COMP, Decimal("0.1"), Decimal("0"), frozenset(), arredondamento="half_even")
    assert cbs_esperada(base, p_even, COM_REDUTOR) == Decimal("0.02")


def test_conferencia_ok_divergente_e_classificacao():
    ok = conferir(competencia=COMP, base=Decimal("1000"), aliquota_destacada=Decimal("0.088"),
                  valor_destacado=Decimal("61.60"), class_tributaria="000001", p=P, perfil=COM_REDUTOR)
    assert ok.status == "ok" and ok.entra_na_apuracao
    um_centavo = conferir(competencia=COMP, base=Decimal("1000"), aliquota_destacada=Decimal("0.088"),
                          valor_destacado=Decimal("61.61"), class_tributaria="000001", p=P, perfil=COM_REDUTOR)
    assert um_centavo.status == "ok"  # tolerância de R$ 0,01
    div = conferir(competencia=COMP, base=Decimal("1000"), aliquota_destacada=Decimal("0.09"),
                   valor_destacado=Decimal("88.00"), class_tributaria="999999", p=P, perfil=COM_REDUTOR)
    assert div.status == "divergente"
    assert {d["tipo"] for d in div.divergencias} == {"valor_cbs", "aliquota", "classificacao"}


def test_aliquota_efetiva_destacada_e_aceita():
    r = conferir(competencia=COMP, base=Decimal("1000"), aliquota_destacada=Decimal("0.0616"),
                 valor_destacado=Decimal("61.60"), class_tributaria="000001", p=P, perfil=COM_REDUTOR)
    assert r.status == "ok"


def test_sem_parametros_vai_para_revisao():
    vazio = Parametros(COMP, None, None, frozenset())
    r = conferir(competencia=COMP, base=Decimal("1000"), aliquota_destacada=Decimal("0.088"),
                 valor_destacado=Decimal("61.60"), class_tributaria="000001", p=vazio, perfil=COM_REDUTOR)
    assert r.status == "revisao"


def test_nota_anterior_a_2027_nao_entra():
    r = conferir(competencia=date(2026, 12, 1), base=Decimal("1000"), aliquota_destacada=Decimal("0.088"),
                 valor_destacado=Decimal("61.60"), class_tributaria="000001", p=P, perfil=COM_REDUTOR)
    assert not r.entra_na_apuracao
    # sem parâmetros cadastrados para 2026 não deve cair em revisão: só fica registrada, fora do período
    sem = conferir(competencia=date(2026, 12, 1), base=Decimal("1000"), aliquota_destacada=Decimal("0.088"),
                   valor_destacado=Decimal("61.60"), class_tributaria="000001",
                   p=Parametros(date(2026, 12, 1), None, None, frozenset()), perfil=COM_REDUTOR)
    assert sem.status == "ok" and sem.divergencias[0]["tipo"] == "fora_do_periodo"


# --------------------------------------------------------------------------- ponta a ponta (sem rede)

def test_nota_valida_processada_ok():
    r = rodar(pdf_danfse(NotaFicticia(CPF, 3)))
    assert r.status == "processado", r.motivo
    assert r.nota["status_conferencia"] == "ok" and r.nota["valor_cbs_esperado"] == "61.60"
    assert r.nota["divergencias"] == [] and "cpf" not in str(r.nota).lower()


def test_nota_de_outro_cpf_rejeitada():
    r = rodar(pdf_danfse(NotaFicticia(OUTRO_CPF, 3)))
    assert r.status == "rejeitado" and r.motivo == "nota de outro prestador"


def test_nota_com_valor_errado_fica_divergente():
    r = rodar(pdf_danfse(NotaFicticia(CPF, 4, valor_cbs=Decimal("50.00"))))
    assert r.status == "processado" and r.nota["status_conferencia"] == "divergente"


def test_chave_com_dv_errado_vai_para_revisao():
    boa = NotaFicticia(CPF, 5).chave_acesso()
    ruim = boa[:-1] + str((int(boa[-1]) + 1) % 10)
    r = rodar(pdf_danfse(NotaFicticia(CPF, 5, chave=ruim)))
    assert r.status == "revisao" and "dígito verificador" in r.motivo


# --------------------------------------------------------------------------- apuração

def _nota(i, comp=COMP, dest="61.60", esp="61.60"):
    return NotaApurada(f"id{i}", f"{i:050d}", str(i), comp.replace(day=10), comp, Decimal("1000"),
                       Decimal(dest), Decimal(esp), "ok")


def test_apuracao_totais_e_hash_deterministico():
    notas = [_nota(1), _nota(2, dest="70.00"), _nota(3, comp=date(2027, 2, 1))]
    a = apurar(COMP, notas, P, COM_REDUTOR, "regras-v1", "2027-02-01T06:00:00")
    b = apurar(COMP, list(reversed(notas)), P, COM_REDUTOR, "regras-v1", "2027-02-01T06:00:00")
    assert a["qtd_notas"] == 2
    assert a["total_cbs_destacado"] == Decimal("131.60") and a["total_cbs_esperado"] == Decimal("123.20")
    assert a["memoria_hash"] == b["memoria_hash"] and len(a["memoria_hash"]) == 64
    c = apurar(COMP, notas[:1], P, COM_REDUTOR, "regras-v1", "2027-02-01T06:00:00")
    assert c["memoria_hash"] != a["memoria_hash"]


def test_nanoempreendedor_sem_valor_a_pagar():
    a = apurar(COMP, [_nota(1)], P, Perfil(True, True), "regras-v1", "x")
    assert a["mostrar_valor_a_pagar"] is False


# --------------------------------------------------------------------------- XML da NFS-e

def test_xml_da_nfse_confere_igual_ao_pdf():
    nota = NotaFicticia(cpf_prestador=CPF, numero=7)
    r_xml, r_pdf = rodar(xml_nfse(nota)), rodar(pdf_danfse(nota))
    assert r_xml.status == "processado" and r_xml.nota["status_conferencia"] == "ok"
    for campo in ("chave_acesso", "numero", "competencia", "base_calculo_cbs", "valor_cbs_destacado",
                  "valor_cbs_esperado", "class_tributaria", "municipio_ibge"):
        assert str(r_xml.nota[campo]) == str(r_pdf.nota[campo]), campo
    assert Decimal(r_xml.nota["aliquota_cbs_destacada"]) == Decimal("0.088")
    # a base é a do grupo IBSCBS, não a do ISS (que também se chama vBC)
    assert Decimal(r_xml.nota["base_calculo_cbs"]) == Decimal("1000.00")


def test_xml_com_bom_e_de_outro_prestador():
    nota = NotaFicticia(cpf_prestador=CPF, numero=8)
    assert rodar(b"\xef\xbb\xbf" + xml_nfse(nota)).status == "processado"
    assert rodar(xml_nfse(nota, cpf_no_xml=OUTRO_CPF)).motivo == "nota de outro prestador"


def test_xml_perigoso_malformado_ou_desconhecido():
    bomba = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
    assert rodar(bomba).status == "rejeitado" and "DOCTYPE" in rodar(bomba).motivo
    assert rodar(b"<NFSe><infNFSe>").motivo == "xml malformado"
    r = rodar(b"<?xml version='1.0'?><pedido><item/></pedido>")
    assert r.status == "revisao" and "padrão nacional" in r.motivo


def test_xml_sem_grupo_ibscbs_vai_para_revisao_com_os_campos_que_faltam():
    xml = xml_nfse(NotaFicticia(cpf_prestador=CPF, numero=9))
    sem = xml.split(b"<IBSCBS>")[0] + xml.split(b"</IBSCBS>", 1)[1]
    r = rodar(sem)
    assert r.status == "revisao" and "valor_cbs_destacado" in r.motivo and r.nota["numero"] == "9"
