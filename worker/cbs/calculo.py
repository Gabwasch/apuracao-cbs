"""Regras de cálculo e conferência da CBS (v1: só notas emitidas pelo advogado, sem créditos).

Nada de alíquota fixa no código: os parâmetros vêm de privado.aliquotas/regras/classificacoes_validas
(cadastrados pela área tributária, com fonte legal) via public.worker_parametros(competência).

CBS esperada = base × alíquota vigente × (1 − redutor), 2 casas.
Redutor de 30% (art. 127 da LC 214/2025) só com perfis.redutor_art127 = sim (OAB regular).
Arredondamento: ROUND_HALF_UP por padrão — A CONFIRMAR com a área tributária (parâmetro).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal

INICIO_COBRANCA = date(2027, 1, 1)
TOLERANCIA = Decimal("0.01")
CENTAVO = Decimal("0.01")
MODOS_ARREDONDAMENTO = {"half_up": ROUND_HALF_UP, "half_even": ROUND_HALF_EVEN}


@dataclass(frozen=True)
class Parametros:
    competencia: date
    aliquota: Decimal | None
    redutor_advocacia: Decimal | None
    classificacoes: frozenset[str]
    arredondamento: str = "half_up"
    aliquota_fonte: str | None = None

    @classmethod
    def do_banco(cls, competencia: date, dados: dict, arredondamento: str = "half_up") -> "Parametros":
        return cls(
            competencia=competencia,
            aliquota=Decimal(str(dados["aliquota"])) if dados.get("aliquota") is not None else None,
            redutor_advocacia=(Decimal(str(dados["redutor_advocacia"]))
                               if dados.get("redutor_advocacia") is not None else None),
            classificacoes=frozenset(dados.get("classificacoes") or []),
            arredondamento=arredondamento,
            aliquota_fonte=dados.get("aliquota_fonte"),
        )


@dataclass(frozen=True)
class Perfil:
    redutor_art127: bool
    nanoempreendedor: bool


@dataclass(frozen=True)
class Conferencia:
    status: str                    # ok | divergente | revisao
    valor_cbs_esperado: Decimal | None
    divergencias: list[dict]
    entra_na_apuracao: bool


def arredondar(valor: Decimal, modo: str = "half_up") -> Decimal:
    return valor.quantize(CENTAVO, rounding=MODOS_ARREDONDAMENTO[modo])


def cbs_esperada(base: Decimal, p: Parametros, perfil: Perfil) -> Decimal:
    if p.aliquota is None:
        raise ValueError("sem alíquota vigente cadastrada para a competência")
    redutor = Decimal(0)
    if perfil.redutor_art127:
        if p.redutor_advocacia is None:
            raise ValueError("sem redutor da advocacia cadastrado para a competência")
        redutor = p.redutor_advocacia
    return arredondar(base * p.aliquota * (Decimal(1) - redutor), p.arredondamento)


def aliquota_efetiva(p: Parametros, perfil: Perfil) -> Decimal:
    red = p.redutor_advocacia if (perfil.redutor_art127 and p.redutor_advocacia is not None) else Decimal(0)
    return p.aliquota * (Decimal(1) - red)


def conferir(*, competencia: date, base: Decimal, aliquota_destacada: Decimal, valor_destacado: Decimal,
             class_tributaria: str | None, p: Parametros, perfil: Perfil) -> Conferencia:
    entra = competencia >= INICIO_COBRANCA
    if not entra:
        # antes da cobrança não há o que conferir nem apurar: só registra a nota, sem mandar para revisão
        return Conferencia("ok", None, [{"tipo": "fora_do_periodo",
                           "mensagem": "competência anterior a jan/2027: a CBS ainda não é cobrada; "
                                       "a nota não entra na apuração"}], False)
    if p.aliquota is None:
        return Conferencia("revisao", None, [{"tipo": "sem_parametros",
                           "mensagem": "sem alíquota cadastrada para a competência"}], entra)
    try:
        esperado = cbs_esperada(base, p, perfil)
    except ValueError as exc:
        return Conferencia("revisao", None, [{"tipo": "sem_parametros", "mensagem": str(exc)}], entra)

    divergencias: list[dict] = []
    if abs(valor_destacado - esperado) > TOLERANCIA:
        divergencias.append({"tipo": "valor_cbs", "destacado": str(valor_destacado), "esperado": str(esperado),
                             "mensagem": "CBS destacada difere da esperada em mais de R$ 0,01"})
    # Alíquota destacada pode vir nominal ou efetiva (com redutor); aceita qualquer uma das duas.
    efetiva = aliquota_efetiva(p, perfil)
    if min(abs(aliquota_destacada - p.aliquota), abs(aliquota_destacada - efetiva)) > Decimal("0.000001"):
        divergencias.append({"tipo": "aliquota", "destacada": str(aliquota_destacada),
                             "esperada": str(efetiva), "mensagem": "alíquota destacada difere da esperada"})
    if not class_tributaria or class_tributaria not in p.classificacoes:
        divergencias.append({"tipo": "classificacao", "destacada": class_tributaria,
                             "mensagem": "classificação tributária fora da lista válida para advocacia"})
    return Conferencia("divergente" if divergencias else "ok", esperado, divergencias, entra)


# --------------------------------------------------------------------------- apuração do mês

@dataclass(frozen=True)
class NotaApurada:
    nota_id: str
    chave_acesso: str
    numero: str
    data_emissao: date
    competencia: date
    base_calculo_cbs: Decimal
    valor_cbs_destacado: Decimal
    valor_cbs_esperado: Decimal | None
    status_conferencia: str


def apurar(competencia: date, notas: list[NotaApurada], p: Parametros, perfil: Perfil,
           versao_regras: str, gerado_em: str) -> dict:
    """Monta totais + memória de cálculo (JSON determinístico) + hash sha256 da memória."""
    validas = sorted((n for n in notas if n.competencia == competencia and competencia >= INICIO_COBRANCA),
                     key=lambda n: (n.data_emissao, n.numero))
    total_dest = sum((n.valor_cbs_destacado for n in validas), Decimal("0.00"))
    total_esp = sum((n.valor_cbs_esperado or Decimal(0) for n in validas), Decimal("0.00"))
    memoria = {
        "competencia": competencia.isoformat(),
        "gerado_em": gerado_em,
        "versao_regras": versao_regras,
        "parametros": {
            "aliquota": str(p.aliquota) if p.aliquota is not None else None,
            "aliquota_fonte": p.aliquota_fonte,
            "redutor_advocacia": str(p.redutor_advocacia) if p.redutor_advocacia is not None else None,
            "redutor_aplicado": perfil.redutor_art127,
            "arredondamento": p.arredondamento,
        },
        "nanoempreendedor": perfil.nanoempreendedor,
        "notas": [{
            "nota_id": n.nota_id, "chave_acesso": n.chave_acesso, "numero": n.numero,
            "data_emissao": n.data_emissao.isoformat(), "base_calculo_cbs": str(n.base_calculo_cbs),
            "valor_cbs_destacado": str(n.valor_cbs_destacado),
            "valor_cbs_esperado": str(n.valor_cbs_esperado) if n.valor_cbs_esperado is not None else None,
            "status_conferencia": n.status_conferencia,
        } for n in validas],
        "totais": {"qtd_notas": len(validas), "cbs_destacado": str(total_dest), "cbs_esperado": str(total_esp),
                   "diferenca_destacado_esperado": str(total_dest - total_esp)},
    }
    serial = json.dumps(memoria, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {
        "qtd_notas": len(validas),
        "total_cbs_destacado": total_dest,
        "total_cbs_esperado": total_esp,
        "memoria_calculo": memoria,
        "memoria_hash": hashlib.sha256(serial.encode("utf-8")).hexdigest(),
        "mostrar_valor_a_pagar": not perfil.nanoempreendedor,
    }
