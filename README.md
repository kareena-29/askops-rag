# AskOps

AskOps answers questions about documents you upload and shows the passages each answer came from.

It uses FastAPI, LangGraph, Amazon Bedrock, Amazon S3, Pinecone and PostgreSQL.

## Run it locally

You need Python 3.12, a PostgreSQL 13+ database, a Pinecone account, and an AWS account with an S3 bucket and Bedrock model access.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

```powershell
python scripts/init_db.py
python -m uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000.
