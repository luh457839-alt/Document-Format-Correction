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
from .operations import authorize, counts, readback, validate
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
    model_identity: tuple[str | None, ...] = (None, None)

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
    mode: str
    decisions: dict[str,str]
    edits: dict
    operations: list
    authorized: dict
    approved_rules: dict
    invalidated: list[str]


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
    spec = dict(state['spec'], warnings=list(state['spec']['warnings']))
    return dict(facts=diagnose(rows, spec, ctx.adviser, variant), spec=spec)


def _describe(row, source, spec, prefix, edits):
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
    if edits:
        if kind not in ('body','list','heading','caption','table_caption','title','student','teacher',
                         'abstract','keywords','reference') and not kind.startswith('custom_'):
            raise ValueError('请先确认可编辑的段落角色')
        if kind in ('list','reference') and 'indent' in edits:
            raise ValueError('列表与文献缩进由原结构维护')
        rule.update(edits)
    if row['structure']['partial_bold'] and role == 0:
        owner = 'list' if kind == 'list' and 'bold' in spec['rules'].get('list', {}) else '0'
        origin = spec['sources'].get(owner, {}).get('bold', '')
        if 'bold' not in edits and not origin.startswith(('用户','模板说明')):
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
    if state['edits'].keys() - roles.keys():
        raise ValueError('自定义样式引用未知段落')
    conflicts = [key for key, role in state['overrides'].items() if roles[key] != role]
    if conflicts:
        raise ValueError('复核层级与上级标题或编号存在冲突，请检查段落 ' + '、'.join(conflicts))
    numbers = {key:value for key,value in state['numbers'].items()
               if state['overrides'].get(key, 1) > 0}
    additions, pending = number_headings(rows, spec['numbering'], numbers)
    sources = {row['id']: row for row in runtime.context.observations()}
    plan = {}
    for row in rows:
        key = row['id']
        plan[key] = _describe(row, sources[key], spec, additions.get(key,''), state['edits'].get(key, {}))
        if row.get('manual_review') and not any(p['id'] == key for p in pending):
            pending.append(dict(id=key, field='role', reason='、'.join(row['issues'])))
    return dict(rows=rows, roles=roles, plan=plan, numbers=numbers, pending=pending,
                history=[], errors=[], evidence={})


def _approve(state: State, runtime: Runtime[Context]):
    if state['mode'] == 'benchmark':
        return dict(operations=[], authorized=state['plan'], approved_rules=state['spec']['rules'],
                    reusable=[], invalidated=[])
    return authorize(state, runtime.context.original)


def _write(state: State, runtime: Runtime[Context]):
    ctx = runtime.context
    style_only = state['variant'] == 'style'
    fragments = {k: state['fragments'][k] for k in state['reusable']} if not state['history'] else {}
    if state['mode'] != 'benchmark' and not any(op['status']=='applied' for op in state['operations']):
        ctx.output = ctx.original
        return {}
    ctx.output = repair(ctx.original, state['roles'], state['approved_rules'],
                        style_only=style_only, retry_ids=state['evidence'].get('failed_ids', []),
                        plan=None if style_only else state['authorized'], reuse=fragments)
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
        evidence.update(verify(ctx.original, ctx.output, state['roles'], state['approved_rules'], plan=state['authorized']))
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
        fragments = freeze_edits(ctx.output, state['authorized'], state['roles'])
    return dict(history=history, evidence=evidence, errors=errors, fragments=fragments)


def _human(state):
    approvals = [op['id'] for op in state['operations'] if op['status']=='pending']
    return interrupt({'pending': state['pending'], 'approvals': approvals})


