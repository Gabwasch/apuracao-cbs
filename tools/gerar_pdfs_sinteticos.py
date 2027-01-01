"""Gera pdfs e xmls SINTÉTICOS (dados fictícios) nos layouts DANFSe e XML da NFS-e usados pelo extrator.

Uso: python tools/gerar_pdfs_sinteticos.py [pasta_saida]
Nenhum dado real: CPFs são gerados com DV válido a partir de números aleatórios fixos (semente).
"""
from __future__ import annotations

import io
import random
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "worker"))
from cbs.documentos_fiscais import montar_chave  # noqa: E402


def gerar_cpf(rng: random.Random) -> str:
    base = [rng.randint(0, 9) for _ in range(9)]
    for n in (9, 10):
        soma = sum(base[i] * (n + 1 - i) for i in range(n))
        base.append((soma * 10) % 11 % 10)
    return "".join(map(str, base))


def br(v: Decimal) -> str:
    s = f"{v:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


@dataclass
class NotaFicticia:
    cpf_prestador: str
    numero: int
    dia: int = 10
    mes: int = 1
    ano: int = 2027
    valor: Decimal = Decimal("1000.00")
    aliquota_pct: str = "8,80"            # FICTÍCIA — a real vem da área tributária
    valor_cbs: Decimal | None = None
    classificacao: str = "000001"         # FICTÍCIA
    municipio: str = "4314902"            # Porto Alegre
    chave: str | None = None

    def chave_acesso(self) -> str:
        if self.chave:
            return self.chave
        return montar_chave(self.municipio, "1", "1", self.cpf_prestador, self.numero,
                            f"{self.ano % 100:02d}{self.mes:02d}", self.numero * 7919)


def pdf_danfse(n: NotaFicticia, *, senha: str | None = None, paginas_extra: int = 0) -> bytes:
    buf = io.BytesIO()
    kw = {}
    if senha:
        from reportlab.lib import pdfencrypt
        kw["encrypt"] = pdfencrypt.StandardEncryption(senha, canPrint=0)
    c = canvas.Canvas(buf, pagesize=A4, **kw)
    cbs = _cbs(n)
    cpf = n.cpf_prestador
    linhas = [
        "DANFSe v1.0 - Documento Auxiliar da NFS-e  [DOCUMENTO FICTICIO PARA TESTES]",
        f"Chave de Acesso da NFS-e: {n.chave_acesso()}",
        f"Numero da NFS-e: {n.numero}",
        f"Competencia da NFS-e: {n.dia:02d}/{n.mes:02d}/{n.ano}",
        f"Data e Hora da emissao da NFS-e: {n.dia:02d}/{n.mes:02d}/{n.ano} 10:15:00",
        "EMITENTE DA NFS-e",
        f"CPF: {cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}",
        "Nome: ADVOGADO FICTICIO DE TESTE",
        "TOMADOR DO SERVICO",
        "CNPJ: 00.000.000/0001-91   Nome: CLIENTE FICTICIO LTDA",
        "SERVICO PRESTADO",
        "Descricao: Servicos advocaticios (texto ficticio)",
        f"Codigo do Municipio de Incidencia: {n.municipio}",
        f"Valor do Servico: R$ {br(n.valor)}",
        "TRIBUTACAO IBS/CBS",
        f"Classificacao Tributaria IBS/CBS: {n.classificacao}",
        f"Base de Calculo IBS/CBS: R$ {br(n.valor)}",
        f"Aliquota CBS: {n.aliquota_pct}%",
        f"Valor CBS: R$ {br(cbs)}",
    ]
    y = 800
    for l in linhas:
        c.drawString(40, y, l)
        y -= 18
    for i in range(paginas_extra):
        c.showPage()
        c.drawString(40, 800, f"pagina extra {i + 1}")
    c.save()
    return buf.getvalue()


def _cbs(n: NotaFicticia) -> Decimal:
    if n.valor_cbs is not None:
        return n.valor_cbs
    return (n.valor * Decimal(n.aliquota_pct.replace(",", ".")) / 100 * Decimal("0.7")).quantize(Decimal("0.01"))


def xml_nfse(n: NotaFicticia, *, cpf_no_xml: str | None = None) -> bytes:
    """XML no formato da NFS-e Nacional com o grupo IBSCBS (só os campos que o extrator lê + o ISS,
    que também tem vBC, para provar que o extrator não confunde as bases)."""
    aliq = n.aliquota_pct.replace(",", ".")
    data = f"{n.ano}-{n.mes:02d}-{n.dia:02d}"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!-- DOCUMENTO FICTICIO PARA TESTES -->
<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse" versao="1.00">
  <infNFSe Id="NFS{n.chave_acesso()}">
    <xLocEmi>Porto Alegre</xLocEmi>
    <nNFSe>{n.numero}</nNFSe>
    <cLocIncid>{n.municipio}</cLocIncid>
    <dhProc>{data}T10:15:00-03:00</dhProc>
    <emit><CPF>{cpf_no_xml or n.cpf_prestador}</CPF><xNome>ADVOGADO FICTICIO</xNome></emit>
    <valores><vBC>{n.valor:.2f}</vBC><pAliqAplic>5.00</pAliqAplic><vISSQN>{n.valor * Decimal("0.05"):.2f}</vISSQN></valores>
    <IBSCBS>
      <valores>
        <vBC>{n.valor:.2f}</vBC>
        <fed><pCBS>{aliq}</pCBS><pAliqEfetCBS>{aliq}</pAliqEfetCBS></fed>
      </valores>
      <totCIBS><gCBS><vCBS>{_cbs(n):.2f}</vCBS></gCBS></totCIBS>
    </IBSCBS>
    <DPS>
      <infDPS Id="DPS000">
        <dhEmi>{data}T10:00:00-03:00</dhEmi>
        <dCompet>{data}</dCompet>
        <prest><CPF>{cpf_no_xml or n.cpf_prestador}</CPF></prest>
        <toma><CNPJ>00000000000191</CNPJ><xNome>CLIENTE FICTICIO LTDA</xNome></toma>
        <valores><vServPrest><vServ>{n.valor:.2f}</vServ></vServPrest></valores>
        <IBSCBS><gIBSCBS><CST>000</CST><cClassTrib>{n.classificacao}</cClassTrib></gIBSCBS></IBSCBS>
      </infDPS>
    </DPS>
  </infNFSe>
</NFSe>
""".encode()


def main(destino: str = "amostra-sintetica") -> None:
    rng = random.Random(111)
    pasta = Path(destino)
    pasta.mkdir(parents=True, exist_ok=True)
    cpf = gerar_cpf(rng)
    for i in range(1, 21):
        nota = NotaFicticia(cpf_prestador=cpf, numero=i, dia=min(28, i),
                            valor=Decimal(rng.randint(500, 20000)) + Decimal("0.50"))
        (pasta / f"nota_{i:03d}.pdf").write_bytes(pdf_danfse(nota))
    for i in range(21, 24):
        nota = NotaFicticia(cpf_prestador=cpf, numero=i, dia=i, valor=Decimal(rng.randint(500, 20000)))
        (pasta / f"nota_{i:03d}.xml").write_bytes(xml_nfse(nota))
    print(f"20 pdfs e 3 xmls fictícios em {pasta.resolve()} (CPF fictício {cpf})")


if __name__ == "__main__":
    main(*sys.argv[1:])
