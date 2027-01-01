"""Testes da migration 20261218000100: XML, valor da nota do mês, pedido de revisão, prazo e avisos."""
import uuid
from datetime import date

import psycopg
import pytest
from psycopg.types.json import Jsonb

from conftest import novo_usuario
from test_rls import _enviar


def _papel(admin, uid, papel):
    admin.execute("insert into privado.papeis values (%s, %s)", (uid, papel))


def _enviado_em(admin, doc, quando):
    admin.execute("update public.documentos set enviado_em = %s::timestamptz where id = %s", (quando, doc))


def _situacao(s, mes):
    linhas = s.q("select situacao, valor, enviados, solicitacao_em from public.minha_situacao_envio(%s)", (mes,))
    return linhas[0]


# --------------------------------------------------------------------------- 1. XML

def test_xml_vai_para_caminho_xml_e_formato_invalido_e_barrado(admin, sessao):
    a = novo_usuario(admin, "A")
    s = sessao("authenticated", a)
    doc = uuid.uuid4()
    s.q("insert into public.documentos (id, sha256, tamanho_bytes, caminho_storage, formato) "
        "values (%s, %s, 10, 'x', 'xml')", (doc, "a" * 64))
    caminho, formato = s.q("select caminho_storage, formato from public.documentos where id = %s", (doc,))[0]
    assert formato == "xml" and caminho == f"{a}/{doc}.xml"
    pdf = _enviar(s)
    assert s.q("select caminho_storage from public.documentos where id = %s", (pdf,))[0][0].endswith(".pdf")
    with pytest.raises(psycopg.errors.CheckViolation):
        s.q("insert into public.documentos (id, sha256, tamanho_bytes, caminho_storage, formato) "
            "values (%s, %s, 10, 'x', 'exe')", (uuid.uuid4(), "b" * 64))
    assert "application/xml" in admin.execute(
        "select allowed_mime_types from storage.buckets where id = 'notas'").fetchone()[0]


# --------------------------------------------------------------------------- 3. prazo

@pytest.mark.parametrize("mes,abre,fecha", [
    ("2027-01-01", date(2027, 1, 4), date(2027, 1, 5)),     # 1º/01 feriado, depois fim de semana
    ("2027-02-01", date(2027, 2, 1), date(2027, 2, 3)),     # 02/02 Navegantes (Porto Alegre)
    ("2027-03-01", date(2027, 3, 1), date(2027, 3, 2)),
    ("2027-11-01", date(2027, 11, 1), date(2027, 11, 3)),   # 02/11 Finados
    ("2027-05-15", date(2027, 5, 3), date(2027, 5, 4)),     # qualquer dia do mês serve; 1º/05 sábado
])
def test_prazo_primeiro_e_segundo_dia_util(admin, sessao, mes, abre, fecha):
    s = sessao("authenticated", novo_usuario(admin))
    assert s.q("select abre, fecha from public.prazo_envio(%s)", (mes,))[0] == (abre, fecha)


def test_feriado_cadastrado_pelo_admin_muda_o_prazo(admin, sessao):
    adm, comum = novo_usuario(admin, "Adm"), novo_usuario(admin, "Comum")
    _papel(admin, adm, "admin_notas")
    s = sessao("authenticated", adm)
    s.q("select public.admin_feriado('2027-03-01', 'Recesso do escritório')")
    assert s.q("select abre, fecha from public.prazo_envio('2027-03-01')")[0] == (date(2027, 3, 2), date(2027, 3, 3))
    assert ("2027-03-01", "Recesso do escritório") in [
        (str(d), t) for d, t in s.q("select * from public.admin_listar_feriados(2027)")]
    s.q("select public.admin_feriado('2027-03-01', null, true)")
    assert s.q("select abre from public.prazo_envio('2027-03-01')")[0][0] == date(2027, 3, 1)
    with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
        sessao("authenticated", comum).q("select public.admin_feriado('2027-03-01', 'x')")


# --------------------------------------------------------------------------- 3. valor do mês

def test_valor_e_por_mes_e_nao_passa_para_o_mes_seguinte(admin, sessao):
    adm, a, b = novo_usuario(admin, "Adm"), novo_usuario(admin, "A"), novo_usuario(admin, "B")
    _papel(admin, adm, "admin_notas")
    sadm = sessao("authenticated", adm)
    n = sadm.q("select public.admin_informar_valores('2027-01-01', %s)",
               (Jsonb([{"user_id": str(a), "valor": 1500.5}, {"user_id": str(b), "valor": 900}]),))[0][0]
    assert n == 2

    sa = sessao("authenticated", a)
    assert _situacao(sa, "2027-01-01")[1] == 1500.50
    assert _situacao(sa, "2027-02-01")[1] is None          # fevereiro: ninguém informou
    # cada um só enxerga o próprio valor
    assert [r[0] for r in sa.q("select user_id from public.valores_previstos")] == [a]
    # admin remove com valor null
    sadm.q("select public.admin_informar_valores('2027-01-01', %s)", (Jsonb([{"user_id": str(b), "valor": None}]),))
    assert admin.execute("select count(*) from public.valores_previstos where user_id = %s", (b,)).fetchone()[0] == 0
    # auditoria sem valores
    det = admin.execute("select detalhes from privado.auditoria where acao = 'valor_previsto' "
                        "and alvo_id = '2027-01' order by id desc limit 1").fetchone()[0]
    assert det == {"pessoas": 1}