def _graph(saver=None):
    builder = StateGraph(State, context_schema=Context)
    previous = START
    for name, node in [('rules',_rules), ('diagnose',_diagnose), ('outline',_plan),
                       ('approve',_approve), ('repair',_write), ('verify',_validate)]:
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
    parts = ['v3', sha256(ctx.original).hexdigest(), ctx.instruction, variant,
             sha256(ctx.template).hexdigest() if ctx.template is not None else None,
             *ctx.model_identity]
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
    spec = dict(state['spec'], conflicts=list(state['spec']['conflicts']))
    for row in state['rows']:
        changes = state['edits'].get(row['id'], {})
        template = target_rule(row, spec['template_rules'])
        for name, value in changes.items():
            if name in template and template[name] != value:
                spec['conflicts'].append(dict(target=row['id'], field=name, template=template[name], user=value))
    gates = {k:evidence[k] for k in ('schema','fingerprint','effective') if k in evidence}
    special = evidence.get('special_changes', [])
    deferred = evidence.get('special_pending', [])
    pending = state['pending']
    ops = state['operations']
    if ctx.output and state['mode'] != 'benchmark':
        ops, levels = readback(state,ctx.output)
        for row in state['rows']:
            row['applied_role'] = levels.get(row['id'], row['level'])
    elif not ctx.output:
        for op in ops:
            if op['status']=='applied':
                op['status'] = 'failed'
    stats = counts(ops)
    approvals = stats.get('pending', 0)
    unresolved = bool(deferred or pending or approvals or any(
        op['status']=='blocked' and not op['depends_on'] for op in ops))
    changed = bool(special or evidence.get('removed_prefixes') or evidence.get('added_prefixes'))
    changed |= any(r['issues'] and not state['plan'][r['id']]['skip'] and any(
        issue in r['allowed'] or issue == '大纲级别' for issue in r['issues']) for r in state['rows'])
    if ctx.output is None:
        status = 'failed'
    elif state['mode']=='inspect':
        status = 'inspected'
    elif ctx.output == ctx.original or (not changed and state['mode']=='benchmark' and state['variant'] != 'style'):
        check_package(ctx.original)
        ctx.output = ctx.original
        status = 'waiting' if unresolved else 'unchanged'
    else:
        status = 'partial' if unresolved else 'completed'
    if ctx.template is None:
        compliance = '未提供模板'
    elif status == 'failed':
        compliance = '未完成校验'
    elif state['mode']=='inspect':
        compliance = '仅审查，未执行'
    elif spec['conflicts'] or any(r.get('number_kept') for r in state['rows']) or stats.get('rejected'):
        compliance = '存在偏离'
    elif unresolved:
        compliance = '待复核'
    else:
        compliance = '符合已解析规则'
    audit.update(spec, ok=ctx.output is not None, status=status, rows=state['rows'], gates=gates,
                 operations=ops, operation_counts=stats, approval_count=approvals,
                 decisions=state['decisions'], invalidated=state['invalidated'], numbers=state['numbers'],
                 reusable_ids=state['reusable'],
                 attempts=len(state['history']), history=state['history'], errors=state['errors'],
                 evidence=evidence, proposed_rules=state['proposed'], pending=pending,
                 removed_prefixes=evidence.get('removed_prefixes', {}),
                 number_additions=evidence.get('added_prefixes', {}),
                 special_changes=special, special_pending=deferred, template_compliance=compliance,
                 execution_compliance={'failed':'未通过','partial':'部分通过','waiting':'待确认',
                                       'inspected':'仅审查，未执行'}.get(status,'通过'))
    if ctx.output:
        audit['output_sha256'] = sha256(ctx.output).hexdigest()
        audit['resume_id'] = token


def review(data: bytes, instruction: str = '', *, use_model=False, variant='full',
           overrides: dict[str, int] | None = None, template: bytes | None = None,
           numbers: dict[str,str] | None = None, interactive=False, resume_id='',
           mode=None, decisions=None, edits=None, saved_model=None, model_id=None, site=None):
    started = perf_counter()
    ctx = Context(data, template, instruction.strip(), None)
    policy = mode if mode is not None else 'hybrid'
    audit = dict(ok=False, status='failed', rows=[], rules={}, errors=[], attempts=0, gates={}, variant=variant,
                 mode=policy, model_mode='模型' if use_model else '离线', input_sha256=sha256(data).hexdigest(),
                 template_sha256=sha256(template).hexdigest() if template is not None else None,
                 reused=False, pending=[], warnings=[], conflicts=[], execution_compliance='未通过',
                 template_compliance='未完成校验', semantics='v2', operations=[], approval_count=0)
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
        decisions = {} if decisions is None else decisions
        edits = {} if edits is None else edits
        if policy != 'benchmark' or interactive or resume_id:
            edits = validate(policy,decisions,edits)
        if variant != 'full' and policy != 'benchmark':
            raise ValueError('消融配置仅供评测命令使用')
        audit.update(overrides=overrides, numbers=numbers, edits=edits, decisions=decisions)
        check_package(data, validate=False)
        if use_model:
            if resume_id and saved_model:
                # The version store supplied the original provider and model.
                # Recovery starts at the human node, so no live client is needed.
                ctx.model_identity = saved_model
            else:
                ctx.adviser = Adviser(model_id, site=site) if site else Adviser(model_id)
                ctx.model_identity = (ctx.adviser.provider, ctx.adviser.model)
                if site:
                    ctx.model_identity += (site.id,)
                    audit['model_site'] = site.public()
        choices = dict(overrides=overrides, numbers=numbers, mode=policy, decisions=decisions, edits=edits)
        state, token = _run(ctx, choices, variant, interactive, resume_id)
        audit['reused'] = bool(resume_id)
        _report(audit, ctx, state, token)
    except ValidationError:
        audit['errors'] = ['格式参数超出支持范围']
    except (ValueError, BadZipFile, XMLSyntaxError) as exc:
        audit['errors'] = [str(exc)[:500]]
    except Exception as exc:
        audit['errors'] = [f'审查中止，原件保留 ({type(exc).__name__})']
    finally:
        if site and ctx.adviser:
            ctx.adviser.close()
    adviser = ctx.adviser
    audit.update(provider=ctx.model_identity[0], tokens=adviser.tokens if adviser else 0,
                 calls=adviser.calls if adviser else 0, model=ctx.model_identity[1],
                 elapsed_ms=round((perf_counter()-started)*1000, 2))
    return audit, ctx.output if audit['ok'] else None
