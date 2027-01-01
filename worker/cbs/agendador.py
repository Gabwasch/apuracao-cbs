"""Agendador das rotinas do worker (roda em container próprio na VPS, sem depender do cron do sistema).

  * fechamento do mês anterior: dia 1º, 06:00
  * retenção (eliminar vencidos): todo dia, 03:00
  * verificação do sinal de vida: a cada 5 minutos
  * envio do mês (lembrete ao associado, alerta ao admin, pedidos de revisão do valor): de hora em hora,
    das 8h às 20h (cada aviso sai uma vez só; o controle fica no banco)

Horários em America/Sao_Paulo. Cada rotina roda em subprocesso: uma falha não derruba o agendador.
Uso: python -m cbs.agendador
"""
from __future__ import annotations

import logging
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

FUSO = ZoneInfo("America/Sao_Paulo")
log = logging.getLogger("cbs.agendador")


def mes_anterior(hoje: date) -> str:
    return (hoje.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def tarefas_devidas(agora: datetime, feitas: set[str]) -> list[tuple[str, list[str]]]:
    """Decide o que rodar agora. `feitas` guarda chaves (rotina+dia) para não repetir no mesmo dia."""
    devidas = []
    hoje = agora.date()
    if agora.day == 1 and agora.hour >= 6 and f"fechar:{hoje}" not in feitas:
        devidas.append((f"fechar:{hoje}", ["fechar", mes_anterior(hoje)]))
    if agora.hour >= 3 and f"eliminar:{hoje}" not in feitas:
        devidas.append((f"eliminar:{hoje}", ["eliminar"]))
    if 8 <= agora.hour <= 20 and f"cobrar:{hoje}T{agora.hour:02d}" not in feitas:
        devidas.append((f"cobrar:{hoje}T{agora.hour:02d}", ["cobrar"]))
    chave_verif = f"verificar:{agora.strftime('%Y-%m-%dT%H')}:{agora.minute // 5}"
    if chave_verif not in feitas:
        devidas.append((chave_verif, ["verificar"]))
    return devidas


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    feitas: set[str] = set()
    log.info("agendador iniciado (fuso %s)", FUSO.key)
    while True:
        agora = datetime.now(FUSO)
        for chave, args in tarefas_devidas(agora, feitas):
            r = subprocess.run([sys.executable, "-m", "cbs.servico", *args])
            if r.returncode == 0 or args[0] == "verificar":   # verificar sai com 1 quando alerta
                feitas.add(chave)
            else:
                log.error("rotina %s terminou com código %s; tenta de novo no próximo ciclo", args[0], r.returncode)
        # esquece chaves antigas (mantém só as de hoje)
        feitas = {c for c in feitas if str(agora.date()) in c or c.startswith("verificar:" + agora.strftime("%Y-%m-%d"))}
        time.sleep(60)


if __name__ == "__main__":
    main()
