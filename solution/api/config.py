"""Configuration : lit le .env à la racine du dépôt (mednumtrust-hr-challenge/.env)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]          # .../mednumtrust-hr-challenge
load_dotenv(ROOT / ".env")

# Rôle lecture seule : exécute le SQL généré par le LLM, ne voit que les vues secure.*
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://chatbot_ro:change_me@localhost:5432/mednumtrust")
# Rôle applicatif : écrit dans kb / nl2sql / app (logs, mémoire, feedback)
APP_DATABASE_URL = os.getenv("APP_DATABASE_URL", "postgresql://chatbot_app:change_me_app@localhost:5432/mednumtrust")

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
LLM_MODEL = os.getenv("LLM_MODEL", "qwen2.5:7b")
VLM_MODEL = os.getenv("VLM_MODEL", "qwen2.5vl:7b")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL") or "bge-m3"

REFERENCE_DATE = "2026-12-01"
MAX_ROWS = 200                 # limite du contrat (sql_result)
SQL_TIMEOUT_MS = 5000
VALID_ROLES = {"employee", "manager", "hr_admin"}
