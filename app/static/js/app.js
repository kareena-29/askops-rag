const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
const CONVERSATION_KEY = 'askops_conversation_id';
const VIEWS = ['chat', 'docs', 'approval', 'admin'];
const LOADERS = { docs: loadDocuments, approval: loadApprovals, admin: loadActivity };

const $ = id => document.getElementById(id);

let conversationId = sessionStorage.getItem(CONVERSATION_KEY) || startConversation();
let toastTimer;

function startConversation() {
  const id = crypto.randomUUID();
  sessionStorage.setItem(CONVERSATION_KEY, id);
  return id;
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(label, className, onClick) {
  const node = element('button', className, label);
  node.type = 'button';
  node.onclick = onClick;
  return node;
}

function toast(text) {
  clearTimeout(toastTimer);
  $('toast').textContent = text;
  $('toast').classList.remove('hidden');
  toastTimer = setTimeout(() => $('toast').classList.add('hidden'), 4000);
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : `Request failed (${response.status}).`;
    throw new Error(detail);
  }
  return data;
}

function showView(name) {
  for (const view of VIEWS) {
    $(`${view}View`).classList.toggle('hidden', view !== name);
    $(`${view}Tab`).classList.toggle('active', view === name);
  }
  LOADERS[name]?.();
}

function addMessage(text, kind) {
  const message = element('div', `message ${kind}`);
  message.append(element('div', 'message-text', text));
  $('messages').append(message);
  $('messages').scrollTop = $('messages').scrollHeight;
  return message;
}

function addSources(message, sources) {
  const list = element('div', 'sources');
  for (const source of sources) {
    const item = element('details');
    item.append(
      element('summary', '', `[${source.index}] ${source.title}, page ${source.page}`),
      element('p', '', source.excerpt),
    );
    list.append(item);
  }
  message.append(list);

  const helpful = button('This helped', 'secondary', async () => {
    helpful.disabled = true;
    try {
      await api('/api/feedback', { rating: 1 });
      toast('Thanks, your feedback was saved.');
    } catch (error) {
      helpful.disabled = false;
      toast(error.message);
    }
  });
  message.append(helpful);
}

async function askQuestion(event) {
  event.preventDefault();
  const question = $('question').value.trim();
  if (question.length < 3) {
    toast('Please type a longer question.');
    return;
  }

  const submit = $('chatForm').querySelector('button');
  const askedIn = conversationId;
  submit.disabled = true;
  $('question').value = '';
  addMessage(question, 'user');
  const loading = addMessage('Searching your documents...', 'assistant loading');

  try {
    const result = await api('/api/chat', { question, conversation_id: askedIn });
    if (askedIn !== conversationId) return;
    loading.remove();
    const message = addMessage(result.answer, 'assistant');
    if (result.sources.length) addSources(message, result.sources);
    if (result.status === 'pending_approval') {
      message.append(button('Open Approvals', 'secondary', () => showView('approval')));
    }
    $('messages').scrollTop = $('messages').scrollHeight;
  } catch (error) {
    loading.remove();
    if (askedIn === conversationId) addMessage(error.message, 'assistant error');
  } finally {
    submit.disabled = false;
  }
}

function showRows(root, rows, emptyText) {
  root.replaceChildren(...(rows.length ? rows : [element('div', 'row empty', emptyText)]));
}

async function loadDocuments() {
  try {
    const { documents } = await api('/api/documents');
    const rows = documents.map(item => {
      const row = element('div', 'row');
      row.append(element('span', '', item.title), element('span', `status ${item.status}`, item.status));
      return row;
    });
    showRows($('docs'), rows, 'No documents yet. Upload one to get started.');
  } catch (error) {
    showRows($('docs'), [], error.message);
  }
}

