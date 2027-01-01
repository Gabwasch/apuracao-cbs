import { createClient } from "@supabase/supabase-js";

// Só a chave PÚBLICA (anon/publishable) vai para o navegador. Tudo é protegido por RLS no banco.
// A chave secret fica só na VPS, com o worker.
const url = import.meta.env.VITE_SUPABASE_URL as string;
const chave = import.meta.env.VITE_SUPABASE_ANON_KEY as string;
if (!url || !chave) throw new Error("configure VITE_SUPABASE_URL e VITE_SUPABASE_ANON_KEY (portal/.env.local)");

export const supabase = createClient(url, chave);

export type Perfil = {
  user_id: string; nome: string | null; cpf: string | null; oab_numero: string | null; oab_uf: string | null;
  redutor_art127: boolean; nanoempreendedor: boolean; ativo: boolean; termo_versao: string | null;
};
export type PerfilResumo = {
  user_id: string; nome: string | null; oab_numero: string | null; oab_uf: string | null;
  redutor_art127: boolean; nanoempreendedor: boolean; ativo: boolean; termo_aceito_em: string | null;
};
export type Documento = {
  id: string; user_id: string;
  status: "pendente" | "processando" | "processado" | "revisao" | "rejeitado" | "recalcular";
  motivo: string | null; enviado_em: string; tamanho_bytes: number;
  arquivo_removido_em: string | null; copia_externa_em: string | null; formato: "pdf" | "xml";
};
export type Divergencia = { tipo: string; mensagem: string; destacado?: string; esperado?: string;
  destacada?: string | null; esperada?: string };
export type Nota = {
  id: string; documento_id: string; user_id: string; chave_acesso: string | null; numero: string | null;
  data_emissao: string | null; competencia: string | null; municipio_ibge: string | null;
  valor_servico: number | null; base_calculo_cbs: number | null; aliquota_cbs_destacada: number | null;
  valor_cbs_destacado: number | null; valor_cbs_esperado: number | null; class_tributaria: string | null;
  status_conferencia: "ok" | "divergente" | "revisao"; divergencias: Divergencia[]; corrigida_manualmente: boolean;
};
export type Apuracao = {
  id: string; competencia: string; versao: number; status: "aberta" | "fechada" | "conferida" | "paga" | "reaberta";
  qtd_notas: number; total_cbs_destacado: number; total_cbs_esperado: number;
  valor_receita_informado: number | null; diferenca: number | null; memoria_calculo: unknown; memoria_hash: string | null;
  fechada_em: string | null; paga_em: string | null;
};

export const COLUNAS_DOC = "id,user_id,status,motivo,enviado_em,tamanho_bytes,arquivo_removido_em,copia_externa_em,formato";

/** Situação do envio da nota do mês (RPCs minha_situacao_envio e admin_situacao_envios). */
export type SituacaoEnvio = {
  mes: string; abre: string; fecha: string; valor: number | null; valor_informado_em: string | null;
  enviados: number; primeiro_envio_em: string | null;
  situacao: "aguardando" | "no_prazo" | "enviado" | "enviado_atrasado" | "atrasado";
  solicitacao_em: string | null; ultima_competencia: string | null; ultimo_envio_em: string | null;
  /** competência que a nota enviada neste mês deve ter (mês anterior) */
  competencia_esperada: string;
  /** notas enviadas neste mês com competência diferente da esperada */
  outra_competencia: number;
};
export type SituacaoEnvioAdmin = SituacaoEnvio & { user_id: string; nome: string | null; oab_numero: string | null; oab_uf: string | null };

export const ROTULO_ENVIO: Record<SituacaoEnvio["situacao"], { texto: string; classe: string }> = {
  aguardando: { texto: "Período ainda não abriu", classe: "rejeitado" },
  no_prazo: { texto: "Aguardando envio", classe: "pendente" },
  enviado: { texto: "Enviada no prazo", classe: "ok" },
  enviado_atrasado: { texto: "Enviada fora do prazo", classe: "revisao" },
  atrasado: { texto: "Não enviada — prazo vencido", classe: "divergente" },
};

/** Mês de envio que interessa agora: o corrente até o dia 19; a partir do dia 20, o seguinte
 *  (o Departamento Pessoal lança os valores no último dia útil do mês anterior). */
export const mesDeTrabalho = () => {
  const d = new Date();
  const p = d.getDate() >= 20 ? new Date(d.getFullYear(), d.getMonth() + 1, 1) : d;
  return `${p.getFullYear()}-${String(p.getMonth() + 1).padStart(2, "0")}-01`;
};

/** Primeiro dia do mês corrente (AAAA-MM-01) no fuso do navegador. */
export const mesAtual = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-01`;
};

export const brl = (v: number | null | undefined) =>
  v == null ? "—" : Number(v).toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
export const pct = (v: number | string | null | undefined) =>
  v == null || v === "" ? "—" : (Number(v) * 100).toLocaleString("pt-BR", { maximumFractionDigits: 4 }) + "%";
export const dataBR = (d: string | null | undefined) =>
  d ? new Date(d.length === 10 ? d + "T12:00:00" : d).toLocaleDateString("pt-BR") : "—";
export const mesBR = (d: string) =>
  new Date(d + "T12:00:00").toLocaleDateString("pt-BR", { month: "long", year: "numeric" });

// --------------------------------------------------------------------------- pdf da nota

export const MOTIVOS_ADMIN = [
  { valor: "conferencia", texto: "Conferência da apuração" },
  { valor: "suporte_ao_advogado", texto: "Suporte pedido pelo advogado" },
  { valor: "auditoria", texto: "Auditoria interna" },
] as const;

export class ErroDocumento extends Error {
  constructor(mensagem: string, public restaurando = false) { super(mensagem); }
}

/** Pede à Edge Function "baixar-documento" um link de 60 s para o pdf (a função confere quem pede e audita). */
export async function linkDoDocumento(documentoId: string, motivo?: string, chamado?: string): Promise<string> {
  const { data } = await supabase.auth.getSession();
  const token = data.session?.access_token;
  if (!token) throw new ErroDocumento("sessão expirada; entre de novo");
  let r: Response;
  try {
    r = await fetch(`${url}/functions/v1/baixar-documento`, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, apikey: chave, "Content-Type": "application/json" },
      body: JSON.stringify({ documento_id: documentoId, motivo: motivo ?? null, chamado: chamado || null }),
    });
  } catch {
    throw new ErroDocumento("serviço de arquivos indisponível; tente de novo em instantes");
  }
  const corpo = await r.json().catch(() => ({}));
  if (!r.ok) throw new ErroDocumento(corpo.erro ?? `erro ${r.status}`, !!corpo.restaurando);
  return url + corpo.caminho;
}
