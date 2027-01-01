"""Testes da migration 20261221000100: papel admin_valores (Departamento Pessoal) e competência esperada."""
from datetime import date

import psycopg
import pytest
from psycopg.types.json import Jsonb

from conftest import novo_usuario
from test_rls import _enviar, _processar


def _papel(admin, uid, papel):
    admin.execute("insert into privado.papeis values (%s, %s)", (uid, papel))


def test_admin_valores_lanca_valor_e_ve_situacao_mas_nao_le_notas(admin, sessao):
    dp, b = novo_usuario(admin, "DP"), novo_usuario(admin, "B")
    _papel(admin, dp, "admin_valores")
    doc = _enviar(sessao("authenticated", b))
    _processar(sessao("service_role"), doc)

    s = sessao("authenticated", dp)
    assert s.q("select public.meus_papeis()")[0][0] == ["admin_valores"]
    assert s.q("select public.admin_informar_valores('2027-01-01', %s)",
               (Jsonb([{"user_id": str(b), "valor": 1500.5}]),))[0][0] == 1
    linhas = {r[0]: r[1:] for r in s.q(
        "select user_id, nome, valor from public.admin_situacao_envios('2027-01-01')")}
    assert linhas[b] == ("B", 1500.5)
    assert s.q("select count(*) from public.valores_previstos where user_id = %s", (b,))[0][0] == 1
    assert s.q("select count(*) from public.admin_listar_feriados(2027)")[0][0] > 0

    # nada do conteúdo das notas
    for tabela in ("notas", "documentos", "apuracoes", "perfis"):
        assert s.q(f"select count(*) from public.{tabela} where user_id = %s", (b,))[0][0] == 0
    with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
        s.q("select * from public.admin_listar_perfis()")


def test_quem_nao_tem_papel_de_valores_continua_barrado(admin, sessao):
    regras, a = novo_usuario(admin, "Regras"), novo_usuario(admin, "A")
    _papel(admin, regras, "admin_regras")
    for quem in (a, regras):
        s = sessao("authenticated", quem)
        with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
            s.q("select public.admin_informar_valores('2027-01-01', %s)", (Jsonb([{"user_id": str(a), "valor": 1}]),))
    with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
        sessao("authenticated", a).q("select * from public.admin_situacao_envios('2027-01-01')")


def test_papel_desconhecido_e_barrado(admin):
    u = novo_usuario(admin, "X")
    with pytest.raises(psycopg.errors.CheckViolation):
        _papel(admin, u, "admin_tudo")


def test_competencia_esperada_e_a_do_mes_anterior(admin, sessao):
    a = novo_usuario(admin, "A")
    sa, svc = sessao("authenticated", a), sessao("service_role")
    certo = _enviar(sa)
    _processar(svc, certo, competencia="2026-12-01")
    admin.execute("update public.documentos set enviado_em = '2027-01-04 10:00:00-03' where id = %s", (certo,))

    sit = sa.q("select competencia_esperada, outra_competencia, situacao "
               "from public.minha_situacao_envio('2027-01-01')")[0]
    assert sit == (date(2026, 12, 1), 0, "enviado")

    errado = _enviar(sa)
    _processar(svc, errado, competencia="2027-01-01")
    admin.execute("update public.documentos set enviado_em = '2027-01-05 10:00:00-03' where id = %s", (errado,))
    assert sa.q("select outra_competencia from public.minha_situacao_envio('2027-01-01')")[0][0] == 1
    # notas enviadas em outro mês não contam
    assert sa.q("select outra_competencia from public.minha_situacao_envio('2027-02-01')")[0][0] == 0
