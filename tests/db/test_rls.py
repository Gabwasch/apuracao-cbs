"""Testes de isolamento (RLS), permissões e regras do banco.

Critério de aceite: o advogado A não lê, não altera e não baixa nada do advogado B.
"""
import hashlib
import uuid

import psycopg
import pytest
from psycopg.types.json import Jsonb

from conftest import novo_usuario


def _sha(texto: str) -> str:
    return hashlib.sha256(texto.encode()).hexdigest()


def _enviar(s, doc_id=None, conteudo=None):
    doc_id = doc_id or uuid.uuid4()
    s.q("insert into public.documentos (id, sha256, tamanho_bytes, caminho_storage) values (%s, %s, 1000, 'x')",
        (doc_id, _sha(conteudo or str(doc_id))))
    return doc_id


def _processar(svc, doc_id, competencia="2027-01-01", chave=None, status_conf="ok", destacado="100.00"):
    linhas = svc.q("select id from public.worker_pegar_documento('w1')")
    assert linhas and linhas[0][0] == doc_id
    nota = {
        "chave_acesso": chave or f"{uuid.uuid4().int % 10**50:050d}",
        "numero": "1", "data_emissao": competencia, "competencia": competencia,
        "valor_servico": "1000.00", "base_calculo_cbs": "1000.00",
        "aliquota_cbs_destacada": "0.088", "valor_cbs_destacado": destacado,
        "valor_cbs_esperado": "61.60", "status_conferencia": status_conf, "divergencias": [],
    }
    return svc.q("select public.worker_gravar_resultado(%s, 'processado', null, %s, null)",
                 (doc_id, Jsonb(nota)))[0][0]


# --------------------------------------------------------------------------- isolamento A x B

def test_a_nao_ve_nada_de_b(admin, sessao):
    a, b = novo_usuario(admin, "A"), novo_usuario(admin, "B")
    sb = sessao("authenticated", b)
    doc_b = _enviar(sb)
    svc = sessao("service_role")
    _processar(svc, doc_b)
    svc.q("select * from public.worker_gravar_apuracao(%s, '2027-01-01', 1, 88, 61.6, '{}', %s, false)",
          (b, "0" * 64))

    sa = sessao("authenticated", a)
    for tabela in ("perfis", "documentos", "notas", "apuracoes"):
        linhas = sa.q(f"select user_id from public.{tabela}")
        assert all(l[0] == a for l in linhas), tabela
    assert sa.q("select count(*) from public.documentos where id = %s", (doc_b,))[0][0] == 0


def test_a_nao_altera_dados_de_b(admin, sessao):
    a, b = novo_usuario(admin, "A"), novo_usuario(admin, "B")
    sa = sessao("authenticated", a)
    sa.q("update public.perfis set nome = 'invadido' where user_id = %s", (b,))
    nome_b = admin.execute("select nome from public.perfis where user_id = %s", (b,)).fetchone()[0]
    assert nome_b == "B"


