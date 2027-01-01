"""Processa UM documento: bytes do pdf ou do xml da NFS-e -> resultado pronto para public.worker_gravar_resultado.

Puro (sem rede): antivírus e parâmetros entram por injeção, para testar sem ClamAV/Supabase.
O pdf e o texto ficam só na memória desta função e não são logados.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Callable, Protocol

from .calculo import Parametros, Perfil, conferir
from .documentos_fiscais import ler_chave
from .extracao import NotaExtraida, extrair_campos, extrair_xml, ler_texto
from .validacao import ArquivoRejeitado, validar_bytes


class Antivirus(Protocol):
    def escanear(self, conteudo: bytes) -> str | None:
        """None = limpo; texto = nome da ameaça. Levanta exceção se o antivírus estiver indisponível."""


@dataclass
class Resultado:
    status: str                      # processado | revisao | rejeitado
    motivo: str | None
    nota: dict | None
    sha256: str | None = None
    infectado: bool = False


def _revisao(motivo: str, nota: NotaExtraida | None = None, sha=None) -> Resultado:
    dados = _nota_para_banco(nota, None) if nota else None
    if dados is not None:
        dados.update(status_conferencia="revisao", divergencias=[{"tipo": "revisao", "mensagem": motivo}])
    return Resultado("revisao", motivo, dados, sha)


def _nota_para_banco(n: NotaExtraida, conf) -> dict:
    def s(v):
        return None if v is None else (v.isoformat() if isinstance(v, date) else str(v))
    return {
        "chave_acesso": n.chave_acesso, "numero": n.numero, "data_emissao": s(n.data_emissao),
        "competencia": s(n.competencia), "municipio_ibge": n.municipio_ibge,
        "valor_servico": s(n.valor_servico), "base_calculo_cbs": s(n.base_calculo_cbs),
        "aliquota_cbs_destacada": s(n.aliquota_cbs_destacada), "valor_cbs_destacado": s(n.valor_cbs_destacado),
        "class_tributaria": n.class_tributaria,
        "valor_cbs_esperado": s(conf.valor_cbs_esperado) if conf else None,
        "status_conferencia": conf.status if conf else "revisao",
        "divergencias": conf.divergencias if conf else [],
    }


def processar(conteudo: bytes, *, cpf_usuario: str, perfil: Perfil, antivirus: Antivirus,
              parametros_de: Callable[[date], Parametros],
              sha256_informado: str | None = None,
              ler: Callable[[bytes], str] = ler_texto) -> Resultado:
    # 1. arquivo: assinatura, tamanho
    try:
        arq = validar_bytes(conteudo)
    except ArquivoRejeitado as exc:
        return Resultado("rejeitado", str(exc), None)
    if sha256_informado and sha256_informado != arq.sha256:
        return Resultado("rejeitado", "arquivo diferente do registrado no envio", None, arq.sha256)

    # 2. antivírus ANTES de abrir o conteúdo
    ameaca = antivirus.escanear(conteudo)
    if ameaca:
        return Resultado("rejeitado", "arquivo bloqueado pelo antivírus", None, arq.sha256, infectado=True)

    # 3 e 4. campos: XML já vem estruturado; PDF passa pela leitura de texto (subprocesso com tempo limite)
    if arq.formato == "xml":
        try:
            nota = extrair_xml(conteudo)
        except ArquivoRejeitado as exc:
            return Resultado("rejeitado", str(exc), None, arq.sha256)
        if nota is None:
            return _revisao("xml não é de NFS-e do padrão nacional", sha=arq.sha256)
    else:
        try:
            texto = ler(conteudo)
        except ArquivoRejeitado as exc:
            return Resultado("rejeitado", str(exc), None, arq.sha256)
        if not texto.strip():
            return _revisao("pdf sem texto (escaneado): OCR local pendente", sha=arq.sha256)
        nota = extrair_campos(texto)
        if nota is None:
            return _revisao("layout de nota não reconhecido", sha=arq.sha256)
    if nota.faltando:
        return _revisao("campos não encontrados: " + ", ".join(sorted(set(nota.faltando))), nota, arq.sha256)

    # 5. validações da nota
    try:
        chave = ler_chave(nota.chave_acesso)
    except ValueError as exc:
        return _revisao(str(exc), nota, arq.sha256)
    cpf_nota = nota.cpf_prestador or chave.cpf_prestador
    if cpf_nota != cpf_usuario or (chave.cpf_prestador and chave.cpf_prestador != cpf_usuario):
        return Resultado("rejeitado", "nota de outro prestador", None, arq.sha256)

    # 6. conferência da CBS
    conf = conferir(competencia=nota.competencia, base=nota.base_calculo_cbs,
                    aliquota_destacada=nota.aliquota_cbs_destacada, valor_destacado=nota.valor_cbs_destacado,
                    class_tributaria=nota.class_tributaria, p=parametros_de(nota.competencia), perfil=perfil)
    status_doc = "revisao" if conf.status == "revisao" else "processado"
    return Resultado(status_doc, None, _nota_para_banco(nota, conf), arq.sha256)


CAMPOS_OBRIGATORIOS = ("chave_acesso", "competencia", "base_calculo_cbs", "aliquota_cbs_destacada",
                       "valor_cbs_destacado")


def reconferir(nota: dict, *, cpf_usuario: str, perfil: Perfil,
               parametros_de: Callable[[date], Parametros]) -> Resultado:
    """Nota corrigida à mão pelo advogado (estava em revisão): confere de novo a partir dos campos
    gravados, SEM reler o pdf (reler apagaria a correção)."""
    def dec(v):
        return None if v in (None, "") else Decimal(str(v))

    def data(v):
        return None if not v else date.fromisoformat(str(v)[:10])

    campos = {k: nota.get(k) for k in ("chave_acesso", "numero", "data_emissao", "competencia", "municipio_ibge",
                                       "valor_servico", "base_calculo_cbs", "aliquota_cbs_destacada",
                                       "valor_cbs_destacado", "class_tributaria")}
    campos = {k: (None if v is None else str(v)) for k, v in campos.items()}

    def revisao(motivo: str) -> Resultado:
        return Resultado("revisao", motivo, {**campos, "valor_cbs_esperado": None, "status_conferencia": "revisao",
                                             "divergencias": [{"tipo": "revisao", "mensagem": motivo}]})

    faltando = [k for k in CAMPOS_OBRIGATORIOS if not campos.get(k)]
    if faltando:
        return revisao("campos não preenchidos: " + ", ".join(faltando))
    try:
        chave = ler_chave(campos["chave_acesso"])
    except ValueError as exc:
        return revisao(str(exc))
    if chave.cpf_prestador and chave.cpf_prestador != cpf_usuario:
        return Resultado("rejeitado", "nota de outro prestador", None)

    competencia = data(campos["competencia"]).replace(day=1)
    conf = conferir(competencia=competencia, base=dec(campos["base_calculo_cbs"]),
                    aliquota_destacada=dec(campos["aliquota_cbs_destacada"]),
                    valor_destacado=dec(campos["valor_cbs_destacado"]),
                    class_tributaria=campos["class_tributaria"], p=parametros_de(competencia), perfil=perfil)
    return Resultado("revisao" if conf.status == "revisao" else "processado", None, {
        **campos, "competencia": competencia.isoformat(),
        "valor_cbs_esperado": None if conf.valor_cbs_esperado is None else str(conf.valor_cbs_esperado),
        "status_conferencia": conf.status, "divergencias": conf.divergencias})
