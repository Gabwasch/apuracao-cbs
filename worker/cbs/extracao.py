"""Leitura do pdf (isolada em subprocesso) e extração dos campos da nota.

Segurança:
  * a leitura roda em outro processo, com tempo limite e (no Linux) limite de memória,
    para que um pdf malicioso não derrube o worker;
  * nada é enviado a serviços externos; OCR, quando existir, é local (Tesseract) — ver ocr_local();
  * não extraímos nome/CPF/CNPJ do tomador nem a descrição do serviço (minimização LGPD).

Layouts: na v1 entra o DANFSe do padrão nacional. Os rótulos abaixo foram montados a partir do leiaute
publicado e precisam ser AJUSTADOS com a amostra real (20 a 30 notas). Layout desconhecido => revisão.
"""
from __future__ import annotations

import io
import multiprocessing as mp
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from .validacao import LIMITE_PAGINAS, ArquivoRejeitado

TEMPO_LIMITE_S = 30
LIMITE_MEMORIA_BYTES = 512 * 1024 * 1024


# --------------------------------------------------------------------------- leitura isolada

def _ler_texto_filho(conteudo: bytes, fila: "mp.Queue") -> None:
    try:
        try:
            import resource  # só existe no Linux (produção); no Windows de dev seguimos sem limite
            resource.setrlimit(resource.RLIMIT_AS, (LIMITE_MEMORIA_BYTES, LIMITE_MEMORIA_BYTES))
        except (ImportError, ValueError, OSError):
            pass
        import pdfplumber
        from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect

        try:
            with pdfplumber.open(io.BytesIO(conteudo)) as pdf:
                if pdf.doc.encryption is not None:
                    fila.put(("rejeitado", "pdf protegido por senha"))
                    return
                if len(pdf.pages) > LIMITE_PAGINAS:
                    fila.put(("rejeitado", f"pdf com mais de {LIMITE_PAGINAS} páginas"))
                    return
                texto = "\n".join((p.extract_text() or "") for p in pdf.pages)
        except Exception as exc:
            # pdfplumber embrulha os erros do pdfminer em PdfminerException(args[0] = erro original)
            original = exc.args[0] if exc.args and isinstance(exc.args[0], Exception) else exc
            if isinstance(original, (PDFPasswordIncorrect, PDFEncryptionError)):
                fila.put(("rejeitado", "pdf protegido por senha"))
                return
            raise
        fila.put(("ok", texto))
    except Exception as exc:  # pdf corrompido/malformado
        fila.put(("erro", type(exc).__name__))


def ler_texto(conteudo: bytes, tempo_limite: float = TEMPO_LIMITE_S) -> str:
    """Devolve o texto do pdf. ArquivoRejeitado para senha/páginas; RuntimeError para falha técnica."""
    ctx = mp.get_context("spawn")
    fila = ctx.Queue()
    proc = ctx.Process(target=_ler_texto_filho, args=(conteudo, fila), daemon=True)
    proc.start()
    try:
        resultado = fila.get(timeout=tempo_limite)
    except Exception:
        proc.kill()
        proc.join(5)
        raise RuntimeError("tempo limite na leitura do pdf")
    proc.join(5)
    if proc.is_alive():
        proc.kill()
    tipo, valor = resultado
    if tipo == "rejeitado":
        raise ArquivoRejeitado(valor)
    if tipo == "erro":
        raise RuntimeError(f"falha ao ler o pdf ({valor})")
    return valor


def ocr_local(conteudo: bytes) -> str:  # pragma: no cover - implementado quando houver amostra escaneada
    """OCR local (Tesseract, idioma 'por'), também em subprocesso. Pendente para a v1."""
    raise NotImplementedError("OCR local ainda não implementado; nota vai para revisão")


# --------------------------------------------------------------------------- extração de campos

@dataclass
class NotaExtraida:
    layout: str
    chave_acesso: str | None = None
    numero: str | None = None
    data_emissao: date | None = None
    competencia: date | None = None
    municipio_ibge: str | None = None
    cpf_prestador: str | None = None      # usado só para conferir o dono; não é gravado
    valor_servico: Decimal | None = None
    base_calculo_cbs: Decimal | None = None
    aliquota_cbs_destacada: Decimal | None = None   # fração (0.088 = 8,8%)
    valor_cbs_destacado: Decimal | None = None
    class_tributaria: str | None = None
    faltando: list[str] = field(default_factory=list)


