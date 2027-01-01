import { brl, pct, type Divergencia, type Documento, type Nota } from "./supabase";

const NOMES_KEY = "cbs-nomes-arquivos"; // nome do arquivo fica só neste navegador (o banco não guarda)

export function guardarNome(id: string, nome: string) {
  const m = JSON.parse(localStorage.getItem(NOMES_KEY) ?? "{}");
  m[id] = nome;
  localStorage.setItem(NOMES_KEY, JSON.stringify(m));
}
export function nomeArquivo(id: string): string | undefined {
  return JSON.parse(localStorage.getItem(NOMES_KEY) ?? "{}")[id];
}

const ROTULO_DOC: Record<Documento["status"], string> = {
  pendente: "Na fila", processando: "Lendo…", recalcular: "Recalculando", processado: "Conferida",
  revisao: "Em revisão", rejeitado: "Rejeitada",
};
const ROTULO_CONF: Record<Nota["status_conferencia"], string> = { ok: "OK", divergente: "Divergente", revisao: "Revisão" };

export type Situacao = { classe: string; rotulo: string; precisaAtencao: boolean; foraDoPeriodo: boolean };

/** Situação de uma linha (documento + nota) como o advogado/admin enxerga. */
export function situacao(d: Documento, n?: Nota): Situacao {
  const fora = !!n?.divergencias?.some((x) => x.tipo === "fora_do_periodo");
  if (fora) return { classe: "rejeitado", rotulo: "Fora do período", precisaAtencao: true, foraDoPeriodo: true };
  if (n && d.status === "processado") {
    return { classe: n.status_conferencia, rotulo: ROTULO_CONF[n.status_conferencia],
             precisaAtencao: n.status_conferencia !== "ok", foraDoPeriodo: false };
  }
  return { classe: d.status, rotulo: ROTULO_DOC[d.status],
           precisaAtencao: d.status === "revisao" || d.status === "rejeitado", foraDoPeriodo: false };
}

/** Explica cada divergência em português claro, com os valores. */
export function explicar(x: Divergencia): string {
  switch (x.tipo) {
    case "valor_cbs":
      return `CBS destacada na nota ${brl(Number(x.destacado))}; o esperado pelo cálculo é ${brl(Number(x.esperado))} ` +
        `(diferença de ${brl(Number(x.destacado) - Number(x.esperado))}).`;
    case "aliquota":
      return `Alíquota destacada ${pct(x.destacada)}; a esperada é ${pct(x.esperada)}.`;
    case "classificacao":
      return `Classificação tributária ${x.destacada ?? "não informada"} não está na lista válida para advocacia.`;
    default:
      return x.mensagem;
  }
}
