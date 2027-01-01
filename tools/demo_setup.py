"""Prepara a DEMO LOCAL (só localhost, dados fictícios).

1. Lê URL e chaves do Supabase local (`npx supabase status -o env`).
2. Grava .env.demo (worker) e portal/.env.local (portal) — ambos fora do git.
3. Cria 2 advogados de teste com senha gerada aqui e CPF fictício; grava as credenciais SÓ em .env.demo.
4. Gera os pdfs fictícios da demo em amostra-sintetica/ (fora do git).

Uso: python tools/demo_setup.py        (rodar de novo recria os usuários se tiver dado `supabase db reset`)
"""
from __future__ import annotations

import json
import random
import secrets
import subprocess
import uuid
import sys
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "tools"))
sys.path.insert(0, str(RAIZ / "worker"))
from gerar_pdfs_sinteticos import NotaFicticia, gerar_cpf, pdf_danfse  # noqa: E402

USUARIOS = [("advogado.a@demo.test", "Advogada A (fictícia)", "a"), ("advogado.b@demo.test", "Advogado B (fictício)", "b")]
# Usuário da equipe interna (não é advogado: não aceita termo) com os dois papéis de admin, só na demo.
ADMIN = ("admin.cbs@demo.test", "Equipe CBS (admin da demo)", ("admin_notas", "admin_regras"))
CONTAINER_DB = "supabase_db_apuracao-cbs"   # supabase_db_<project_id> do config.jsonc


def status_supabase() -> dict:
    saida = subprocess.run("npx --yes supabase status -o env", shell=True, cwd=RAIZ, capture_output=True,
                           text=True, check=True).stdout
    env = {}
    for linha in saida.splitlines():
        if "=" in linha:
            k, v = linha.split("=", 1)
            env[k.strip()] = v.strip().strip('"')
    url = env.get("API_URL")
    anon = env.get("PUBLISHABLE_KEY") or env.get("ANON_KEY")
    secret = env.get("SECRET_KEY") or env.get("SERVICE_ROLE_KEY")
    if not (url and anon and secret):
        raise SystemExit("não consegui ler URL/chaves do `supabase status` — o Supabase local está rodando?")
    if not url.startswith(("http://127.0.0.1", "http://localhost")):
        raise SystemExit("recusado: este script é só para o Supabase LOCAL")
    return {"url": url, "anon": anon, "secret": secret, "studio": env.get("STUDIO_URL", "")}


def chamar(s: dict, metodo: str, caminho: str, corpo=None, extra=None):
    h = {"apikey": s["secret"], "Authorization": f"Bearer {s['secret']}", "Content-Type": "application/json"}
    h.update(extra or {})
    req = urllib.request.Request(s["url"] + caminho, method=metodo, headers=h,
                                 data=None if corpo is None else json.dumps(corpo).encode())
    with urllib.request.urlopen(req, timeout=30) as r:
        c = r.read()
        return json.loads(c) if c else None


def criar_usuario(s: dict, email: str, nome: str) -> tuple[str, str]:
    existentes = chamar(s, "GET", "/auth/v1/admin/users?per_page=200")["users"]
    for u in existentes:
        if u["email"] == email:
            chamar(s, "DELETE", f"/auth/v1/admin/users/{u['id']}")
    senha = secrets.token_urlsafe(12)
    u = chamar(s, "POST", "/auth/v1/admin/users",
               {"email": email, "password": senha, "email_confirm": True, "user_metadata": {"full_name": nome}})
    return u["id"], senha


