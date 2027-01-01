"""Validação do arquivo antes de qualquer leitura de conteúdo (depois do antivírus)."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

LIMITE_BYTES = 5 * 1024 * 1024
LIMITE_PAGINAS = 10


class ArquivoRejeitado(Exception):
    """Rejeição definitiva: o motivo é mostrado ao advogado."""


@dataclass(frozen=True)
class ArquivoValido:
    sha256: str
    tamanho: int
    formato: str = "pdf"        # pdf | xml (pela assinatura do conteúdo, não pela extensão)


def formato_do_conteudo(conteudo: bytes) -> str | None:
    if conteudo.startswith(b"%PDF-"):
        return "pdf"
    inicio = conteudo[:64].removeprefix(b"\xef\xbb\xbf").lstrip()   # BOM UTF-8 e espaços
    return "xml" if inicio.startswith(b"<") else None


def validar_bytes(conteudo: bytes) -> ArquivoValido:
    if not conteudo:
        raise ArquivoRejeitado("arquivo vazio")
    if len(conteudo) > LIMITE_BYTES:
        raise ArquivoRejeitado("arquivo acima de 5 MB")
    formato = formato_do_conteudo(conteudo)
    if formato is None:
        raise ArquivoRejeitado("o arquivo não é um pdf nem um xml de NFS-e")
    return ArquivoValido(hashlib.sha256(conteudo).hexdigest(), len(conteudo), formato)
