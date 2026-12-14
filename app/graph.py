from typing import Any, TypedDict
from langgraph.graph import END, START, StateGraph
from app.aws import answer, embed
from app.config import settings
from app.guardrails import check_input, check_output
from app.observability import trace
from app.vector import search


class State(TypedDict, total=False):
    question: str
    principal: Any
    history: list
    passages: list
    sources: list
    answer: str
    status: str


@trace("guard")
def guard(state):
    return {'question': check_input(state['question'])}


@trace("retrieve")
def retrieve(state):
    user = state['principal']
    question = state['question']
    previous = [m['content'] for m in state.get('history', []) if m['role'] == 'user']
    query = f'{previous[-1]}\nFollow-up: {question}' if previous else question

    hits = search(user.tenant, embed(query), user.groups, user.subject)
    passages = [hit for hit in hits if hit['score'] >= settings().min_relevance]
    sources = [
        {
            'index': number,
            'document_id': hit['metadata'].get('document_id', ''),
            'title': hit['metadata'].get('title', ''),
            'page': int(hit['metadata'].get('page', 1)),
            'excerpt': hit['metadata'].get('text', '')[:320],
        }
        for number, hit in enumerate(passages, start=1)
    ]
    return {'passages': passages, 'sources': sources}


def route(state):
    return 'generate' if state['passages'] else 'no_evidence'


@trace("no_evidence")
def no_evidence(state):
    return {
        'answer': 'I could not find supporting evidence in the documents you can access.',
        'status': 'no_evidence',
    }


@trace("generate")
def generate(state):
    evidence = '\n\n'.join(
        f"[{number}] {hit['metadata'].get('title', 'Document')}, "
        f"page {int(hit['metadata'].get('page', 1))}: {hit['metadata'].get('text', '')}"
        for number, hit in enumerate(state['passages'], start=1)
    )
    return {
        'answer': answer(state['question'], evidence, state.get('history', [])),
        'status': 'answered',
    }


@trace("validate")
def validate(state):
    return {'answer': check_output(state['answer'])}


def make_graph():
    builder = StateGraph(State)
    builder.add_node('guard', guard)
    builder.add_node('retrieve', retrieve)
    builder.add_node('no_evidence', no_evidence)
    builder.add_node('generate', generate)
    builder.add_node('validate', validate)

    builder.add_edge(START, 'guard')
    builder.add_edge('guard', 'retrieve')
    builder.add_conditional_edges('retrieve', route, {'generate': 'generate', 'no_evidence': 'no_evidence'})
    builder.add_edge('generate', 'validate')
    builder.add_edge('validate', END)
    builder.add_edge('no_evidence', END)
    return builder.compile()


graph = make_graph()


@trace("chat")
def chat(user, question, history=None):
    result = graph.invoke({'principal': user, 'question': question, 'history': history or []})
    return {
        'answer': result['answer'],
        'sources': result.get('sources', []),
        'status': result.get('status', 'answered'),
    }
