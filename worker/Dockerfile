# Worker da Apuração CBS. Sem portas expostas; fala só com o Supabase, o ClamAV e o Graph.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd --system --uid 10001 --home-dir /app cbs
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY cbs ./cbs
USER cbs
CMD ["python", "-m", "cbs.servico", "rodar"]
