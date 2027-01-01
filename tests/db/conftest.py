"""Sobe um Postgres descartável em Docker, aplica o stub do Supabase e as migrations.

Rodar: .venv/Scripts/python -m pytest tests/db
Pular (sem Docker): defina CBS_SKIP_DB=1.
"""
import os
import subprocess
import time
import uuid
from pathlib import Path

import psycopg
import pytest

RAIZ = Path(__file__).resolve().parents[2]
IMAGEM = "postgres:16-alpine"
PORTA = int(os.environ.get("CBS_TEST_PG_PORT", "55432"))
SENHA = "teste-local-descartavel"


def _sql(nome: Path) -> str:
    return nome.read_text(encoding="utf-8")


@pytest.fixture(scope="session")
def pg_dsn():
    if os.environ.get("CBS_SKIP_DB"):
        pytest.skip("CBS_SKIP_DB definido")
    nome = f"cbs-test-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", nome, "-p", f"127.0.0.1:{PORTA}:5432",
         "-e", f"POSTGRES_PASSWORD={SENHA}", IMAGEM],
        check=True, capture_output=True,
    )
    dsn = f"postgresql://postgres:{SENHA}@127.0.0.1:{PORTA}/postgres"
    try:
        for _ in range(60):
            try:
                with psycopg.connect(dsn, connect_timeout=2) as c:
                    c.execute("select 1")
                break
            except psycopg.OperationalError:
                time.sleep(1)
        else:
            raise RuntimeError("Postgres de teste não subiu")
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(_sql(RAIZ / "tests/db/supabase_stub.sql"))
            for m in sorted((RAIZ / "supabase/migrations").glob("*.sql")):
                c.execute(_sql(m))
        yield dsn
    finally:
        subprocess.run(["docker", "rm", "-f", nome], capture_output=True)


class Sessao:
    """Conexão que age como um papel do Supabase (authenticated/service_role) com um auth.uid()."""

    def __init__(self, dsn, papel, uid=None):
        self.c = psycopg.connect(dsn, autocommit=True)
        self.c.execute("select set_config('request.jwt.claim.sub', %s, false)", (str(uid) if uid else "",))
        self.c.execute("select set_config('request.jwt.claim.role', %s, false)", (papel,))
        self.c.execute(f"set role {papel}")

    def q(self, sql, params=None):
        cur = self.c.execute(sql, params)
        return cur.fetchall() if cur.description else None

    def close(self):
        self.c.close()


@pytest.fixture
def admin(pg_dsn):
    c = psycopg.connect(pg_dsn, autocommit=True)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def fila_vazia(admin):
    """Cada teste começa com a fila do worker vazia (o banco é compartilhado na sessão)."""
    admin.execute("update public.documentos set status = 'rejeitado' "
                  "where status in ('pendente','recalcular','processando')")


def novo_usuario(admin, nome="Fulano", ativo=True, cpf=None):
    uid = uuid.uuid4()
    admin.execute("insert into auth.users (id, raw_user_meta_data) values (%s, %s)",
                  (uid, psycopg.types.json.Jsonb({"full_name": nome})))
    if ativo:
        admin.execute("update public.perfis set ativo = true, termo_versao = 'teste', "
                      "termo_aceito_em = now(), cpf = %s where user_id = %s",
                      (cpf or f"{uid.int % 10**11:011d}", uid))
    return uid


@pytest.fixture
def sessao(pg_dsn):
    abertas = []

    def _abrir(papel, uid=None):
        s = Sessao(pg_dsn, papel, uid)
        abertas.append(s)
        return s

    yield _abrir
    for s in abertas:
        s.close()
