import JSZip from "jszip";
import { DOMParser, XMLSerializer } from "@xmldom/xmldom";
import { decodeXmlBytes, encodeXmlText, kernelError, sha256 } from "./package-reader.js";
import type { DocxFormatPatch, DocxPatchSet, DocxTextPatch } from "./types.js";

const parser = new DOMParser();
const serializer = new XMLSerializer();
const WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
const CHILD_ORDER: Record<string, readonly string[]> = {
  p: ["pPr", "bookmarkStart", "bookmarkEnd", "proofErr", "permStart", "permEnd", "r", "hyperlink", "fldSimple", "sdt"],
  r: ["rPr", "br", "t", "delText", "instrText", "delInstrText", "tab", "cr", "drawing", "object", "pict", "fldChar"],
  pPr: [
    "pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr", "widowControl", "numPr", "suppressLineNumbers",
    "pBdr", "shd", "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap", "overflowPunct", "topLinePunct",
    "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd", "snapToGrid", "spacing", "ind", "contextualSpacing",
    "mirrorIndents", "suppressOverlap", "jc", "textDirection", "textAlignment", "textboxTightWrap", "outlineLvl",
    "divId", "cnfStyle", "rPr", "sectPr", "pPrChange"
  ],
  rPr: [
    "rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps", "strike", "dstrike", "outline", "shadow",
    "emboss", "imprint", "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing", "w", "kern", "position",
    "sz", "szCs", "highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "em", "lang",
    "eastAsianLayout", "oMath", "rPrChange"
  ],
  sectPr: [
    "headerReference", "footerReference", "footnotePr", "endnotePr", "type", "pgSz", "pgMar", "paperSrc", "pgBorders",
    "lnNumType", "pgNumType", "cols", "formProt", "vAlign", "noEndnote", "titlePg", "textDirection", "bidi",
    "rtlGutter", "docGrid", "printerSettings", "sectPrChange"
  ],
  style: ["name", "aliases", "basedOn", "next", "link", "autoRedefine", "hidden", "uiPriority", "semiHidden", "unhideWhenUsed", "qFormat", "locked", "personal", "personalCompose", "personalReply", "rsid", "pPr", "rPr", "tblPr", "trPr", "tcPr"],
  lvl: ["start", "numFmt", "lvlRestart", "pStyle", "isLgl", "suff", "lvlText", "lvlPicBulletId", "legacy", "lvlJc", "pPr", "rPr"]
};
const SUPPORTED_OPERATIONS = new Set([
  "set_text", "set_font", "set_size", "set_font_color", "set_bold", "set_italic", "set_underline",
  "set_strike", "set_highlight_color", "set_all_caps", "set_line_spacing", "set_alignment",
  "set_paragraph_spacing", "set_paragraph_indent", "set_page_layout", "set_style_definition",
  "set_numbering_level", "set_settings_flag"
]);

export interface PatchApplicationResult {
  ok: true;
  changedPartPaths: string[];
}

export function fingerprintXmlNode(xml: string, xmlPath: string): string {
  const node = resolveXmlPath(parser.parseFromString(xml, "application/xml"), xmlPath);
  return node ? sha256(Buffer.from(serializer.serializeToString(node), "utf8")) : "";
}

export function readXmlNodeText(xml: string, xmlPath: string): string | undefined {
  const node = resolveXmlPath(parser.parseFromString(xml, "application/xml"), xmlPath);
  return node?.textContent ?? undefined;
}

