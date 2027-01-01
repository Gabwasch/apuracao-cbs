"""Testes da migration 20261217000100: admin_notas, download auditado, cópia externa, retenção e admin_regras."""
import uuid

import psycopg
import pytest

from conftest import novo_usuario
from test_rls import _enviar, _processar


def _papel(admin, uid, papel):
    admin.execute("insert into privado.papeis values (%s, %s)", (uid, papel))


def _auditoria(admin, alvo, acao):
    return admin.execute("select user_id, detalhes from privado.auditoria where alvo_id = %s and acao = %s "
                         "order by id", (str(alvo), acao)).fetchall()


# --------------------------------------------------------------------------- 1. admin_notas

def test_admin_notas_le_tudo_mas_nao_altera(admin, sessao):
    adm, b = novo_usuario(admin, "Adm"), novo_usuario(admin, "B")
    _papel(admin, adm, "admin_notas")
    doc = _enviar(sessao("authenticated", b))
    _processar(sessao("service_role"), doc)

    s = sessao("authenticated", adm)
    assert s.q("select public.meus_papeis()")[0][0] == ["admin_notas"]
    assert s.q("select count(*) from public.notas where user_id = %s", (b,))[0][0] == 1
    assert s.q("select count(*) from public.documentos where id = %s", (doc,))[0][0] == 1
    assert s.q("select nome from public.perfis where user_id = %s", (b,))[0][0] == "B"
    # só leitura
    s.q("update public.perfis set nome = 'x' where user_id = %s", (b,))
    assert admin.execute("select nome from public.perfis where user_id = %s", (b,)).fetchone()[0] == "B"
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        s.q("update public.notas set numero = '9' where user_id = %s", (b,))
    with pytest.raises(psycopg.errors.RaiseException, match="não encontrada"):
        s.q("select public.informar_valor_receita(%s, 1)", (uuid.uuid4(),))


def test_advogado_comum_continua_isolado(admin, sessao):
    a, b = novo_usuario(admin, "A"), novo_usuario(admin, "B")
    doc = _enviar(sessao("authenticated", b))
    _processar(sessao("service_role"), doc)
    sa = sessao("authenticated", a)
    assert sa.q("select public.meus_papeis()")[0][0] == []
    assert sa.q("select count(*) from public.notas")[0][0] == 0
    with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
        sa.q("select * from public.admin_listar_perfis()")


def test_admin_regras_nao_ganha_leitura_de_notas(admin, sessao):
    adm, b = novo_usuario(admin, "Adm"), novo_usuario(admin, "B")
    _papel(admin, adm, "admin_regras")
    doc = _enviar(sessao("authenticated", b))
    _processar(sessao("service_role"), doc)
    s = sessao("authenticated", adm)
    assert s.q("select count(*) from public.notas")[0][0] == 0
    nomes = [r[0] for r in s.q("select nome from public.admin_listar_perfis()")]
    assert "B" in nomes


# --------------------------------------------------------------------------- 2. download auditado

def test_dono_baixa_e_fica_na_auditoria(admin, sessao):
    a = novo_usuario(admin, "A")
    sa = sessao("authenticated", a)
    doc = _enviar(sa)
    caminho, tem_copia = sa.q("select * from public.autorizar_download(%s)", (doc,))[0]
    assert caminho == f"{a}/{doc}.pdf" and tem_copia is False
    (uid, det), = _auditoria(admin, doc, "download")
    assert uid == a and det["papel"] == "dono"


def test_outro_advogado_nao_baixa(admin, sessao):
    a, b = novo_usuario(admin, "A"), novo_usuario(admin, "B")
    doc = _enviar(sessao("authenticated", b))
    with pytest.raises(psycopg.errors.RaiseException, match="não encontrado"):
        sessao("authenticated", a).q("select * from public.autorizar_download(%s)", (doc,))
    assert _auditoria(admin, doc, "download") == []


def test_admin_notas_baixa_so_com_motivo_da_lista(admin, sessao):
    adm, b = novo_usuario(admin, "Adm"), novo_usuario(admin, "B")
    _papel(admin, adm, "admin_notas")
    doc = _enviar(sessao("authenticated", b))
    s = sessao("authenticated", adm)
    with pytest.raises(psycopg.errors.RaiseException, match="motivo"):
        s.q("select * from public.autorizar_download(%s)", (doc,))
    with pytest.raises(psycopg.errors.RaiseException, match="motivo"):
        s.q("select * from public.autorizar_download(%s, 'curiosidade')", (doc,))
    with pytest.raises(psycopg.errors.RaiseException, match="chamado"):
        s.q("select * from public.autorizar_download(%s, 'conferencia', 'abc')", (doc,))
    s.q("select * from public.autorizar_download(%s, 'conferencia', '4242')", (doc,))
    (uid, det), = _auditoria(admin, doc, "download")
    assert uid == adm and det["papel"] == "admin_notas" and det["chamado"] == "4242"
    assert det["dono"] == str(b)


def test_arquivo_removido_nao_e_entregue(admin, sessao):
    a = novo_usuario(admin, "A")
    sa = sessao("authenticated", a)
    doc = _enviar(sa)
    sessao("service_role").q("select public.worker_marcar_arquivo_removido(%s, 'antivirus')", (doc,))
    with pytest.raises(psycopg.errors.RaiseException, match="indisponível"):
        sa.q("select * from public.autorizar_download(%s)", (doc,))
    assert len(_auditoria(admin, doc, "arquivo_removido")) == 1