def test_so_admin_de_notas_informa_valor(admin, sessao):
    regras, a = novo_usuario(admin, "Regras"), novo_usuario(admin, "A")
    _papel(admin, regras, "admin_regras")
    item = Jsonb([{"user_id": str(a), "valor": 10}])
    for quem in (a, regras):
        with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
            sessao("authenticated", quem).q("select public.admin_informar_valores('2027-01-01', %s)", (item,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sessao("authenticated", a).q("insert into public.valores_previstos (user_id, mes, valor) "
                                     "values (%s, '2027-01-01', 1)", (a,))


def test_pedido_de_revisao_nao_duplica_e_fecha_quando_o_admin_informa(admin, sessao):
    adm, a = novo_usuario(admin, "Adm"), novo_usuario(admin, "A")
    _papel(admin, adm, "admin_notas")
    sa = sessao("authenticated", a)
    mes = date.today().replace(day=1)
    id1 = sa.q("select public.solicitar_revisao_valor(%s)", (mes,))[0][0]
    assert sa.q("select public.solicitar_revisao_valor(%s)", (mes,))[0][0] == id1
    assert _situacao(sa, mes)[3] is not None
    with pytest.raises(psycopg.errors.RaiseException, match="fora do período"):
        sa.q("select public.solicitar_revisao_valor('2020-01-01')")

    svc = sessao("service_role")
    pend = svc.q("select id, user_id from public.worker_solicitacoes_pendentes()")
    assert (id1, a) in pend
    svc.q("select public.worker_marcar_solicitacoes_avisadas(%s)", ([id1],))
    assert id1 not in [r[0] for r in svc.q("select id from public.worker_solicitacoes_pendentes()")]

    sessao("authenticated", adm).q("select public.admin_informar_valores(%s, %s)",
                                   (mes, Jsonb([{"user_id": str(a), "valor": 200}])))
    assert _situacao(sa, mes)[3] is None
    assert admin.execute("select atendida_em is not null from public.solicitacoes_valor where id = %s",
                         (id1,)).fetchone()[0]


# --------------------------------------------------------------------------- 3. situação e avisos

def test_situacao_do_envio_em_mes_passado(admin, sessao):
    # novembro/2026: 02/11 (segunda) e 03/11 são o 1º e o 2º dia útil (2026 sem feriados cadastrados)
    adm = novo_usuario(admin, "Adm")
    _papel(admin, adm, "admin_notas")
    no_prazo, atrasado, nada, rejeitado = (novo_usuario(admin, n) for n in ("NoPrazo", "Atrasado", "Nada", "Rej"))
    d1 = _enviar(sessao("authenticated", no_prazo))
    _enviado_em(admin, d1, "2026-11-03 23:30:00-03")
    d2 = _enviar(sessao("authenticated", atrasado))
    _enviado_em(admin, d2, "2026-11-04 00:10:00-03")
    d3 = _enviar(sessao("authenticated", rejeitado))
    _enviado_em(admin, d3, "2026-11-02 10:00:00-03")
    admin.execute("update public.documentos set status = 'rejeitado' where id = %s", (d3,))

    linhas = {r[0]: r[1:] for r in sessao("authenticated", adm).q(
        "select user_id, situacao, enviados, fecha from public.admin_situacao_envios('2026-11-01')")}
    assert linhas[no_prazo][0] == "enviado"
    assert linhas[atrasado][0] == "enviado_atrasado"
    assert linhas[nada][:2] == ("atrasado", 0)
    assert linhas[rejeitado][:2] == ("atrasado", 0)         # rejeitada não conta como envio
    assert linhas[nada][2] == date(2026, 11, 3)
    with pytest.raises(psycopg.errors.RaiseException, match="permissão"):
        sessao("authenticated", nada).q("select * from public.admin_situacao_envios('2026-11-01')")


def test_mes_futuro_aguardando(admin, sessao):
    s = sessao("authenticated", novo_usuario(admin))
    assert _situacao(s, "2030-06-01")[0] == "aguardando"


def test_worker_le_emails_e_registra_aviso_uma_vez(admin, sessao):
    a = novo_usuario(admin, "A")
    admin.execute("update auth.users set email = 'a@exemplo.test' where id = %s", (a,))
    svc = sessao("service_role")
    linhas = {r[0]: r for r in svc.q("select * from public.worker_envios_do_mes('2026-11-01')")}
    assert linhas[a][2] == "a@exemplo.test" and linhas[a][7] is False
    assert svc.q("select public.worker_registrar_aviso('2026-11-15', 'lembrete', %s)", (a,))[0][0] is True
    assert svc.q("select public.worker_registrar_aviso('2026-11-01', 'lembrete', %s)", (a,))[0][0] is False
    assert svc.q("select public.worker_registrar_aviso('2026-11-01', 'alerta_admin')")[0][0] is True
    assert svc.q("select public.worker_registrar_aviso('2026-11-01', 'alerta_admin')")[0][0] is False
    linhas = {r[0]: r for r in svc.q("select * from public.worker_envios_do_mes('2026-11-01')")}
    assert linhas[a][7] is True and linhas[a][8] is True
    assert linhas[a][9] is False
    assert svc.q("select public.worker_registrar_aviso('2026-11-01', 'cobranca', %s)", (a,))[0][0] is True
    assert svc.q("select public.worker_registrar_aviso('2026-11-01', 'cobranca', %s)", (a,))[0][0] is False
    assert svc.q("select cobranca_enviada from public.worker_envios_do_mes('2026-11-01') where user_id = %s",
                 (a,))[0][0] is True
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        sessao("authenticated", a).q("select * from public.worker_envios_do_mes('2026-11-01')")
