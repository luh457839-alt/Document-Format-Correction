"""Review, verify and resume from frozen decisions using LangGraph checkpoints."""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from time import perf_counter
from typing import TypedDict
from uuid import uuid4
from zipfile import BadZipFile

from docx import Document
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from lxml.etree import XMLSyntaxError
from pydantic import ValidationError

from .agent import DEFAULT_INSTRUCTION, Adviser, parse_local
from .outline import number_headings, topology
from .package import check_package
from .perception import scan
from .semantics import apply_choices, diagnose, inspect_fields, target_rule
from .specification import resolve
from .writer import freeze_edits, repair, verify


@dataclass
class Context:
    # Credentials and uploaded binaries never enter the serialized graph state.
    original: bytes
    template: bytes | None
    instruction: str
    adviser: Adviser | None
    output: bytes | None = None
    interactive: bool = False

    def observations(self, shallow=False):
        return scan(Document(BytesIO(self.original)), shallow=shallow)


class State(TypedDict, total=False):
    signature: str
    variant: str
    spec: dict
    proposed: dict | None
    facts: list
    rows: list
    roles: dict
    plan: dict
    overrides: dict[str, int]
    numbers: dict[str, str]
    pending: list
    history: list
    evidence: dict
    errors: list
    fragments: dict[str, bytes]
    reusable: list[str]


def _rules(state: State, runtime: Runtime[Context]):
    ctx = runtime.context
    spec = resolve(ctx.instruction, ctx.template, ctx.adviser)
    return dict(spec=spec, proposed=ctx.adviser.proposed_rules if ctx.adviser else None)


def _diagnose(state: State, runtime: Runtime[Context]):
    ctx = runtime.context
    variant = state['variant']
    rows = ctx.observations(variant in ('shallow','llm'))
    if not rows and not set(state['spec']['rules']).intersection({'image','table','formula','code'}):
        raise ValueError('未找到可审查的正文段落或特殊结构')
    return dict(facts=diagnose(rows, state['spec'], ctx.adviser, variant))


def _describe(row, source, spec, prefix):
    kind = row['kind']
    role = row['role']
    if role < 0 and kind == 'heading':
        kind = row['kind'] = 'skip'
        row['manual_review'] = True
    if role == 0:
        semantic = '正文'
    elif role > 0 or kind == 'title':
        semantic = '标题'
    else:
        semantic = '待确认' if kind == 'skip' and row.get('manual_review') else '特殊结构'
    rule = target_rule(row, spec['rules'])
    if row['structure']['partial_bold'] and role == 0:
        owner = 'list' if kind == 'list' and 'bold' in spec['rules'].get('list', {}) else '0'
        origin = spec['sources'].get(owner, {}).get('bold', '')
        if not origin.startswith(('用户','模板说明')):
            rule.pop('bold', None)
    skip = kind == 'skip' or (role < 0 and not rule)
    protected = ['正文内容','内联对象']
    if kind in ('list','reference'):
        protected.extend(['自动编号','层级','缩进'])
    if row['structure']['partial_bold'] and 'bold' not in rule:
        protected.append('局部加粗')
    row.update(semantic=semantic, allowed=[] if skip else list(rule), protected=protected)
    if not skip:
        row['issues'].extend(inspect_fields(source, row, rule))
    return dict(kind=kind, rule=rule, prefix=prefix, skip=skip)


def _plan(state: State, runtime: Runtime[Context]):
    rows = apply_choices(state['facts'], state['overrides'])
    spec = state['spec']
    if state['variant'] not in ('llm', 'local'):
        topology(rows)
    roles = {row['id']: row['role'] for row in rows}
    conflicts = [key for key, role in state['overrides'].items() if roles[key] != role]
    if conflicts:
        raise ValueError('复核层级与上级标题或编号存在冲突，请检查段落 ' + '、'.join(conflicts))
    additions, pending = number_headings(rows, spec['numbering'], state['numbers'])
    sources = {row['id']: row for row in runtime.context.observations()}
    plan = {}
    for row in rows:
        key = row['id']
        plan[key] = _describe(row, sources[key], spec, additions.get(key,''))
        if row.get('manual_review') and not any(p['id'] == key for p in pending):
            pending.append(dict(id=key, field='role', reason='、'.join(row['issues'])))
    reusable = [key for key in state.get('fragments', {}) if state['plan'].get(key) == plan.get(key)
                and state['roles'].get(key) == roles.get(key)]
    return dict(rows=rows, roles=roles, plan=plan, pending=pending, history=[], errors=[], evidence={},
                reusable=reusable)


