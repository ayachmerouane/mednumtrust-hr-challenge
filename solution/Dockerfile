# Image unique de la solution MNT-RH Assistant : API (uvicorn) + initialisation de la base (setup).
# Construite depuis la RACINE du dépôt (voir solution/docker-compose.yml : context: ..).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    HF_HOME=/root/.cache/huggingface

# psql (initialisation) + Tesseract français (ingestion complète, SETUP_MODE=full)
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-client tesseract-ocr tesseract-ocr-fra \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY solution/requirements-docker.txt /tmp/requirements-docker.txt
# torch en version CPU (beaucoup plus légère que la version CUDA), puis le reste
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch \
 && pip install -r /tmp/requirements-docker.txt

COPY . /app
EXPOSE 8000
CMD ["uvicorn", "solution.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