# --------------------------------------------------------------------------- 3. cópia externa e restauração

def test_copia_externa_e_restauracao(admin, sessao):
    a = novo_usuario(admin, "A")
    sa, svc = sessao("authenticated", a), sessao("service_role")
    doc = _enviar(sa)
    pend = [r[0] for r in svc.q("select id from public.worker_pendentes_copia(200)")]
    assert doc not in pend                       # ainda não passou pelo antivírus/processamento
    _processar(svc, doc)
    assert doc in [r[0] for r in svc.q("select id from public.worker_pendentes_copia(200)")]

    # sem cópia não há o que restaurar
    assert svc.q("select public.worker_solicitar_restauracao(%s)", (doc,))[0][0] is False
    svc.q("select public.worker_registrar_copia(%s, 'item-123')", (doc,))
    assert doc not in [r[0] for r in svc.q("select id from public.worker_pendentes_copia(200)")]
    assert sa.q("select tem_copia from public.autorizar_download(%s)", (doc,))[0][0] is True

    assert svc.q("select public.worker_solicitar_restauracao(%s)", (doc,))[0][0] is True
    assert doc in [r[0] for r in svc.q("select id from public.worker_pegar_restauracoes(100)")]
    svc.q("select public.worker_concluir_restauracao(%s, true)", (doc,))
    assert doc not in [r[0] for r in svc.q("select id from public.worker_pegar_restauracoes(100)")]
    assert [d["ok"] for _, d in _auditoria(admin, doc, "restauracao")] == [True]


def test_advogado_nao_executa_funcoes_de_copia_e_retencao(admin, sessao):
    sa = sessao("authenticated", novo_usuario(admin, "A"))
    for chamada in ("select public.worker_pendentes_copia(1)",
                    "select public.worker_registrar_copia(gen_random_uuid(), 'x')",
                    "select public.worker_solicitar_restauracao(gen_random_uuid())",
                    "select public.worker_vencidos(current_date, 1)",
                    "select public.worker_eliminar_documento(gen_random_uuid())",
                    "select public.worker_sinais_vida()"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            sa.q(chamada)


# --------------------------------------------------------------------------- retenção

def test_eliminacao_apaga_documento_e_nota_e_audita(admin, sessao):
    a = novo_usuario(admin, "A")
    sa, svc = sessao("authenticated", a), sessao("service_role")
    doc = _enviar(sa)
    nota = _processar(svc, doc)
    admin.execute("update public.documentos set eliminar_em = current_date - 1 where id = %s", (doc,))
    assert doc in [r[0] for r in svc.q("select id from public.worker_vencidos(current_date, 1000)")]
    svc.q("select public.worker_eliminar_documento(%s)", (doc,))
    assert admin.execute("select count(*) from public.documentos where id = %s", (doc,)).fetchone()[0] == 0
    assert admin.execute("select count(*) from public.notas where id = %s", (nota,)).fetchone()[0] == 0
    (uid, det), = _auditoria(admin, doc, "eliminacao")
    assert uid == a and det == {}


# --------------------------------------------------------------------------- admin_regras

def test_admin_regras_cadastra_e_encerra_vigencias(admin, sessao):
    adm = novo_usuario(admin, "Adm")
    _papel(admin, adm, "admin_regras")
    s = sessao("authenticated", adm)
    rid = s.q("select public.admin_cadastrar_regra('redutor_advocacia', 0.3, '2095-01-01', null, 'teste')")[0][0]
    with pytest.raises(psycopg.errors.ExclusionViolation):
        s.q("select public.admin_cadastrar_regra('redutor_advocacia', 0.4, '2096-01-01', null, 'teste')")
    s.q("select public.admin_encerrar_vigencia('regra', %s, '2095-12-31')", (rid,))
    s.q("select public.admin_cadastrar_regra('redutor_advocacia', 0.4, '2096-01-01', null, 'teste')")
    with pytest.raises(psycopg.errors.RaiseException, match="desconhecida"):
        s.q("select public.admin_cadastrar_regra('outra', 0.1, '2095-01-01', null, 'x')")
    cid = s.q("select public.admin_cadastrar_classificacao('000777', 'teste', '2095-01-01', null)")[0][0]
    assert cid
    regras = s.q("select public.admin_listar_regras()")[0][0]
    assert any(r["chave"] == "redutor_advocacia" and r["vigencia_inicio"] == "2096-01-01" for r in regras["regras"])
    assert any(c["codigo"] == "000777" for c in regras["classificacoes"])
    assert all("cadastrada_por" not in x for x in regras["aliquotas"] + regras["regras"])


def test_quem_nao_e_admin_regras_nao_mexe_nas_regras(admin, sessao):
    adm = novo_usuario(admin, "AdmNotas")
    _papel(admin, adm, "admin_notas")
    s = sessao("authenticated", adm)
    for chamada in ("select public.admin_listar_regras()",
                    "select public.admin_cadastrar_regra('redutor_advocacia', 0.3, '2097-01-01', null, 'x')",
                    "select public.admin_cadastrar_classificacao('000001', null, '2097-01-01', null)",
                    "select public.admin_encerrar_vigencia('regra', 1, '2097-01-01')"):
        with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
            s.q(chamada)