def _write(state: State, runtime: Runtime[Context]):
    ctx = runtime.context
    style_only = state['variant'] == 'style'
    fragments = {k: state['fragments'][k] for k in state['reusable']} if not state['history'] else {}
    ctx.output = repair(ctx.original, state['roles'], state['spec']['rules'],
                        style_only=style_only, retry_ids=state['evidence'].get('failed_ids', []),
                        plan=None if style_only else state['plan'], reuse=fragments)
    return {}


def _validate(state: State, runtime: Runtime[Context]):
    ctx = runtime.context
    if state['variant'] == 'style':
        return {'history': [{'skipped': '仅挂样式实验'}], 'errors': [], 'evidence': {}}
    errors = []
    evidence = dict(schema=False, fingerprint=False, effective=False)
    try:
        check_package(ctx.output)
        evidence['schema'] = True
        evidence.update(verify(ctx.original, ctx.output, state['roles'], state['spec']['rules'], plan=state['plan']))
        errors.extend(evidence.pop('errors'))
        if not errors and not (evidence['fingerprint'] and evidence['effective']):
            errors.append('指纹或格式读回校验失败')
    except (BadZipFile, ValueError, XMLSyntaxError, KeyError) as exc:
        errors.append(str(exc)[:500])
    if errors:
        ctx.output = None
    history = state['history'] + [dict(errors=errors, retry_ids=evidence.get('failed_ids', []))]
    fragments = {}
    if ctx.interactive and not errors:
        fragments = freeze_edits(ctx.output, state['plan'], state['roles'])
    return dict(history=history, evidence=evidence, errors=errors, fragments=fragments)


def _human(state):
    return interrupt({'pending': state['pending']})


def _graph(saver=None):
    builder = StateGraph(State, context_schema=Context)
    previous = START
    for name, node in [('rules',_rules), ('diagnose',_diagnose), ('outline',_plan),
                       ('repair',_write), ('verify',_validate)]:
        builder.add_node(name, node)
        builder.add_edge(previous, name)
        previous = name
    if saver:
        builder.add_node('human', _human)
        builder.add_edge('human', 'outline')

    def route(state):
        if state['errors']:
            return 'repair' if len(state['history']) < 3 else END
        return 'human' if saver else END

    builder.add_conditional_edges('verify', route)
    return builder.compile(checkpointer=saver)


def _signature(ctx, variant):
    parts = ['v2', sha256(ctx.original).hexdigest(), ctx.instruction, variant,
             sha256(ctx.template).hexdigest() if ctx.template is not None else None,
             ctx.adviser.provider if ctx.adviser else None, ctx.adviser.model if ctx.adviser else None]
    return sha256(json.dumps(parts).encode()).hexdigest()


def _run(ctx, choices, variant, interactive, resume_id):
    signature = _signature(ctx, variant)
    inputs = dict(variant=variant, signature=signature, **choices)
    ctx.interactive = bool(interactive or resume_id)
    if not ctx.interactive:
        return _graph().invoke(inputs, context=ctx), None
    database = Path(os.environ.get('COURSE_CHECKPOINT_DB', 'output/course_review.sqlite3'))
    database.parent.mkdir(parents=True, exist_ok=True)
    with SqliteSaver.from_conn_string(str(database)) as saver:
        graph = _graph(saver)
        if resume_id:
            if not re.fullmatch('[a-f0-9]{32}:[a-f0-9-]{36}', resume_id):
                raise ValueError('复核凭据无效，请重新审查原件')
            thread, checkpoint = resume_id.split(':')
            config = {'configurable': dict(thread_id=thread, checkpoint_id=checkpoint)}
            previous = graph.get_state(config)
            if previous.values.get('signature') != signature or 'human' not in previous.next:
                raise ValueError('原件、模板或模型设置与已保存审查不符，请重新审查')
            # Each choice branches from immutable diagnosis. Never replay another
            # request's cached resume value when the same browser retries or forks.
            thread = uuid4().hex
            config = {'configurable': dict(thread_id=thread)}
            graph.update_state(config, previous.values, as_node='verify')
            graph.invoke(None, config, context=ctx, durability='sync')
            inputs = Command(resume=choices)
        else:
            thread = uuid4().hex
            config = {'configurable': dict(thread_id=thread)}
        result = graph.invoke(inputs, config, context=ctx, durability='sync')
        current = graph.get_state({'configurable': dict(thread_id=thread)})
        checkpoint = current.config['configurable']['checkpoint_id']
        return result, thread + ':' + checkpoint


