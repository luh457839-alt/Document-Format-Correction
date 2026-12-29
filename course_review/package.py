"""OPC validation and XSD checks on a compatibility projection of Word parts."""
import posixpath
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote
from zipfile import BadZipFile, ZipFile

from lxml import etree as ET

SCHEMAS = Path(__file__).with_name('schemas')
MC = '{http://schemas.openxmlformats.org/markup-compatibility/2006}'
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
W14 = 'http://schemas.microsoft.com/office/word/2010/wordml'


@lru_cache
def _schema(name):
    return ET.XMLSchema(ET.parse(str(SCHEMAS / name)))


def _projection(root):
    # Validate Office fallback content on a disposable XML tree.
    for alt in list(root.iter(MC + 'AlternateContent')):
        fallback = alt.find(MC + 'Fallback')
        if fallback is None:
            raise ValueError('无法校验缺少回退的 AlternateContent')
        for child in list(fallback):
            alt.addprevious(child)
        alt.getparent().remove(alt)
    ignored = {W14}
    for node in root.iter():
        for prefix in node.get(MC + 'Ignorable', '').split():
            ns = node.nsmap.get(prefix, '')
            if ns.startswith(('http://schemas.microsoft.com/', 'https://schemas.microsoft.com/')):
                ignored.add(ns)
    for ns in ignored:
        ET.strip_elements(root, '{' + ns + '}*', with_tail=False)
        ET.strip_attributes(root, '{' + ns + '}*')
    ET.strip_attributes(root, MC + '*')


TYPES = '{http://schemas.openxmlformats.org/package/2006/content-types}'
OFFICE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
MAIN_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'
WORD_ROOTS = {'document': 'document', 'styles': 'styles', 'numbering': 'numbering',
              'header': 'hdr', 'footer': 'ftr', 'footnotes': 'footnotes',
              'endnotes': 'endnotes', 'comments': 'comments'}


def _xml(package, name):
    parser = ET.XMLParser(resolve_entities=False, no_network=True, remove_comments=True)
    try:
        root = ET.fromstring(package.read(name), parser)
    except ET.XMLSyntaxError as exc:
        raise ValueError(f'XML {name} {exc}') from exc
    if root.getroottree().docinfo.doctype:
        raise ValueError('不支持含 DTD 的文档')
    return root


def _content_types(package, names):
    root = _xml(package, '[Content_Types].xml')
    if root.tag != TYPES + 'Types':
        raise ValueError('无效的 OPC 类型声明')
    defaults, overrides = {}, {}
    for item in root:
        if item.tag == TYPES + 'Override':
            table = overrides
            key = item.get('PartName', '')
            if not key.startswith('/') or key[1:] not in names:
                raise ValueError(f'类型声明指向缺失部件 {key}')
        elif item.tag == TYPES + 'Default':
            table = defaults
            key = item.get('Extension', '').lower()
        else:
            raise ValueError('未知的 OPC 类型声明')
        value = item.get('ContentType', '')
        if not key or key in table or '/' not in value:
            raise ValueError(f'类型声明重复或无效 {key}')
        table[key] = value
    if overrides.get('/word/document.xml') != MAIN_TYPE:
        raise ValueError('需要无宏的 Word DOCX 文档')
    for name in names - {'[Content_Types].xml'}:
        mime = overrides.get('/' + name, defaults.get(name.rpartition('.')[2].lower()))
        if not mime:
            raise ValueError(f'部件缺少内容类型 {name}')
        if name.endswith('.rels') and mime != 'application/vnd.openxmlformats-package.relationships+xml':
            raise ValueError(f'关系部件类型异常 {name}')
        if 'vbaproject' in mime.lower() or 'macroenabled' in mime.lower():
            raise ValueError('需要无宏的 Word DOCX 文档')


def _validate(root, schema, name):
    try:
        _schema(schema).assertValid(root)
    except ET.DocumentInvalid as exc:
        raise ValueError(f'XSD {name} {exc}') from exc