def _normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto)
    t = "".join(c for c in t if not unicodedata.combining(c))
    return re.sub(r"[ \t]+", " ", t)


def numero_br(valor: str) -> Decimal:
    v = valor.strip().replace("R$", "").replace(" ", "")
    if "," in v:
        v = v.replace(".", "").replace(",", ".")
    try:
        return Decimal(v)
    except InvalidOperation as exc:
        raise ValueError(f"número inválido: {valor!r}") from exc


def _data_br(valor: str) -> date:
    d, m, a = valor.split("/")
    return date(int(a), int(m), int(d))


_NUM = r"(?:R\$\s*)?([0-9][0-9.]*,[0-9]{2})"

# Rótulos (sem acento, case-insensitive). Ajustar com a amostra real.
DANFSE_NACIONAL = {
    "assinatura": re.compile(r"DANFSe|Documento Auxiliar da NFS-?e", re.I),
    "chave_acesso": re.compile(r"Chave de Acesso da NFS-?e\s*:?\s*([0-9 .]{50,70})", re.I),
    "numero": re.compile(r"Numero da NFS-?e\s*:?\s*([0-9]+)", re.I),
    "competencia": re.compile(r"Competencia da NFS-?e\s*:?\s*([0-9]{2}/[0-9]{2}/[0-9]{4})", re.I),
    "data_emissao": re.compile(r"Data e Hora da emissao da NFS-?e\s*:?\s*([0-9]{2}/[0-9]{2}/[0-9]{4})", re.I),
    "municipio_ibge": re.compile(r"Codigo do Municipio de Incidencia\s*:?\s*([0-9]{7})", re.I),
    "cpf_prestador": re.compile(r"EMITENTE DA NFS-?e.*?CPF\s*:?\s*([0-9.\-]{11,14})", re.I | re.S),
    "valor_servico": re.compile(r"Valor do Servico\s*:?\s*" + _NUM, re.I),
    "base_calculo_cbs": re.compile(r"Base de Calculo (?:IBS/CBS|CBS)\s*:?\s*" + _NUM, re.I),
    "aliquota_cbs_destacada": re.compile(r"Aliquota (?:Efetiva )?CBS\s*:?\s*([0-9]+(?:,[0-9]+)?)\s*%", re.I),
    "valor_cbs_destacado": re.compile(r"Valor (?:da )?CBS\s*:?\s*" + _NUM, re.I),
    "class_tributaria": re.compile(r"Classificacao Tributaria(?: IBS/CBS)?\s*:?\s*([0-9]{6})", re.I),
}

OBRIGATORIOS = ("chave_acesso", "numero", "competencia", "data_emissao", "cpf_prestador",
                "valor_servico", "base_calculo_cbs", "aliquota_cbs_destacada",
                "valor_cbs_destacado", "class_tributaria")


def identificar_layout(texto: str) -> str | None:
    if DANFSE_NACIONAL["assinatura"].search(_normalizar(texto)):
        return "danfse_nacional"
    return None


def extrair_campos(texto: str) -> NotaExtraida | None:
    """None = layout desconhecido (vai para revisão)."""
    layout = identificar_layout(texto)
    if layout is None:
        return None
    t = _normalizar(texto)
    nota = NotaExtraida(layout=layout)
    for campo, rx in DANFSE_NACIONAL.items():
        if campo == "assinatura":
            continue
        m = rx.search(t)
        if not m:
            if campo in OBRIGATORIOS:
                nota.faltando.append(campo)
            continue
        bruto = m.group(1)
        try:
            if campo == "chave_acesso":
                valor = re.sub(r"\D", "", bruto)[:50]
            elif campo == "cpf_prestador":
                valor = re.sub(r"\D", "", bruto)
            elif campo in ("competencia", "data_emissao"):
                valor = _data_br(bruto)
                if campo == "competencia":
                    valor = valor.replace(day=1)
            elif campo == "aliquota_cbs_destacada":
                valor = numero_br(bruto) / Decimal(100)
            elif campo in ("valor_servico", "base_calculo_cbs", "valor_cbs_destacado"):
                valor = numero_br(bruto)
            else:
                valor = bruto.strip()
        except ValueError:
            nota.faltando.append(campo)
            continue
        setattr(nota, campo, valor)
    return nota