def gerar_pdfs(pasta: Path, cpf_a: str, cpf_b: str) -> None:
    a, b = pasta / "advogado-a", pasta / "advogado-b"
    for p in (a, b):
        p.mkdir(parents=True, exist_ok=True)
        for f in p.glob("*"):
            f.unlink()
    rng = random.Random(2027)

    def valor():
        return Decimal(rng.randint(800, 15000)) + Decimal("0.50")

    # Advogada A — janeiro/2027: 8 corretas + casos de conferência
    for i in range(1, 9):
        (a / f"jan_{i:02d}_ok.pdf").write_bytes(pdf_danfse(NotaFicticia(cpf_a, 100 + i, dia=2 + i * 3, valor=valor())))
    (a / "jan_09_cbs_errada.pdf").write_bytes(pdf_danfse(NotaFicticia(cpf_a, 109, dia=27, valor=Decimal("5000.00"),
                                                                      valor_cbs=Decimal("440.00"))))
    (a / "jan_10_classificacao_errada.pdf").write_bytes(pdf_danfse(NotaFicticia(cpf_a, 110, dia=28, valor=valor(),
                                                                                classificacao="000099")))
    ok = NotaFicticia(cpf_a, 111, dia=28, valor=valor()).chave_acesso()
    (a / "jan_11_chave_invalida.pdf").write_bytes(pdf_danfse(NotaFicticia(cpf_a, 111, dia=28, valor=valor(),
                                                                          chave=ok[:-1] + str((int(ok[-1]) + 3) % 10))))
    (a / "jan_12_nota_de_outro_advogado.pdf").write_bytes(pdf_danfse(NotaFicticia(cpf_b, 901, dia=15, valor=valor())))
    (a / "jan_13_nao_e_pdf.pdf").write_bytes(b"isto nao e um pdf de verdade\n")
    # fevereiro/2027 e uma de dezembro/2026 (antes do início da cobrança: não entra na apuração)
    for i in range(1, 3):
        (a / f"fev_{i:02d}_ok.pdf").write_bytes(pdf_danfse(NotaFicticia(cpf_a, 200 + i, dia=5 * i, mes=2, valor=valor())))
    (a / "dez2026_antes_da_cobranca.pdf").write_bytes(pdf_danfse(NotaFicticia(cpf_a, 99, dia=20, mes=12, ano=2026,
                                                                               valor=valor())))
    # Advogado B — janeiro/2027
    for i in range(1, 4):
        (b / f"jan_{i:02d}_ok.pdf").write_bytes(pdf_danfse(NotaFicticia(cpf_b, 300 + i, dia=4 * i, valor=valor())))


def dar_papeis(uid: str, papeis: tuple[str, ...]) -> None:
    """Papéis ficam no schema privado (fora da API): grava direto no Postgres local do Supabase."""
    uuid.UUID(uid)  # só aceita uuid de verdade antes de montar o SQL
    valores = ", ".join(f"('{uid}', '{p}')" for p in papeis if p in ("admin_notas", "admin_regras"))
    sql = f"insert into privado.papeis (user_id, papel) values {valores} on conflict do nothing;"
    subprocess.run(["docker", "exec", "-i", CONTAINER_DB, "psql", "-U", "postgres", "-d", "postgres",
                    "-v", "ON_ERROR_STOP=1", "-q", "-c", sql], check=True, capture_output=True)


def main() -> None:
    s = status_supabase()
    cpfs = {"a": gerar_cpf(random.Random(9001)), "b": gerar_cpf(random.Random(9002))}
    linhas = ["# DEMO LOCAL — gerado por tools/demo_setup.py. Não versionar. Só vale para o Supabase local.",
              f"SUPABASE_URL={s['url']}", f"SUPABASE_SECRET_KEY={s['secret']}", "CBS_MODO=demo",
              "CBS_WORKER_NOME=worker-demo"]
    for email, nome, k in USUARIOS:
        uid, senha = criar_usuario(s, email, nome)
        chamar(s, "PATCH", f"/rest/v1/perfis?user_id=eq.{uid}", {"cpf": cpfs[k], "nome": nome, "redutor_art127": True},
               {"Prefer": "return=minimal"})
        linhas += [f"DEMO_USUARIO_{k.upper()}={email}", f"DEMO_SENHA_{k.upper()}={senha}"]
    email, nome, papeis = ADMIN
    uid, senha = criar_usuario(s, email, nome)
    dar_papeis(uid, papeis)
    linhas += [f"DEMO_USUARIO_ADMIN={email}", f"DEMO_SENHA_ADMIN={senha}"]
    (RAIZ / ".env.demo").write_text("\n".join(linhas) + "\n", encoding="utf-8")
    (RAIZ / "portal").mkdir(exist_ok=True)
    (RAIZ / "portal" / ".env.local").write_text(
        f"VITE_SUPABASE_URL={s['url']}\nVITE_SUPABASE_ANON_KEY={s['anon']}\n", encoding="utf-8")
    gerar_pdfs(RAIZ / "amostra-sintetica", cpfs["a"], cpfs["b"])
    print("Demo pronta.")
    print("  credenciais dos usuários de teste: .env.demo (DEMO_USUARIO_* / DEMO_SENHA_*; ADMIN = admin de notas e de regras)")
    print("  pdfs fictícios: amostra-sintetica/advogado-a e advogado-b")
    if s["studio"]:
        print(f"  Supabase Studio (ver o banco): {s['studio']}")


if __name__ == "__main__":
    main()
