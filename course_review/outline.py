"""Evidence-based hierarchy checks and numbering suggestions for the format plan."""
import re

from .perception import prefix_level


def _number(text):
    if match := re.match(r'^\s*(\d+(?:[.．]\d+){0,2})(?=\s|[、.．\u4e00-\u9fff])', text):
        return [int(n) for n in re.split('[.．]', match[1])]
    if match := re.match(r'^\s*(?:第([零一二三四五六七八九十\d]+)[章节]|([一二三四五六七八九十]+)、)', text):
        token = match[1] or match[2]
        if token.isdigit():
            return [int(token)]
        digits = '零一二三四五六七八九'
        left, sep, right = token.partition('十')
        if len(left) <= 1 and len(right) <= 1 and '十' not in right:
            return [(digits.index(left or '一') * 10 + digits.index(right)) if sep else digits.index(left)]
    return []


def _infer_first_parent(rows):
    """Repair the logical counter only when two children and a sibling agree."""
    headings = [row for row in rows if row['role'] > 0]
    if len(headings) < 4 or headings[0]['role'] != 1:
        return
    first = _number(headings[1]['text'])
    if len(first) != 2 or first[1] != 1 or first[0] < 1:
        return
    chapter = first[0]
    if _number(headings[0]['text']) == [chapter]:
        return
    if _number(headings[2]['text']) != [chapter, 2]:
        return
    sibling = next((_number(r['text']) for r in headings[3:] if r['role'] == 1), [])
    if sibling == [chapter + 1]:
        headings[0]['logical_number'] = chapter
        headings[0]['manual_review'] = True
        headings[0]['issues'].append(f'依据连续子节推断章号为 {chapter}，保留原文，请核对编号')


def sibling_gap(previous, following):
    left, right = _number(previous), _number(following)
    if left and left[:-1] == right[:-1] and right and right[-1] == left[-1] + 2:
        return len(left)
    return None


def topology(rows):
    """Track the parent stack, resetting descendant counters on each sibling."""
    _infer_first_parent(rows)
    stack = []
    # A pasted excerpt can start below H1. Two independent siblings can
    # establish the missing parent path without creating phantom paragraphs.
    headings = [row for row in rows if row['role'] > 0]
    if headings:
        first = _number(headings[0]['text'])
        if len(first) > 1 and any(
                path and path[:-1] == first[:-1] and path[-1] > first[-1]
                for path in (_number(row['text']) for row in headings[1:3])):
            stack = first[:-1]
    for i, row in enumerate(rows):
        level = row['role']
        if level <= 0:
            continue
        path = [row['logical_number']] if 'logical_number' in row else _number(row['text'])
        trusted = row.get('heading_style') or row.get('reason') == '人工复核'
        if len(path) > 1 and not trusted:
            level = len(path)
        if level > len(stack)+1 and row.get('heading_style'):
            row['number_conflict'] = '上级标题缺失，保留原层级并核对编号'
            continue
        level = min(level, len(stack) + 1)
        if level != row['role']:
            row['issues'].append(f'层级调整 H{row["role"]} → H{level}')
            row['role'] = level
        number = path[-1] if path else None
        if len(path) > 1 and path[:-1] != stack[:level-1]:
            if trusted:
                row['number_conflict'] = '标题层级已知，但编号与父章节不一致'
                continue
            row['role'] = -1
            row['issues'].append('父编号不匹配，保留原段待复核')
            continue
        if len(stack) >= level and number is not None and number != stack[level-1] + 1:
            # Backtrack a spurious preceding sibling if the next number confirms this sequence.
            previous = next((r for r in reversed(rows[:i]) if r['role'] == level), None)
            following = next((_number(r['text']) for r in rows[i+1:] if 0 < r['role'] <= level), [])
            if previous is None or (not _number(previous['text']) and number == 1):
                pass  # Start a numbered chapter sequence after unnumbered front matter.
            elif (following == path[:-1] + [number + 1] and number == stack[level-1]
                    and len(stack) == level and previous.get('score', 0) < row.get('score', 0)):
                previous['role'] = -1
                previous['issues'].append('回溯排除重复编号')
            else:
                if trusted:
                    row['number_conflict'] = '同级编号不连续，保留编号并核对'
                else:
                    row['role'] = -1
                    row['issues'].append('同级编号不连续，保留原段待复核')
                continue
        inferred = stack[level-1] + 1 if len(stack) >= level else 1
        stack = stack[:level-1] + [number if number is not None else inferred]