export async function applyPatchSets(
  zip: JSZip,
  patchSets: DocxPatchSet[]
): Promise<PatchApplicationResult | { ok: false; error: { code: string; message: string } }> {
  const operations = patchSets.flatMap((set) => set.operations ?? []);
  if (operations.some((operation) => !SUPPORTED_OPERATIONS.has(operation.type))) {
    return { ok: false, error: kernelError("E_DOCX_UNSAFE_OPERATION", "The requested operation is not supported by document-kernel.") };
  }
  const operationsByPart = new Map<string, Array<DocxTextPatch | DocxFormatPatch>>();
  for (const operation of operations as Array<DocxTextPatch | DocxFormatPatch>) {
    operationsByPart.set(operation.partPath, (operationsByPart.get(operation.partPath) ?? []).concat(operation));
  }
  const changedPartPaths: string[] = [];
  for (const [partPath, partOperations] of operationsByPart) {
    const part = zip.file(partPath);
    if (!part || !/\.(xml|rels)$/i.test(partPath) || partPath.endsWith(".rels") || partPath === "[Content_Types].xml") {
      return { ok: false, error: kernelError("E_DOCX_UNSAFE_OPERATION", "Typed patches require a non-relationship XML part.") };
    }
    const originalBytes = await part.async("nodebuffer");
    if (partOperations.some((operation) => sha256(originalBytes) !== operation.sourcePartSha256)) {
      return { ok: false, error: kernelError("E_DOCX_SOURCE_CHANGED", `Source part '${partPath}' changed.`) };
    }
    const xml = decodeXmlBytes(originalBytes, partPath);
    if (!xml) return { ok: false, error: kernelError("E_DOCX_XML_INVALID", `Unable to decode '${partPath}'.`) };
    if (partOperations.some((operation) => fingerprintXmlNode(xml, operation.xmlPath) !== operation.nodeFingerprint)) {
      return { ok: false, error: kernelError("E_DOCX_TARGET_DRIFT", `A target in '${partPath}' no longer matches the source.`) };
    }
    const document = parser.parseFromString(xml, "application/xml");
    for (const operation of partOperations) {
      const target = resolveXmlPath(document, operation.xmlPath);
      if (!target) return { ok: false, error: kernelError("E_DOCX_TARGET_DRIFT", `Target '${operation.xmlPath}' is invalid.`) };
      if (operation.type === "set_text") {
        if (localName(target) !== "t") {
          return {
            ok: false,
            error: kernelError(
              "E_DOCX_COMPLEX_TEXT_REWRITE_UNSUPPORTED",
              `set_text requires an exact w:t target; '${operation.xmlPath}' is not writable.`
            )
          };
        }
        target.textContent = operation.value;
      } else {
        const result = applyFormatPatch(target, operation);
        if (!result.ok) return result;
      }
    }
    const nextBytes = encodeXmlText(serializer.serializeToString(document), originalBytes, partPath);
    if (!nextBytes.equals(originalBytes)) {
      zip.file(partPath, nextBytes);
      changedPartPaths.push(partPath);
    }
  }
  return { ok: true, changedPartPaths: changedPartPaths.sort() };
}