# --------------------------------------------------------------------------- XML da NFS-e (padrão nacional)
#
# Lê o XML oficial da NFS-e (o que o emissor nacional entrega junto com o DANFSe). Os dados já vêm
# estruturados, então não há leitura de texto nem OCR. Os nomes das tags seguem o leiaute da NFS-e Nacional
# com o grupo IBSCBS da reforma (NT 004/2025) e, como os rótulos do pdf, precisam ser CONFERIDOS com um
# XML real da amostra. Busca pelo nome local da tag (ignora namespace).
#
# Segurança: o XML vem do usuário. DOCTYPE/ENTITY são recusados ANTES do parser (sem entidades externas
# nem "billion laughs"); o tamanho já foi limitado a 5 MB em validar_bytes.

import xml.etree.ElementTree as ET  # noqa: E402

_PROIBIDO_XML = re.compile(rb"<!DOCTYPE|<!ENTITY", re.I)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _primeiro(raiz: "ET.Element | None", *nomes: str) -> "ET.Element | None":
    if raiz is None:
        return None
    for nome in nomes:
        for el in raiz.iter():
            if _local(el.tag) == nome:
                return el
    return None


def _texto(raiz, *nomes: str) -> str | None:
    el = _primeiro(raiz, *nomes)
    return el.text.strip() if el is not None and el.text and el.text.strip() else None


def _dentro_de_ibscbs(raiz, *nomes: str) -> str | None:
    """Procura só dentro dos grupos IBSCBS (vBC, por exemplo, também existe no grupo do ISS)."""
    for grupo in raiz.iter():
        if _local(grupo.tag) == "IBSCBS":
            v = _texto(grupo, *nomes)
            if v is not None:
                return v
    return None


def extrair_xml(conteudo: bytes) -> NotaExtraida | None:
    """None = não é XML de NFS-e reconhecido (vai para revisão). ArquivoRejeitado = XML perigoso ou malformado."""
    if _PROIBIDO_XML.search(conteudo):
        raise ArquivoRejeitado("xml com DOCTYPE/ENTITY não é aceito")
    try:
        raiz = ET.fromstring(conteudo)
    except ET.ParseError as exc:
        raise ArquivoRejeitado("xml malformado") from exc
    inf = _primeiro(raiz, "infNFSe")
    if inf is None:
        return None
    nota = NotaExtraida(layout="xml_nfse_nacional")
    dps = _primeiro(inf, "infDPS")

    def guardar(campo: str, bruto: str | None, conv):
        if bruto is None:
            if campo in OBRIGATORIOS:
                nota.faltando.append(campo)
            return
        try:
            setattr(nota, campo, conv(bruto))
        except (ValueError, ArithmeticError):
            nota.faltando.append(campo)

    def data_iso(v: str) -> date:
        return date.fromisoformat(v[:10])

    def dec(v: str) -> Decimal:
        try:
            return Decimal(v.strip())
        except InvalidOperation as exc:
            raise ValueError(v) from exc

    def municipio(v: str) -> str:
        if not re.fullmatch(r"[0-9]{7}", v):
            raise ValueError(v)
        return v

    if dps is None:
        dps = inf
    digitos_id = re.sub(r"\D", "", inf.get("Id") or "")       # Id="NFS" + chave de 50 dígitos
    guardar("chave_acesso", digitos_id[-50:] or None, str)
    guardar("numero", _texto(inf, "nNFSe"), str)
    guardar("data_emissao", _texto(dps, "dhEmi") or _texto(inf, "dhProc"), data_iso)
    guardar("competencia", _texto(dps, "dCompet"), lambda v: data_iso(v).replace(day=1))
    guardar("municipio_ibge", _texto(inf, "cLocIncid", "cLocalidadeIncid"), municipio)
    prest = _primeiro(dps, "prest")
    if prest is None:
        prest = _primeiro(inf, "emit")
    guardar("cpf_prestador", _texto(prest, "CPF"), lambda v: re.sub(r"\D", "", v))
    guardar("valor_servico", _texto(dps, "vServ"), dec)
    guardar("base_calculo_cbs", _dentro_de_ibscbs(inf, "vBC"), dec)
    guardar("aliquota_cbs_destacada", _dentro_de_ibscbs(inf, "pAliqEfetCBS", "pCBS"), lambda v: dec(v) / Decimal(100))
    guardar("valor_cbs_destacado", _dentro_de_ibscbs(inf, "vCBS"), dec)
    guardar("class_tributaria", _dentro_de_ibscbs(inf, "cClassTrib"), str)
    return nota