def _report(audit, ctx, state, token):
    evidence = state['evidence']
    spec = state['spec']
    gates = {k:evidence[k] for k in ('schema','fingerprint','effective') if k in evidence}
    special = evidence.get('special_changes', [])
    deferred = evidence.get('special_pending', [])
    pending = state['pending']
    unresolved = bool(deferred or pending)
    changed = bool(special or evidence.get('removed_prefixes') or evidence.get('added_prefixes'))
    changed |= any(r['issues'] and not state['plan'][r['id']]['skip'] and any(
        issue in r['allowed'] or issue == '大纲级别' for issue in r['issues']) for r in state['rows'])
    if ctx.output is None:
        status = 'failed'
    elif ctx.output == ctx.original or (not changed and state['variant'] != 'style'):
        check_package(ctx.original)
        ctx.output = ctx.original
        status = 'waiting' if unresolved else 'unchanged'
    else:
        status = 'partial' if unresolved else 'completed'
    if ctx.template is None:
        compliance = '未提供模板'
    elif status == 'failed':
        compliance = '未完成校验'
    elif spec['conflicts'] or any(r.get('number_kept') for r in state['rows']):
        compliance = '存在偏离'
    elif unresolved:
        compliance = '待复核'
    else:
        compliance = '符合已解析规则'
    audit.update(spec, ok=ctx.output is not None, status=status, rows=state['rows'], gates=gates,
                 reusable_ids=state['reusable'],
                 attempts=len(state['history']), history=state['history'], errors=state['errors'],
                 evidence=evidence, proposed_rules=state['proposed'], pending=pending,
                 removed_prefixes=evidence.get('removed_prefixes', {}),
                 number_additions=evidence.get('added_prefixes', {}),
                 special_changes=special, special_pending=deferred, template_compliance=compliance,
                 execution_compliance={'failed':'未通过','partial':'部分通过','waiting':'待确认'}.get(status,'通过'))
    if ctx.output:
        audit['output_sha256'] = sha256(ctx.output).hexdigest()
        audit['resume_id'] = token


def review(data: bytes, instruction: str = '', *, use_model=False, variant='full',
           overrides: dict[str, int] | None = None, template: bytes | None = None,
           numbers: dict[str,str] | None = None, interactive=False, resume_id=''):
    started = perf_counter()
    ctx = Context(data, template, instruction.strip(), None)
    audit = dict(ok=False, status='failed', rows=[], rules={}, errors=[], attempts=0, gates={}, variant=variant,
                 mode='模型' if use_model else '离线', input_sha256=sha256(data).hexdigest(),
                 template_sha256=sha256(template).hexdigest() if template is not None else None,
                 reused=False, pending=[], warnings=[], conflicts=[], execution_compliance='未通过',
                 template_compliance='未完成校验', semantics='v2')
    try:
        if overrides is None:
            overrides = {}
        if numbers is None:
            numbers = {}
        if not isinstance(overrides, dict) or any(type(v) is not int or v not in range(-1,4)
                                                  for v in overrides.values()):
            raise ValueError('复核角色应为 -1 至 3 的整数')
        if not isinstance(numbers, dict) or any(not isinstance(v,str) for v in numbers.values()):
            raise ValueError('编号格式无效')
        if variant not in ('full','llm','shallow','local','style') or (variant == 'llm' and not use_model):
            raise ValueError('未知实验组或全文基线未启用模型')
        audit.update(overrides=overrides, numbers=numbers)
        check_package(data, validate=False)
        ctx.adviser = Adviser() if use_model else None
        choices = dict(overrides=overrides, numbers=numbers)
        state, token = _run(ctx, choices, variant, interactive, resume_id)
        audit['reused'] = bool(resume_id)
        _report(audit, ctx, state, token)
    except ValidationError:
        audit['errors'] = ['格式参数超出支持范围']
    except (ValueError, BadZipFile, XMLSyntaxError) as exc:
        audit['errors'] = [str(exc)[:500]]
    except Exception as exc:
        audit['errors'] = [f'审查中止，原件保留 ({type(exc).__name__})']
    adviser = ctx.adviser
    audit.update(provider=adviser.provider if adviser else None, tokens=adviser.tokens if adviser else 0,
                 calls=adviser.calls if adviser else 0, model=adviser.model if adviser else None,
                 elapsed_ms=round((perf_counter()-started)*1000, 2))
    return audit, ctx.output if audit['ok'] else None
