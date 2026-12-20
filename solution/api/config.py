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

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
# LLM : API compatible OpenAI (Groq par défaut) si une clé est fournie, sinon Ollama local.
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_BACKEND = os.getenv("LLM_BACKEND") or ("openai" if LLM_API_KEY else "ollama")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
LLM_MODEL = os.getenv("LLM_MODEL") or ("openai/gpt-oss-120b" if LLM_BACKEND == "openai" else "qwen2.5:7b")
OLLAMA_LLM_MODEL = os.getenv("OLLAMA_LLM_MODEL", "qwen2.5:7b")      # repli local si l'API échoue
# Modèle léger pour les petites tâches (analyse, choix des tables, routeur) : quotas séparés chez Groq
LLM_FAST_MODEL = os.getenv("LLM_FAST_MODEL") or ("openai/gpt-oss-20b" if LLM_BACKEND == "openai" else LLM_MODEL)
# Modèle des réponses documentaires simples (répartition des quotas par minute entre les deux modèles Groq)
RAG_MODEL = os.getenv("RAG_LLM_MODEL") or LLM_FAST_MODEL
VLM_MODEL = os.getenv("VLM_MODEL", "qwen2.5vl:7b")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL") or "bge-m3"

REFERENCE_DATE = "2026-12-01"
MAX_ROWS = 200                 # limite du contrat (sql_result)
SQL_TIMEOUT_MS = 5000
VALID_ROLES = {"employee", "manager", "hr_admin"}
