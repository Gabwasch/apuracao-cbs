"""Microsoft Graph (só stdlib + cryptography): cópia de segurança dos pdfs no SharePoint e e-mail de avisos.

Dois registros de app SEPARADOS, cada um com o mínimo de permissão:
  * ARQUIVOS: permissão de aplicativo Sites.Selected, liberada só no site "Apuração CBS - Arquivos"
    (o app não enxerga nenhum outro site do tenant). Autenticação por CERTIFICADO.
  * AVISOS: Mail.Send limitado à caixa de avisos por Application Access Policy (docs/entra-id.md).

Variáveis (por prefixo; ausentes = recurso desligado, o worker segue sem ele):
  GRAPH_ARQUIVOS_TENANT_ID, GRAPH_ARQUIVOS_CLIENT_ID, GRAPH_ARQUIVOS_CERT_KEY (caminho do .pem com a chave
  privada), GRAPH_ARQUIVOS_CERT_THUMBPRINT (SHA-1, hex) e SHAREPOINT_SITE_ID.
  GRAPH_AVISOS_TENANT_ID, GRAPH_AVISOS_CLIENT_ID e GRAPH_AVISOS_CERT_KEY/_CERT_THUMBPRINT ou
  GRAPH_AVISOS_CLIENT_SECRET; AVISOS_REMETENTE (caixa) e AVISOS_DESTINO (e-mails da TI, separados por vírgula).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

log = logging.getLogger("cbs.graph")
GRAPH = "https://graph.microsoft.com/v1.0"


def _b64url(dados: bytes) -> str:
    return base64.urlsafe_b64encode(dados).rstrip(b"=").decode()


class Graph:
    """Token de aplicativo (client credentials) com certificado (preferido) ou segredo."""

    def __init__(self, tenant: str, client_id: str, *, chave_pem: bytes | None = None,
                 thumbprint: str | None = None, segredo: str | None = None, timeout: float = 30,
                 abrir=urllib.request.urlopen):
        if not (chave_pem and thumbprint) and not segredo:
            raise ValueError("informe certificado (chave + thumbprint) ou segredo")
        self.tenant, self.client_id, self.timeout = tenant, client_id, timeout
        self._chave_pem, self._thumb, self._segredo = chave_pem, thumbprint, segredo
        self._abrir = abrir
        self._token: str | None = None
        self._expira = 0.0

    # ----------------------------------------------------------------- token
    def _assercao(self) -> str:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        aud = f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token"
        agora = int(time.time())
        cab = {"alg": "RS256", "typ": "JWT", "x5t": _b64url(bytes.fromhex(self._thumb.replace(":", "")))}
        corpo = {"aud": aud, "iss": self.client_id, "sub": self.client_id, "jti": str(uuid.uuid4()),
                 "nbf": agora - 60, "exp": agora + 600}
        assinar = f"{_b64url(json.dumps(cab).encode())}.{_b64url(json.dumps(corpo).encode())}"
        chave = serialization.load_pem_private_key(self._chave_pem, password=None)
        assinatura = chave.sign(assinar.encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{assinar}.{_b64url(assinatura)}"

    def token(self) -> str:
        if self._token and time.time() < self._expira - 120:
            return self._token
        campos = {"client_id": self.client_id, "grant_type": "client_credentials",
                  "scope": "https://graph.microsoft.com/.default"}
        if self._chave_pem and self._thumb:
            campos.update(client_assertion_type="urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                          client_assertion=self._assercao())
        else:
            campos["client_secret"] = self._segredo
        req = urllib.request.Request(
            f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token",
            data=urllib.parse.urlencode(campos).encode(), method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        with self._abrir(req, timeout=self.timeout) as r:
            dados = json.loads(r.read())
        self._token, self._expira = dados["access_token"], time.time() + int(dados.get("expires_in", 3600))
        return self._token

    # ----------------------------------------------------------------- chamadas
    def chamar(self, metodo: str, caminho: str, corpo: bytes | dict | None = None,
               tipo: str | None = None, cru: bool = False):
        url = caminho if caminho.startswith("https://") else GRAPH + caminho
        h = {"Authorization": f"Bearer {self.token()}"}
        dados = None
        if isinstance(corpo, dict):
            dados, h["Content-Type"] = json.dumps(corpo).encode(), "application/json"
        elif corpo is not None:
            dados, h["Content-Type"] = corpo, tipo or "application/octet-stream"
        req = urllib.request.Request(url, data=dados, method=metodo, headers=h)
        with self._abrir(req, timeout=self.timeout) as r:
            conteudo = r.read()
        if cru:
            return conteudo
        return json.loads(conteudo) if conteudo else None


def _graph_do_ambiente(prefixo: str) -> Graph | None:
    tenant, cliente = os.environ.get(f"{prefixo}_TENANT_ID"), os.environ.get(f"{prefixo}_CLIENT_ID")
    if not (tenant and cliente):
        return None
    chave_path, thumb = os.environ.get(f"{prefixo}_CERT_KEY"), os.environ.get(f"{prefixo}_CERT_THUMBPRINT")
    segredo = os.environ.get(f"{prefixo}_CLIENT_SECRET")
    chave = Path(chave_path).read_bytes() if chave_path else None
    return Graph(tenant, cliente, chave_pem=chave, thumbprint=thumb, segredo=segredo)


# --------------------------------------------------------------------------- cópia de segurança

class CopiaSharePoint:
    """Biblioteca de documentos de um site dedicado. Caminho: <raiz>/<user_id>/<documento_id>.pdf|.xml
    (só ids: nenhum nome de cliente ou de arquivo vai para o SharePoint)."""

    def __init__(self, graph: Graph, site_id: str, raiz: str = "apuracao-cbs"):
        self.g, self.site, self.raiz = graph, site_id, raiz.strip("/")

    def _drive(self) -> str:
        return f"/sites/{urllib.parse.quote(self.site, safe=',.')}/drive"

    def enviar(self, caminho_relativo: str, conteudo: bytes) -> str:
        """Envia (ou substitui) o arquivo e devolve o id do item. Até 250 MB por PUT simples."""
        alvo = urllib.parse.quote(f"{self.raiz}/{caminho_relativo.strip('/')}")
        tipo = "application/xml" if caminho_relativo.lower().endswith(".xml") else "application/pdf"
        r = self.g.chamar("PUT", f"{self._drive()}/root:/{alvo}:/content"
                                 "?@microsoft.graph.conflictBehavior=replace", conteudo, tipo)
        return r["id"]

    def baixar(self, item_id: str) -> bytes:
        meta = self.g.chamar("GET", f"{self._drive()}/items/{urllib.parse.quote(item_id)}"
                                    "?select=id,size,@microsoft.graph.downloadUrl")
        url = meta["@microsoft.graph.downloadUrl"]           # link pré-autenticado e curto do próprio SharePoint
        with self.g._abrir(urllib.request.Request(url), timeout=self.g.timeout) as r:
            return r.read()

    def eliminar(self, item_id: str) -> None:
        """Exclusão DEFINITIVA (sem lixeira, com todas as versões). Item já inexistente = ok."""
        try:
            self.g.chamar("POST", f"{self._drive()}/items/{urllib.parse.quote(item_id)}/permanentDelete")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise


def copia_do_ambiente() -> CopiaSharePoint | None:
    g, site = _graph_do_ambiente("GRAPH_ARQUIVOS"), os.environ.get("SHAREPOINT_SITE_ID")
    if not (g and site):
        return None
    return CopiaSharePoint(g, site, os.environ.get("SHAREPOINT_PASTA", "apuracao-cbs"))


# --------------------------------------------------------------------------- avisos por e-mail

class Avisos:
    def __init__(self, graph: Graph, remetente: str, destino: list[str]):
        self.g, self.remetente, self.destino = graph, remetente, destino

    def enviar(self, assunto: str, texto: str, para: list[str] | None = None) -> None:
        msg = {"message": {"subject": assunto, "body": {"contentType": "Text", "content": texto},
                           "toRecipients": [{"emailAddress": {"address": e}} for e in (para or self.destino)]},
               "saveToSentItems": True}
        self.g.chamar("POST", f"/users/{urllib.parse.quote(self.remetente)}/sendMail", msg)


def avisos_do_ambiente() -> Avisos | None:
    g = _graph_do_ambiente("GRAPH_AVISOS")
    remetente = os.environ.get("AVISOS_REMETENTE")
    destino = [e.strip() for e in os.environ.get("AVISOS_DESTINO", "").split(",") if e.strip()]
    if not (g and remetente and destino):
        return None
    return Avisos(g, remetente, destino)