def test_nao_altera_status_nem_marcacoes_tributarias(admin, sessao):
    a = novo_usuario(admin, "A")
    sa = sessao("authenticated", a)
    doc = _enviar(sa)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sa.q("update public.documentos set status = 'processado' where id = %s", (doc,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sa.q("update public.perfis set redutor_art127 = true where user_id = %s", (a,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sa.q("update public.perfis set ativo = true where user_id = %s", (a,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sa.q("delete from public.documentos where id = %s", (doc,))


def test_upload_forca_dono_caminho_e_status(admin, sessao):
    a, b = novo_usuario(admin, "A"), novo_usuario(admin, "B")
    sa = sessao("authenticated", a)
    doc = _enviar(sa)
    user_id, caminho, status = admin.execute(
        "select user_id, caminho_storage, status from public.documentos where id = %s", (doc,)).fetchone()
    assert user_id == a and caminho == f"{a}/{doc}.pdf" and status == "pendente"
    # não dá para escolher o dono nem o status
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sa.q("insert into public.documentos (id, user_id, sha256, tamanho_bytes, caminho_storage) "
             "values (%s, %s, %s, 10, 'x')", (uuid.uuid4(), b, _sha("z")))


def test_mesmo_arquivo_duas_vezes_conta_uma(admin, sessao):
    a = novo_usuario(admin, "A")
    sa = sessao("authenticated", a)
    _enviar(sa, conteudo="mesmo-pdf")
    with pytest.raises(psycopg.errors.UniqueViolation):
        _enviar(sa, conteudo="mesmo-pdf")


def test_sem_aceite_do_termo_nao_envia(admin, sessao):
    a = novo_usuario(admin, "A", ativo=False)
    sa = sessao("authenticated", a)
    with pytest.raises(psycopg.errors.RaiseException, match="termo"):
        _enviar(sa)
    sa.q("select public.aceitar_termo('v1')")
    _enviar(sa)
    acoes = [r[0] for r in admin.execute(
        "select acao from privado.auditoria where user_id = %s order by id", (a,)).fetchall()]
    assert acoes[:2] == ["aceite_termo", "upload"]


# --------------------------------------------------------------------------- storage

def test_storage_so_na_propria_pasta_e_sem_leitura(admin, sessao):
    a, b = novo_usuario(admin, "A"), novo_usuario(admin, "B")
    sa, sb = sessao("authenticated", a), sessao("authenticated", b)
    doc_a = _enviar(sa)
    doc_b = _enviar(sb)
    sa.q("insert into storage.objects (bucket_id, name) values ('notas', %s)", (f"{a}/{doc_a}.pdf",))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # RLS: pasta de B
        sa.q("insert into storage.objects (bucket_id, name) values ('notas', %s)", (f"{b}/{doc_b}.pdf",))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # arquivo não registrado
        sa.q("insert into storage.objects (bucket_id, name) values ('notas', %s)", (f"{a}/{uuid.uuid4()}.pdf",))
    assert sa.q("select count(*) from storage.objects")[0][0] == 0  # sem leitura direta
    assert sb.q("select count(*) from storage.objects")[0][0] == 0


# --------------------------------------------------------------------------- funções

def test_advogado_nao_executa_funcoes_do_worker(admin, sessao):
    sa = sessao("authenticated", novo_usuario(admin, "A"))
    for chamada in ("select public.worker_pegar_documento('x')",
                    "select public.worker_parametros('2027-01-01')"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            sa.q(chamada)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sa.q("select * from privado.auditoria")


def test_anon_nao_le_nada(admin, sessao):
    novo_usuario(admin, "A")
    s = sessao("anon")
    for tabela in ("perfis", "documentos", "notas", "apuracoes"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            s.q(f"select * from public.{tabela}")


def test_auditoria_imutavel_ate_para_superusuario(admin):
    admin.execute("insert into privado.auditoria (acao, alvo_id) values ('login', 'x')")
    with pytest.raises(psycopg.errors.RaiseException, match="imutável"):
        admin.execute("update privado.auditoria set alvo_id = 'y'")
    with pytest.raises(psycopg.errors.RaiseException, match="imutável"):
        admin.execute("delete from privado.auditoria")
    with pytest.raises(psycopg.errors.RaiseException, match="imutável"):
        admin.execute("truncate privado.auditoria")


def test_aliquotas_sem_vigencia_sobreposta(admin):
    admin.execute("insert into privado.aliquotas (tributo, vigencia_inicio, vigencia_fim, aliquota, fonte_legal) "
                  "values ('CBS', '2090-01-01', '2090-12-31', 0.088, 'teste')")
    with pytest.raises(psycopg.errors.ExclusionViolation):
        admin.execute("insert into privado.aliquotas (tributo, vigencia_inicio, aliquota, fonte_legal) "
                      "values ('CBS', '2090-06-01', 0.09, 'teste')")


def test_admin_regras_marca_perfil_mas_nao_le_notas(admin, sessao):
    adm, b = novo_usuario(admin, "Adm"), novo_usuario(admin, "B")
    admin.execute("insert into privado.papeis values (%s, 'admin_regras')", (adm,))
    sb = sessao("authenticated", b)
    doc = _enviar(sb)
    _processar(sessao("service_role"), doc)
    s_adm = sessao("authenticated", adm)
    s_adm.q("select public.admin_marcar_perfil(%s, true, null)", (b,))
    assert admin.execute("select redutor_art127 from public.perfis where user_id = %s", (b,)).fetchone()[0]
    assert s_adm.q("select count(*) from public.notas")[0][0] == 0
    # quem não é admin_regras não marca
    with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
        sb.q("select public.admin_marcar_perfil(%s, true, null)", (b,))


def test_correcao_so_em_revisao_e_volta_para_recalculo(admin, sessao):
    a = novo_usuario(admin, "A")
    sa, svc = sessao("authenticated", a), sessao("service_role")
    doc_ok = _enviar(sa)
    nota_ok = _processar(svc, doc_ok)
    with pytest.raises(psycopg.errors.RaiseException, match="revisão"):
        sa.q("select public.corrigir_nota(%s, %s)", (nota_ok, Jsonb({"numero": "2"})))

    doc_rev = _enviar(sa)
    nota_rev = _processar(svc, doc_rev, status_conf="revisao")
    with pytest.raises(psycopg.errors.RaiseException, match="não permitido"):
        sa.q("select public.corrigir_nota(%s, %s)", (nota_rev, Jsonb({"valor_cbs_esperado": "0"})))
    sa.q("select public.corrigir_nota(%s, %s)", (nota_rev, Jsonb({"valor_cbs_destacado": "61.60"})))
    status = admin.execute("select status from public.documentos where id = %s", (doc_rev,)).fetchone()[0]
    assert status == "recalcular"


def test_fila_entrega_cada_documento_uma_vez(admin, sessao):
    a = novo_usuario(admin, "A")
    sa = sessao("authenticated", a)
    admin.execute("update public.documentos set status = 'rejeitado' where status in ('pendente','recalcular')")
    d1, d2 = _enviar(sa), _enviar(sa)
    w1, w2 = sessao("service_role"), sessao("service_role")
    w1.c.autocommit = False
    w2.c.autocommit = False
    r1 = w1.q("select id from public.worker_pegar_documento('w1')")
    r2 = w2.q("select id from public.worker_pegar_documento('w2')")  # não espera o lock de w1
    w1.c.commit(); w2.c.commit()
    assert {r1[0][0], r2[0][0]} == {d1, d2}


# --------------------------------------------------------------------------- apuração

def test_apuracao_fechada_reabre_em_nova_versao(admin, sessao):
    a = novo_usuario(admin, "A")
    svc = sessao("service_role")
    sql = ("select * from public.worker_gravar_apuracao(%s, '2027-01-01', %s::int, %s::numeric, "
           "%s::numeric, '{}', %s, %s)")
    id1, re1 = svc.q(sql, (a, 1, 88, 61.6, "a" * 64, True))[0]
    assert re1 is False
    id2, re2 = svc.q(sql, (a, 2, 176, 123.2, "b" * 64, False))[0]
    assert re2 is True and id2 != id1
    versoes = admin.execute("select versao, status, memoria_hash from public.apuracoes "
                            "where user_id = %s order by versao", (a,)).fetchall()
    assert versoes == [(1, "fechada", "a" * 64), (2, "reaberta", "b" * 64)]


def test_conferencia_e_pagamento_pelo_advogado(admin, sessao):
    a, b = novo_usuario(admin, "A"), novo_usuario(admin, "B")
    svc = sessao("service_role")
    ap = svc.q("select apuracao_id from public.worker_gravar_apuracao(%s, '2027-01-01', 1, 88, 61.6, '{}', %s, true)",
               (a, "c" * 64))[0][0]
    sb = sessao("authenticated", b)
    with pytest.raises(psycopg.errors.RaiseException, match="não encontrada"):
        sb.q("select public.informar_valor_receita(%s, 90)", (ap,))
    sa = sessao("authenticated", a)
    with pytest.raises(psycopg.errors.RaiseException):
        sa.q("select public.marcar_paga(%s, current_date)", (ap,))  # ainda não conferida
    sa.q("select public.informar_valor_receita(%s, 90)", (ap,))
    sa.q("select public.marcar_paga(%s, current_date)", (ap,))
    status, dif = admin.execute("select status, diferenca from public.apuracoes where id = %s", (ap,)).fetchone()
    assert status == "paga" and float(dif) == 2.0
