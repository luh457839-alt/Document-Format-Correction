"""OPC validation and XSD checks on a compatibility projection of Word parts."""
import posixpath
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote
from zipfile import ZipFile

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


def check_package(data, *, validate=True):
    with ZipFile(BytesIO(data)) as package:
        names = set(package.namelist())
        if len(names) != len(package.infolist()) or len(names) > 4096:
            raise ValueError('DOCX 部件重复或数量超限')
        if sum(info.file_size for info in package.infolist()) > 128 * 1024**2:
            raise ValueError('解压后超过 128 MiB')
        if not {'[Content_Types].xml', '_rels/.rels', 'word/document.xml'} <= names:
            raise ValueError('DOCX 缺少必需部件')
        if package.testzip():
            raise ValueError('DOCX 压缩包校验失败')
        parser = ET.XMLParser(resolve_entities=False, no_network=True)
        types = ET.fromstring(package.read('[Content_Types].xml'), parser)
        overrides = {item.get('PartName'): item.get('ContentType') for item in types}
        if overrides.get('/word/document.xml') != 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml':
            raise ValueError('需要无宏的 Word DOCX 文档')
        for name in sorted(names):
            if not name.endswith(('.xml', '.rels')):
                continue
            root = ET.fromstring(package.read(name), parser)
            if root.getroottree().docinfo.doctype:
                raise ValueError('不支持含 DTD 的文档')
            if name.endswith('.rels'):
                schema = 'opc-relationships.xsd'
                base = posixpath.dirname(posixpath.dirname(name))
                for rel in root:
                    if rel.get('TargetMode') == 'External':
                        continue
                    path = unquote(rel.get('Target', '').split('#')[0])
                    target = posixpath.normpath(posixpath.join(base, path)).lstrip('/')
                    if target not in names:
                        raise ValueError(f'缺少关联部件 {target}')
            elif name in ('word/document.xml', 'word/styles.xml', 'word/numbering.xml'):
                schema = 'wml.xsd'
                if name == 'word/document.xml' and root.tag != W + 'document':
                    raise ValueError('仅支持 Transitional WordprocessingML')
                _projection(root)
            else:
                continue
            if validate:
                try:
                    _schema(schema).assertValid(root)
                except ET.DocumentInvalid as exc:
                    raise ValueError(f'XSD {name} {exc}') from exc