function applyFormatPatch(
  target: Element,
  operation: DocxFormatPatch
): { ok: true } | { ok: false; error: { code: string; message: string } } {
  const runOperation = new Set([
    "set_font", "set_size", "set_font_color", "set_bold", "set_italic", "set_underline",
    "set_strike", "set_highlight_color", "set_all_caps"
  ]).has(operation.type);
  if (runOperation) {
    if (localName(target) === "p") {
      const textNodes = descendants(target, "t");
      if (!textNodes.length) return unsafe("Run formatting requires a paragraph containing text runs.");
      for (const textNode of textNodes) {
        const result = applyFormatPatch(textNode, operation);
        if (!result.ok) return result;
      }
      return { ok: true };
    }
    if (localName(target) !== "t" && localName(target) !== "r") return unsafe("Run formatting requires an exact w:t or w:r target.");
    if (localName(target) === "t" && (!target.parentNode || localName(target.parentNode as Element) !== "r")) {
      return unsafe("Text target is not contained by a w:r.");
    }
    const run = (localName(target) === "r" ? target : target.parentNode) as Element;
    const properties = ensureChild(run, "rPr");
    const value = operation.value;
    if (operation.type === "set_font") {
      const font = ensureChild(properties, "rFonts");
      for (const name of ["ascii", "hAnsi", "eastAsia", "cs"]) font.setAttributeNS(WORD_NS, `w:${name}`, String(value ?? ""));
    } else if (operation.type === "set_size") {
      for (const name of ["sz", "szCs"]) ensureChild(properties, name).setAttributeNS(WORD_NS, "w:val", String(Math.round(Number(value) * 2)));
    } else if (operation.type === "set_font_color") {
      ensureChild(properties, "color").setAttributeNS(WORD_NS, "w:val", String(value ?? "").replace(/^#/, "").toUpperCase());
    } else if (["set_bold", "set_italic", "set_strike", "set_all_caps"].includes(operation.type)) {
      const name = ({
        set_bold: "b",
        set_italic: "i",
        set_strike: "strike",
        set_all_caps: "caps"
      } as Record<string, string>)[operation.type]!;
      setBooleanChild(properties, name, Boolean(value));
    } else if (operation.type === "set_underline") {
      ensureChild(properties, "u").setAttributeNS(WORD_NS, "w:val", Boolean(value) ? "single" : "none");
    } else if (operation.type === "set_highlight_color") {
      ensureChild(properties, "highlight").setAttributeNS(WORD_NS, "w:val", String(value ?? "none"));
    }
    return { ok: true };
  }
  if (localName(target) === "p") {
    const properties = ensureChild(target, "pPr");
    if (operation.type === "set_alignment") {
      const alignment = String(operation.value ?? "");
      ensureChild(properties, "jc").setAttributeNS(WORD_NS, "w:val", alignment === "justify" ? "both" : alignment);
      return { ok: true };
    }
    if (operation.type === "set_line_spacing") {
      const spacing = ensureChild(properties, "spacing");
      const lineSpacing = operation.value;
      if (lineSpacing && typeof lineSpacing === "object" && (lineSpacing as Record<string, unknown>).mode === "exact") {
        spacing.setAttributeNS(WORD_NS, "w:line", String(Math.round(Number((lineSpacing as Record<string, unknown>).pt) * 20)));
        spacing.setAttributeNS(WORD_NS, "w:lineRule", "exact");
      } else {
        spacing.setAttributeNS(WORD_NS, "w:line", String(Math.round(Number(lineSpacing) * 240)));
        spacing.setAttributeNS(WORD_NS, "w:lineRule", "auto");
      }
      return { ok: true };
    }
    if (operation.type === "set_paragraph_spacing") {
      const spacing = ensureChild(properties, "spacing");
      const value = operation.value as Record<string, unknown>;
      if (value?.space_before_pt !== undefined) spacing.setAttributeNS(WORD_NS, "w:before", String(Math.round(Number(value.space_before_pt) * 20)));
      if (value?.space_after_pt !== undefined) spacing.setAttributeNS(WORD_NS, "w:after", String(Math.round(Number(value.space_after_pt) * 20)));
      return { ok: true };
    }
    if (operation.type === "set_paragraph_indent") {
      ensureChild(properties, "ind").setAttributeNS(WORD_NS, "w:firstLine", String(Math.round(Number(operation.value) * 20)));
      return { ok: true };
    }
  }
  if (operation.type === "set_page_layout" && localName(target) === "sectPr") {
    const layout = (operation.value ?? {}) as Record<string, unknown>;
    const size = ensureChild(target, "pgSz");
    const margins = ensureChild(target, "pgMar");
    if (layout.paper_size === "A4") { size.setAttributeNS(WORD_NS, "w:w", "11906"); size.setAttributeNS(WORD_NS, "w:h", "16838"); }
    if (layout.paper_size === "Letter") { size.setAttributeNS(WORD_NS, "w:w", "12240"); size.setAttributeNS(WORD_NS, "w:h", "15840"); }
    for (const [field, attribute] of [["margin_top_cm", "top"], ["margin_bottom_cm", "bottom"], ["margin_left_cm", "left"], ["margin_right_cm", "right"]] as const) {
      if (layout[field] !== undefined) margins.setAttributeNS(WORD_NS, `w:${attribute}`, String(Math.round(Number(layout[field]) * 567)));
    }
    return { ok: true };
  }
  if (operation.type === "set_style_definition" && localName(target) === "style") {
    const definition = ((operation.value ?? {}) as Record<string, unknown>).style_definition as Record<string, unknown> | undefined;
    if (!definition) return unsafe("Style definition payload is missing.");
    const properties = ensureChild(target, "rPr");
    if (definition.color !== undefined) ensureChild(properties, "color").setAttributeNS(WORD_NS, "w:val", String(definition.color).replace(/^#/, "").toUpperCase());
    if (definition.font_name !== undefined) {
      const font = ensureChild(properties, "rFonts");
      for (const name of ["ascii", "hAnsi", "eastAsia", "cs"]) font.setAttributeNS(WORD_NS, `w:${name}`, String(definition.font_name));
    }
    return { ok: true };
  }
  if (operation.type === "set_numbering_level" && localName(target) === "lvl") {
    const definition = ((operation.value ?? {}) as Record<string, unknown>).numbering_level as Record<string, unknown> | undefined;
    if (!definition) return unsafe("Numbering level payload is missing.");
    for (const [name, value] of Object.entries(definition)) {
      if (!["lvlText", "start", "numFmt", "jc"].includes(name)) return unsafe(`Numbering field '${name}' is not allowlisted.`);
      ensureChild(target, name === "jc" ? "lvlJc" : name).setAttributeNS(WORD_NS, "w:val", String(value));
    }
    return { ok: true };
  }
  if (operation.type === "set_settings_flag" && ["settings", "zoom"].includes(localName(target))) {
    const settings = ((operation.value ?? {}) as Record<string, unknown>).settings as Record<string, unknown> | undefined;
    if (!settings) return unsafe("Settings payload is missing.");
    for (const [name, value] of Object.entries(settings)) {
      if (!/^[A-Za-z][A-Za-z0-9]*$/.test(name)) return unsafe(`Settings field '${name}' is invalid.`);
      const child = localName(target) === name ? target : ensureChild(target, name);
      child.setAttributeNS(WORD_NS, "w:val", String(value));
    }
    return { ok: true };
  }
  return unsafe(`Format operation '${operation.type}' requires a supported XML target.`);
}

function unsafe(message: string): { ok: false; error: { code: string; message: string } } {
  return { ok: false, error: kernelError("E_DOCX_UNSAFE_OPERATION", message) };
}

function ensureChild(parent: Element, name: string): Element {
  const existing = Array.from(parent.childNodes).find(
    (node) => node.nodeType === node.ELEMENT_NODE && localName(node as Element) === name
  ) as Element | undefined;
  if (existing) return existing;
  const child = parent.ownerDocument!.createElementNS(WORD_NS, `w:${name}`);
  const order = CHILD_ORDER[localName(parent)];
  const desiredIndex = order?.indexOf(name) ?? -1;
  const following = desiredIndex >= 0
    ? Array.from(parent.childNodes).find((node) => {
        if (node.nodeType !== node.ELEMENT_NODE) return false;
        const existingIndex = order!.indexOf(localName(node as Element));
        return existingIndex < 0 || existingIndex > desiredIndex;
      })
    : undefined;
  if (following) parent.insertBefore(child, following);
  else parent.appendChild(child);
  return child;
}

function setBooleanChild(parent: Element, name: string, enabled: boolean): void {
  const existing = Array.from(parent.childNodes).find(
    (node) => node.nodeType === node.ELEMENT_NODE && localName(node as Element) === name
  ) as Element | undefined;
  if (!enabled) {
    if (existing) parent.removeChild(existing);
    return;
  }
  (existing ?? ensureChild(parent, name)).setAttributeNS(WORD_NS, "w:val", "1");
}

function descendants(root: Element, name: string): Element[] {
  const result: Element[] = [];
  for (const child of Array.from(root.childNodes)) {
    if (child.nodeType !== child.ELEMENT_NODE) continue;
    const element = child as Element;
    if (localName(element) === name) result.push(element);
    result.push(...descendants(element, name));
  }
  return result;
}

function localName(node: { localName?: string | null; nodeName?: string }): string {
  return node.localName || (node.nodeName ?? "").split(":").pop() || "";
}

function resolveXmlPath(document: Document, xmlPath: string): Element | null {
  const segments = xmlPath.split("/").filter(Boolean).map((segment) => {
    const match = segment.match(/(?:.*:)?([^\[]+)(?:\[([^\]]+)\])?/);
    const selector = match?.[2];
    return {
      name: match?.[1] ?? segment,
      index: selector !== undefined && /^\d+$/.test(selector) ? Number(selector) : 0,
      selector: selector !== undefined && !/^\d+$/.test(selector) ? selector : undefined
    };
  });
  if (!segments.length || localName(document.documentElement) !== segments[0].name) return null;
  let current: Element = document.documentElement;
  for (const segment of segments.slice(1)) {
    const candidates = Array.from(current.childNodes).filter(
      (candidate) => candidate.nodeType === candidate.ELEMENT_NODE && localName(candidate as Element) === segment.name
    ) as Element[];
    const child = segment.selector
      ? candidates.find((candidate) =>
          candidate.getAttributeNS(WORD_NS, "styleId") === segment.selector ||
          candidate.getAttributeNS(WORD_NS, "val") === segment.selector ||
          candidate.getAttributeNS(WORD_NS, "abstractNumId") === segment.selector)
      : candidates[segment.index];
    if (!child) return null;
    current = child;
  }
  return current;
}
