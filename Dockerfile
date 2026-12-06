FROM python:3.11-slim

WORKDIR /app

COPY pyproject.toml .
COPY app ./app
COPY scripts ./scripts

RUN pip install --no-cache-dir -e .

CMD ["python", "-m", "app.main"]
