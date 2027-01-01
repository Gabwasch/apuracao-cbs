"""Validações de identificadores: CPF e chave de acesso da NFS-e (padrão nacional, 50 posições).

Estrutura da chave usada aqui (conferir com o leiaute oficial da NFS-e Nacional quando a amostra real chegar):
  cMun(7) + ambGer(1) + tpInsc(1) + inscFed(14) + nNFSe(13) + AAMM(4) + cNum(9) + DV(1) = 50
DV: módulo 11 com pesos 2..9 da direita para a esquerda; resto 0 ou 1 => DV 0.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_SO_DIGITOS = re.compile(r"\D")


def so_digitos(valor: str) -> str:
    return _SO_DIGITOS.sub("", valor or "")


def cpf_valido(cpf: str) -> bool:
    d = so_digitos(cpf)
    if len(d) != 11 or d == d[0] * 11:
        return False
    for n in (9, 10):
        soma = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        dv = (soma * 10) % 11 % 10
        if dv != int(d[n]):
            return False
    return True


def dv_mod11(numero: str) -> int:
    soma, peso = 0, 2
    for c in reversed(numero):
        soma += int(c) * peso
        peso = 2 if peso == 9 else peso + 1
    resto = soma % 11
    return 0 if resto in (0, 1) else 11 - resto


@dataclass(frozen=True)
class ChaveNFSe:
    municipio_ibge: str
    ambiente: str
    tipo_inscricao: str      # 1 = CPF, 2 = CNPJ
    inscricao: str           # 14 posições (CPF vem com zeros à esquerda)
    numero: str
    ano_mes: str             # AAMM
    codigo: str
    dv: str

    @property
    def cpf_prestador(self) -> str | None:
        return self.inscricao[-11:] if self.tipo_inscricao == "1" else None


def ler_chave(chave: str) -> ChaveNFSe:
    """Valida tamanho, dígitos e DV. Levanta ValueError com o motivo em português."""
    c = so_digitos(chave)
    if len(c) != 50:
        raise ValueError(f"chave de acesso com {len(c)} dígitos (esperado 50)")
    if dv_mod11(c[:49]) != int(c[49]):
        raise ValueError("dígito verificador da chave de acesso não confere")
    return ChaveNFSe(c[0:7], c[7], c[8], c[9:23], c[23:36], c[36:40], c[40:49], c[49])


def montar_chave(municipio: str, ambiente: str, tipo_insc: str, inscricao: str,
                 numero: int, ano_mes: str, codigo: int) -> str:
    """Usado só para gerar dados de teste."""
    base = f"{municipio:0>7}{ambiente}{tipo_insc}{inscricao:0>14}{numero:013d}{ano_mes}{codigo:09d}"
    return base + str(dv_mod11(base))