async function uploadDocument(event) {
  event.preventDefault();
  const file = $('file').files[0];
  if (!file) return;
  if (file.size > MAX_UPLOAD_BYTES) {
    toast('That file is over 10 MB. Choose a smaller one.');
    return;
  }

  const submit = $('uploadForm').querySelector('button');
  submit.disabled = true;
  submit.textContent = 'Uploading...';
  try {
    const upload = await api('/api/documents/uploads', { filename: file.name });
    const stored = await fetch(upload.upload_url, { method: 'PUT', headers: upload.headers, body: file })
      .catch(() => { throw new Error('Could not reach S3. Check the bucket CORS settings.'); });
    if (!stored.ok) throw new Error(`S3 rejected the upload (${stored.status}).`);

    submit.textContent = 'Processing...';
    await api('/api/documents/complete', { document_id: upload.document_id });
    $('uploadForm').reset();
    toast('Document is ready. You can ask about it now.');
  } catch (error) {
    toast(error.message);
  } finally {
    submit.disabled = false;
    submit.textContent = 'Upload document';
    loadDocuments();
  }
}

async function decide(approval, approve, actions) {
  const word = approve ? 'Approve' : 'Reject';
  if (!confirm(`${word} this request? Your decision is recorded, but no action is carried out.`)) return;

  const buttons = actions.querySelectorAll('button');
  buttons.forEach(node => { node.disabled = true; });
  try {
    const result = await api(`/api/approvals/${encodeURIComponent(approval.id)}/decision`, { approve });
    toast(`Request ${result.status}.`);
    await loadApprovals();
  } catch (error) {
    buttons.forEach(node => { node.disabled = false; });
    toast(error.message);
  }
}

function approvalCard(approval) {
  const card = element('article', 'approval');
  const head = element('div', 'approval-head');
  head.append(
    element('strong', '', approval.question),
    element('span', `status ${approval.status}`, approval.status),
  );
  card.append(head);
  card.append(element('p', '', `Requested by ${approval.requester}, ${new Date(approval.created_at).toLocaleString()}`));

  if (approval.status === 'pending') {
    const actions = element('div', 'approval-actions');
    actions.append(
      button('Approve', 'primary', () => decide(approval, true, actions)),
      button('Reject', 'secondary', () => decide(approval, false, actions)),
    );
    card.append(actions);
  } else {
    card.append(element('p', '', `Reviewed by ${approval.reviewer}, ${new Date(approval.reviewed_at).toLocaleString()}`));
  }
  return card;
}

async function loadApprovals() {
  try {
    const { approvals } = await api('/api/approvals');
    const pending = approvals.filter(item => item.status === 'pending').length;
    $('approvalSummary').textContent = approvals.length ? `${pending} waiting, ${approvals.length} in total` : 'No requests yet.';
    $('approvalList').replaceChildren(...approvals.map(approvalCard));
  } catch (error) {
    $('approvalSummary').textContent = error.message;
    $('approvalList').replaceChildren();
  }
}

function countRow(label, total) {
  const row = element('div', 'row');
  row.append(element('span', '', label), element('span', 'count', total));
  return row;
}

async function loadActivity() {
  const ratings = { 1: 'Helpful', 0: 'Neutral', '-1': 'Not helpful' };
  const guardrails = { guardrail_input_blocked: 'Questions', guardrail_output_blocked: 'Answers' };
  try {
    const [metrics, blocked] = await Promise.all([api('/api/admin/metrics'), api('/api/admin/guardrails')]);
    showRows($('documentStats'), metrics.documents.map(item => countRow(item.status, item.total)), 'No documents yet.');
    showRows($('feedbackStats'), metrics.feedback.map(item => countRow(ratings[item.rating], item.total)), 'No feedback yet.');
    showRows($('guardrailStats'), blocked.events.map(item => countRow(guardrails[item.action], item.total)), 'Nothing blocked yet.');
  } catch (error) {
    for (const id of ['documentStats', 'feedbackStats', 'guardrailStats']) showRows($(id), [], error.message);
  }
}

for (const view of VIEWS) $(`${view}Tab`).onclick = () => showView(view);

document.querySelectorAll('[data-q]').forEach(node => {
  node.onclick = () => {
    $('question').value = node.dataset.q;
    $('question').focus();
  };
});

$('question').onkeydown = event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!$('chatForm').querySelector('button').disabled) $('chatForm').requestSubmit();
  }
};

$('newChat').onclick = () => {
  conversationId = startConversation();
  $('messages').replaceChildren();
  $('question').focus();
};

$('chatForm').onsubmit = askQuestion;
$('uploadForm').onsubmit = uploadDocument;
$('refreshApprovals').onclick = loadApprovals;