def _chinese(value):
    digits = '零一二三四五六七八九'
    if value < 10:
        return digits[value]
    if value > 99:
        raise ValueError('中文序号仅支持 1 至 99')
    tens, ones = divmod(value, 10)
    return (digits[tens] if tens > 1 else '') + '十' + (digits[ones] if ones else '')


def _format(path, style):
    if style == 'chinese':
        return _chinese(path[-1]) + '、 '
    if style == 'chapter':
        return '第' + _chinese(path[-1]) + '章 '
    if style == 'arabic':
        return str(path[-1]) + '. '
    return '.'.join(map(str, path)) + ' '


def _sibling(rows, index, step):
    level = rows[index]['role']
    j = index + step
    while 0 <= j < len(rows):
        candidate = rows[j]
        if candidate.get('manual_review') or 0 < candidate['role'] < level:
            break
        if candidate['role'] == level:
            return _number(candidate['text']), candidate['id']
        j += step
    return [], None


def _match_style(row, style):
    text = row['text'].strip()
    if style == 'decimal':
        return bool(re.match(r'^\d+', text)) and len(_number(text)) == row['role']
    if style == 'arabic':
        return bool(re.match(r'^\d+[.．](?!\d)', text))
    if style == 'chapter':
        return text.startswith('第') and '章' in text
    return bool(re.match(r'^[一二三四五六七八九十百]+[、.．]', text))


def number_headings(rows, numbering, manual):
    """Only fill a unique gap between two numbered siblings. Never edit existing text."""
    pending, additions = [], {}
    choices = set(manual)
    for index, row in enumerate(rows):
        key, level = row['id'], row['role']
        if level <= 0:
            continue
        style = numbering.get(str(level))
        original = _number(row['text'])
        if not style and not row.get('number_conflict'):
            continue
        if style == 'none' and not (original or row['structure']['automatic']):
            continue
        if manual.get(key) == '':
            choices.discard(key)
            row['issues'].append('人工确认保留原编号')
            row['number_kept'] = True
            continue
        if row['structure']['automatic'] and style != 'none' and not row.get('number_conflict'):
            continue
        if original and _match_style(row, style) and not row.get('number_conflict') and style != 'none':
            continue
        left, left_id = _sibling(rows, index, -1)
        right, right_id = _sibling(rows, index, 1)
        depth = level if style == 'decimal' else 1
        certain = (len(left) == depth == len(right) and left[:-1] == right[:-1]
                   and right[-1] == left[-1] + 2 and left[-1] < 999)
        if row.get('number_conflict'):
            reason = '已有编号或层级需确认。' + row['number_conflict']
        elif original or prefix_level(row['text']) or style == 'none':
            reason = '已有编号与规范不符，保留原文字，请人工核对'
        elif not row['prefix_safe']:
            reason = '标题含复杂结构，保留编号待复核'
        elif key in manual:
            choices.discard(key)
            value = manual[key]
            if not re.fullmatch(r'[1-9]\d{0,2}(?:\.[1-9]\d{0,2}){0,2}', value):
                raise ValueError('请确认编号仅含正整数和点号')
            path = list(map(int, value.split('.')))
            if len(path) != depth or any(path[:-1] != adjacent[:-1] for adjacent in (left, right) if adjacent):
                raise ValueError(f'{key} 编号深度或父级不匹配')
            for parent in reversed(rows[:index]):
                if 0 < parent['role'] < level:
                    ancestor = _number(additions.get(parent['id'], '') + parent['text'])
                    if depth > 1 and ancestor and path[parent['role']-1] != ancestor[-1]:
                        raise ValueError(f'{key} 编号与上级章节不匹配')
                    level = parent['role']
            if (left and left[-1] >= path[-1]) or (right and right[-1] <= path[-1]):
                raise ValueError(f'{key} 编号与相邻章节次序冲突')
            additions[key] = _format(path, style)
            row['issues'].append('按人工确认恢复编号')
            continue
        elif certain and (style not in ('chinese','chapter') or left[-1] < 99):
            additions[key] = _format(left[:-1]+[left[-1]+1], style)
            row['number_evidence'] = [left_id, right_id]
            row['issues'].append('模板或用户要求编号，前后同级标题间仅缺一个序号')
            continue
        else:
            reason = '编号缺少唯一的前后同级依据，已保留原文'
        row['manual_review'] = True
        row['issues'].append(reason)
        pending.append(dict(id=key, field='numbering', reason=reason))
    if choices:
        raise ValueError('复核编号与当前标题或规范不匹配')
    return additions, pending
