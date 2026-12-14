import logging
import uuid
from pathlib import Path
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from app.aws import client
from app.config import settings
from app.db import audit, connection
from app.demo_context import Principal, principal
from app.guardrails import BLOCKED_OUTPUT_MESSAGE, classify_input
from app.memory import history, list_messages, save_turn
from app.rag import chat
from worker.ingest import process_s3_key

log = logging.getLogger(__name__)

BASE = Path(__file__).resolve().parent
ALLOWED_TYPES = {'.pdf', '.docx', '.txt', '.md'}
APPROVAL_TRIGGERS = ('delete', 'export', 'send to', 'update policy')

app = FastAPI(title='AskOps', docs_url='/api/docs')
app.mount('/static', StaticFiles(directory=BASE / 'static'), name='static')
templates = Jinja2Templates(directory=BASE / 'templates')


class Upload(BaseModel):
    filename: str = Field(min_length=1, max_length=180)


class CompleteUpload(BaseModel):
    document_id: uuid.UUID


class Ask(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    conversation_id: uuid.UUID | None = None


class Feedback(BaseModel):
    rating: int = Field(ge=-1, le=1)
    note: str = Field(default='', max_length=500)


class ApprovalDecision(BaseModel):
    approve: bool


def require_admin(user: Principal = Depends(principal)) -> Principal:
    if not user.admin:
        raise HTTPException(403, 'Admin only')
    return user


@app.get('/', response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(request=request, name='index.html')


@app.get('/health/live')
def live():
    return {'status': 'alive'}


@app.get('/health/ready')
def ready():
    try:
        with connection() as conn:
            conn.execute('SELECT 1').fetchone()
        return {'status': 'ready'}
    except Exception as exc:
        log.exception('Readiness check failed')
        raise HTTPException(503, 'Database unavailable') from exc


@app.post('/api/documents/uploads')
def create_upload(body: Upload, user: Principal = Depends(principal)):
    suffix = Path(body.filename).suffix.lower()
    if suffix not in ALLOWED_TYPES:
        raise HTTPException(400, 'Allowed types: PDF, DOCX, TXT, MD')

    document_id = str(uuid.uuid4())
    key = f'tenants/{user.tenant}/incoming/{document_id}/v1{suffix}'
    with connection() as conn:
        conn.execute(
            '''INSERT INTO documents
                   (id, tenant_id, title, owner_sub, allowed_groups, s3_key, status, current_version)
               VALUES (%s, %s, %s, %s, %s, %s, 'pending', 1)''',
            (document_id, user.tenant, body.filename, user.subject, ['workspace'], key),
        )
        audit(conn, user.subject, user.tenant, 'upload_requested', {'document_id': document_id})

    content_type = 'application/octet-stream'
    upload_url = client('s3').generate_presigned_url(
        'put_object',
        Params={'Bucket': settings().s3_bucket, 'Key': key, 'ContentType': content_type},
        ExpiresIn=300,
    )
    return {
        'document_id': document_id,
        'upload_url': upload_url,
        'headers': {'Content-Type': content_type},
    }


@app.post('/api/documents/complete')
def complete_upload(body: CompleteUpload, user: Principal = Depends(principal)):
    with connection() as conn:
        row = conn.execute(
            'SELECT s3_key, status FROM documents WHERE id = %s AND tenant_id = %s',
            (body.document_id, user.tenant),
        ).fetchone()

    if not row:
        raise HTTPException(404, 'Document not found')
    if row['status'] == 'ready':
        return {'status': 'ready'}
    if row['status'] == 'processing':
        raise HTTPException(409, 'Already processing')

    try:
        process_s3_key(row['s3_key'])
    except Exception as exc:
        raise HTTPException(502, 'Ingestion failed. Check the server logs for details.') from exc
    return {'status': 'ready'}


@app.get('/api/documents')
def documents(user: Principal = Depends(principal)):
    with connection() as conn:
        rows = conn.execute(
            '''SELECT id, title, status, current_version, created_at, allowed_groups
               FROM documents
               WHERE tenant_id = %s AND (allowed_groups && %s::text[] OR owner_sub = %s)
               ORDER BY created_at DESC LIMIT 100''',
            (user.tenant, list(user.groups), user.subject),
        ).fetchall()
    return {'documents': rows}


@app.post('/api/chat')
def ask(body: Ask, user: Principal = Depends(principal)):
    reason = classify_input(body.question)
    if reason:
        with connection() as conn:
            audit(conn, user.subject, user.tenant, 'guardrail_input_blocked', {'reason': reason})
        raise HTTPException(400, f'Input guardrail blocked this request ({reason}).')

    question = body.question.lower()
    if settings().hitl_enabled and any(trigger in question for trigger in APPROVAL_TRIGGERS):
        with connection() as conn:
            row = conn.execute(
                '''INSERT INTO approvals (tenant_id, requester, question, status)
                   VALUES (%s, %s, %s, 'pending') RETURNING id''',
                (user.tenant, user.subject, body.question),
            ).fetchone()
            approval_id = str(row['id'])
            audit(conn, user.subject, user.tenant, 'approval_requested', {'id': approval_id})
        return {
            'answer': 'This request needs an administrator decision. Open Approvals to review it.',
            'sources': [],
            'status': 'pending_approval',
            'approval_id': approval_id,
        }

    conversation_id = body.conversation_id or uuid.uuid4()
    result = chat(user, body.question, history(user.tenant, conversation_id))
    save_turn(user.tenant, conversation_id, body.question, result['answer'])

    if result['answer'] == BLOCKED_OUTPUT_MESSAGE:
        with connection() as conn:
            audit(conn, user.subject, user.tenant, 'guardrail_output_blocked',
                  {'conversation_id': str(conversation_id)})
        result['status'] = 'guardrail_blocked'
        result['sources'] = []

    return {**result, 'conversation_id': str(conversation_id)}


@app.get('/api/conversations/{conversation_id}/messages')
def conversation_messages(conversation_id: uuid.UUID, user: Principal = Depends(principal)):
    return {
        'conversation_id': str(conversation_id),
        'messages': list_messages(user.tenant, conversation_id),
    }


@app.post('/api/feedback')
def feedback(body: Feedback, user: Principal = Depends(principal)):
    with connection() as conn:
        conn.execute(
            'INSERT INTO feedback (tenant_id, actor, rating, note) VALUES (%s, %s, %s, %s)',
            (user.tenant, user.subject, body.rating, body.note),
        )
    return {'saved': True}


@app.get('/api/approvals')
def list_approvals(user: Principal = Depends(require_admin)):
    with connection() as conn:
        rows = conn.execute(
            '''SELECT id, requester, question, status, reviewer, created_at, reviewed_at
               FROM approvals WHERE tenant_id = %s
               ORDER BY created_at DESC LIMIT 100''',
            (user.tenant,),
        ).fetchall()
    return {'approvals': rows}


@app.post('/api/approvals/{approval_id}/decision')
def decide(approval_id: uuid.UUID, body: ApprovalDecision, user: Principal = Depends(require_admin)):
    status = 'approved' if body.approve else 'rejected'
    with connection() as conn:
        row = conn.execute(
            '''UPDATE approvals SET status = %s, reviewer = %s, reviewed_at = now()
               WHERE id = %s AND tenant_id = %s AND status = 'pending' RETURNING id''',
            (status, user.subject, approval_id, user.tenant),
        ).fetchone()
        if not row:
            raise HTTPException(404, 'Pending approval not found')
        audit(conn, user.subject, user.tenant, 'approval_decided',
              {'id': str(approval_id), 'approved': body.approve})
    return {'status': status, 'executed': False}


@app.get('/api/admin/metrics')
def metrics(user: Principal = Depends(require_admin)):
    with connection() as conn:
        document_counts = conn.execute(
            'SELECT status, count(*) AS total FROM documents WHERE tenant_id = %s GROUP BY status ORDER BY status',
            (user.tenant,),
        ).fetchall()
        feedback_counts = conn.execute(
            'SELECT rating, count(*) AS total FROM feedback WHERE tenant_id = %s GROUP BY rating ORDER BY rating DESC',
            (user.tenant,),
        ).fetchall()
    return {'documents': document_counts, 'feedback': feedback_counts}


@app.get('/api/admin/guardrails')
def guardrail_metrics(user: Principal = Depends(require_admin)):
    with connection() as conn:
        rows = conn.execute(
            '''SELECT action, count(*) AS total FROM audit_events
               WHERE tenant_id = %s
                 AND action IN ('guardrail_input_blocked', 'guardrail_output_blocked')
               GROUP BY action ORDER BY action''',
            (user.tenant,),
        ).fetchall()
    return {'events': rows}
