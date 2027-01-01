// Edge Function "baixar-documento": entrega o pdf de UMA nota por link assinado de 60 segundos.
//
//  1. Com o JWT de quem pediu, chama public.autorizar_download: o banco confere se é o dono ou admin_notas
//     (com motivo de lista fechada) e grava a auditoria. Quem não pode recebe "documento não encontrado".
//  2. Com a chave service_role (só aqui, no servidor) gera o link assinado do storage.
//  3. Se o arquivo sumiu do storage e existe cópia de segurança (SharePoint), pede a restauração ao worker
//     e responde 409 para o portal tentar de novo em instantes.
//
// Devolve só o CAMINHO do link (/storage/v1/object/sign/...): o portal monta a URL com o endereço público
// do Supabase (no ambiente local o endereço interno do container não é acessível pelo navegador).
import { createClient } from "npm:@supabase/supabase-js@2";

const SUPABASE_URL = Deno.env.get("SUPABASE_URL")!;
const ANON = Deno.env.get("SUPABASE_ANON_KEY")!;
const SERVICE = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!;
const ORIGENS = (Deno.env.get("CBS_ORIGENS") ?? "http://127.0.0.1:5173,http://localhost:5173")
  .split(",").map((o) => o.trim()).filter(Boolean);
const VALIDADE_S = 60;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function cors(req: Request): Record<string, string> {
  const origem = req.headers.get("Origin") ?? "";
  return {
    "Access-Control-Allow-Origin": ORIGENS.includes(origem) ? origem : ORIGENS[0],
    "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
    "Access-Control-Allow-Methods": "POST, OPTIONS",
    "Vary": "Origin",
  };
}

function resposta(req: Request, status: number, corpo: unknown): Response {
  return new Response(JSON.stringify(corpo), {
    status,
    headers: { ...cors(req), "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response(null, { status: 204, headers: cors(req) });
  if (req.method !== "POST") return resposta(req, 405, { erro: "método não permitido" });

  const auth = req.headers.get("Authorization");
  if (!auth?.startsWith("Bearer ")) return resposta(req, 401, { erro: "não autenticado" });

  let corpo: { documento_id?: string; motivo?: string | null; chamado?: string | null };
  try {
    corpo = await req.json();
  } catch {
    return resposta(req, 400, { erro: "corpo inválido" });
  }
  const id = corpo.documento_id ?? "";
  if (!UUID.test(id)) return resposta(req, 400, { erro: "documento inválido" });

  // 1. autorização + auditoria no banco, como o próprio usuário (RLS e auth.uid() valem)
  const comoUsuario = createClient(SUPABASE_URL, ANON, {
    global: { headers: { Authorization: auth } },
    auth: { persistSession: false },
  });
  const { data, error } = await comoUsuario.rpc("autorizar_download", {
    p_documento_id: id,
    p_motivo: corpo.motivo ?? null,
    p_chamado: corpo.chamado ?? null,
  });
  if (error || !data?.length) {
    const msg = error?.message ?? "documento não encontrado";
    const status = /motivo|chamado/.test(msg) ? 400 : /indisponível/.test(msg) ? 410 : 404;
    return resposta(req, status, { erro: msg });
  }
  const { caminho_storage, tem_copia } = data[0] as { caminho_storage: string; tem_copia: boolean };

  // 2. link assinado curto
  const servico = createClient(SUPABASE_URL, SERVICE, { auth: { persistSession: false } });
  const { data: link, error: erroLink } = await servico.storage.from("notas")
    .createSignedUrl(caminho_storage, VALIDADE_S);
  if (erroLink || !link?.signedUrl) {
    // 3. arquivo ausente no storage: recupera da cópia de segurança, se houver
    if (tem_copia) {
      await servico.rpc("worker_solicitar_restauracao", { p_documento_id: id });
      return resposta(req, 409, {
        erro: "arquivo sendo recuperado da cópia de segurança; tente de novo em 1 minuto",
        restaurando: true,
      });
    }
    return resposta(req, 404, { erro: "arquivo não encontrado no armazenamento" });
  }
  const u = new URL(link.signedUrl);
  return resposta(req, 200, { caminho: u.pathname + u.search, expira_em_s: VALIDADE_S });
});
