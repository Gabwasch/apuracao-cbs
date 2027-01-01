"""DEMO LOCAL: faz o papel do advogado pela API pública (chave anon + login), igual ao portal.

Uso: python tools/demo_enviar.py a amostra-sintetica/advogado-a [--aceitar-termo]
Só funciona contra o Supabase local (lê .env.demo e portal/.env.local).
"""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]


def ler_env(p: Path) -> dict:
    return dict(l.split("=", 1) for l in p.read_text(encoding="utf-8").splitlines() if "=" in l and not l.startswith("#"))


def main(quem: str, pasta: str, aceitar: bool) -> None:
    demo, portal = ler_env(RAIZ / ".env.demo"), ler_env(RAIZ / "portal" / ".env.local")
    url, anon = portal["VITE_SUPABASE_URL"], portal["VITE_SUPABASE_ANON_KEY"]
    assert url.startswith(("http://127.0.0.1", "http://localhost")), "só para o Supabase local"

    def req(metodo, caminho, corpo=None, token=None, tipo="application/json", extra=None):
        h = {"apikey": anon, "Authorization": f"Bearer {token or anon}", "Content-Type": tipo}
        h.update(extra or {})
        dados = corpo if isinstance(corpo, bytes) or corpo is None else json.dumps(corpo).encode()
        r = urllib.request.Request(url + caminho, data=dados, method=metodo, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                c = resp.read()
                return resp.status, (json.loads(c) if c else None)
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    k = quem.upper()
    st, s = req("POST", "/auth/v1/token?grant_type=password",
                {"email": demo[f"DEMO_USUARIO_{k}"], "password": demo[f"DEMO_SENHA_{k}"]})
    assert st == 200, f"login falhou: {st}"
    tok, uid = s["access_token"], s["user"]["id"]
    if aceitar:
        st, r = req("POST", "/rest/v1/rpc/aceitar_termo", {"p_versao": "demo-0.1"}, tok)
        print("aceite do termo:", st)
    for f in sorted(Path(pasta).glob("*.pdf")):
        conteudo = f.read_bytes()
        doc_id = str(uuid.uuid4())
        caminho = f"{uid}/{doc_id}.pdf"
        st, r = req("POST", "/rest/v1/documentos", {"id": doc_id, "sha256": hashlib.sha256(conteudo).hexdigest(),
                    "tamanho_bytes": len(conteudo), "caminho_storage": caminho}, tok, extra={"Prefer": "return=minimal"})
        if st >= 300:
            print(f"{f.name}: registro recusado ({st}) {str(r)[:120]}")
            continue
        st, r = req("POST", f"/storage/v1/object/notas/{caminho}", conteudo, tok, tipo="application/pdf")
        print(f"{f.name}: {'enviado' if st < 300 else f'upload recusado ({st}) {str(r)[:120]}'}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], "--aceitar-termo" in sys.argv)