def _relationships(package, names):
    links = {}
    word_parts = {'word/document.xml': 'document', 'word/styles.xml': 'styles',
                  'word/numbering.xml': 'numbering'}
    for name in sorted(names):
        if not name.endswith('.rels'):
            continue
        folder, leaf = posixpath.split(name)
        base, marker = posixpath.split(folder)
        source = posixpath.join(base, leaf[:-5])
        if marker != '_rels' or (name != '_rels/.rels' and source not in names):
            raise ValueError(f'关系部件缺少来源 {name}')
        root = _xml(package, name)
        _validate(root, 'opc-relationships.xsd', name)
        targets = links[source] = {}
        for rel in root:
            rid = rel.get('Id')
            kind = rel.get('Type')
            target = rel.get('Target')
            if rid in targets or not kind or not target:
                raise ValueError(f'无效或重复的关系 {name} {rid}')
            if rel.get('TargetMode') == 'External':
                targets[rid] = (kind, None)
                continue
            path = unquote(target.split('#')[0])
            dest = posixpath.normpath(posixpath.join(base, path)).lstrip('/')
            if dest not in names or dest.endswith('.rels') or dest == '[Content_Types].xml':
                raise ValueError(f'缺少或非法关联部件 {dest}')
            targets[rid] = (kind, dest)
            relation = kind.removeprefix(OFFICE + '/')
            if relation in WORD_ROOTS:
                expected = WORD_ROOTS[relation]
                if word_parts.setdefault(dest, expected) != expected:
                    raise ValueError(f'关联部件类型冲突 {dest}')
    main = [dest for kind, dest in links[''].values() if kind == OFFICE + '/officeDocument']
    if main != ['word/document.xml']:
        raise ValueError('DOCX 缺少唯一的主文档关系')
    return links, word_parts


def _check(package, validate):
    entries = package.infolist()
    names = {info.filename for info in entries if not info.is_dir()}
    if len({item.filename.lower() for item in entries}) != len(entries) or len(entries) > 4096:
        raise ValueError('DOCX 部件重复或数量超限')
    if any(name.startswith('/') or '\\' in name or name != posixpath.normpath(name)
           or name.startswith('../') for name in names):
        raise ValueError('DOCX 部件名异常')
    if sum(info.file_size for info in entries) > 128 * 1024**2:
        raise ValueError('解压后超过 128 MiB')
    if not {'[Content_Types].xml', '_rels/.rels', 'word/document.xml'} <= names:
        raise ValueError('DOCX 缺少必需部件')
    if package.testzip():
        raise ValueError('DOCX 压缩包校验失败')
    _content_types(package, names)
    links, word_parts = _relationships(package, names)
    for name in sorted(names - {'[Content_Types].xml'}):
        if not name.lower().endswith('.xml'):
            continue
        root = _xml(package, name)
        if name not in word_parts:
            continue
        if root.tag != W + word_parts[name]:
            raise ValueError(f'Word 部件根节点错误 {name}')
        if word_parts[name] == 'numbering':
            for tag, attr in (('num', 'numId'), ('abstractNum', 'abstractNumId')):
                ids = [int(node.get(W + attr, '-1')) for node in root.findall(W + tag)]
                if len(ids) != len(set(ids)) or any(value < 0 for value in ids):
                    raise ValueError(f'编号定义 {attr} 重复或缺失')
        for node in root.xpath('//*[@r:id or @r:embed or @r:link]', namespaces={'r': OFFICE}):
            for attr, rid in node.attrib.items():
                if attr.startswith('{' + OFFICE + '}') and rid not in links.get(name, {}):
                    raise ValueError(f'悬空关系 {name} {rid}')
        if validate:
            _projection(root)
            _validate(root, 'wml.xsd', name)


def check_package(data, *, validate=True):
    """Always check OPC identities and references. Validate Word XSD on delivery."""
    try:
        with ZipFile(BytesIO(data)) as package:
            _check(package, validate)
    except (BadZipFile, RuntimeError) as exc:
        raise ValueError(f'DOCX 压缩包无法读取 {exc}') from exc
