import path from "node:path";
import { DOMParser } from "@xmldom/xmldom";
import { decodeXmlBytes, loadDocxPackage } from "./package-reader.js";
import type { DocxValidationIssue, DocxValidationReport, ValidationCheck } from "./types.js";

export async function validateDocx(input: { sourcePath: string }): Promise<DocxValidationReport> {
  const checks: ValidationCheck[] = [];
  const errors: DocxValidationIssue[] = [];
  const warnings: DocxValidationIssue[] = [];
  try {
    const { zip, manifest } = await loadDocxPackage(path.resolve(input.sourcePath));
    checks.push({ name: "zip_crc_and_paths", passed: true }, { name: "required_parts", passed: true });
    const packagePaths = new Set(manifest.map((part) => part.path));
    const contentTypes = decodeXmlBytes(
      await zip.file("[Content_Types].xml")!.async("nodebuffer"),
      "[Content_Types].xml",
      errors
    );
    if (!contentTypes || !/<(?:\w+:)?Types\b/.test(contentTypes)) {
      errors.push({ code: "E_DOCX_CONTENT_TYPE_INVALID", message: "[Content_Types].xml has no Types root.", partPath: "[Content_Types].xml" });
    } else {
      const overrides = new Set<string>();
      for (const match of contentTypes.matchAll(/PartName="([^"]+)"/g)) {
        const partName = match[1].replace(/^\//, "");
        overrides.add(partName);
        if (!packagePaths.has(partName)) {
          errors.push({ code: "E_DOCX_CONTENT_TYPE_INVALID", message: `Content type override references missing part '${partName}'.`, partPath: "[Content_Types].xml" });
        }
      }
      if (!overrides.has("word/document.xml")) {
        errors.push({ code: "E_DOCX_CONTENT_TYPE_INVALID", message: "Main document content type override is missing.", partPath: "[Content_Types].xml" });
      }
    }

    const relationshipIdsBySource = new Map<string, Set<string>>();
    for (const part of manifest.filter((item) => item.kind === "xml")) {
      const text = decodeXmlBytes(await zip.file(part.path)!.async("nodebuffer"), part.path, errors);
      if (!text) continue;
      const parsed = parseXmlStrict(text);
      const document = parsed.document;
      if (parsed.errors.length > 0 || !document.documentElement || localName(document.documentElement) === "parsererror") {
        errors.push({ code: "E_DOCX_XML_INVALID", message: `Malformed XML in '${part.path}'.`, partPath: part.path });
        continue;
      }
      if (part.path === "word/document.xml") {
        const body = Array.from(document.documentElement.childNodes).find(
          (node) => node.nodeType === node.ELEMENT_NODE && localName(node as Element) === "body"
        );
        if (localName(document.documentElement) !== "document" || !body) {
          errors.push({ code: "E_DOCX_XML_INVALID", message: "Main document must contain w:document/w:body.", partPath: part.path });
        }
      }
      if (part.path.endsWith(".rels")) {
        validateRelationships(part.path, text, packagePaths, relationshipIdsBySource, errors);
      }
    }

    for (const part of manifest.filter((item) => item.kind === "xml" && !item.path.endsWith(".rels"))) {
      const text = decodeXmlBytes(await zip.file(part.path)!.async("nodebuffer"), part.path, errors);
      if (!text) continue;
      const knownIds = relationshipIdsBySource.get(part.path) ?? new Set<string>();
      for (const match of text.matchAll(/\br:id="([^"]+)"/g)) {
        if (!knownIds.has(match[1])) {
          errors.push({ code: "E_DOCX_RELATIONSHIP_INVALID", message: `Relationship id '${match[1]}' referenced by '${part.path}' is missing.`, partPath: part.path });
        }
      }
    }

    const rootRels = decodeXmlBytes(await zip.file("_rels/.rels")!.async("nodebuffer"), "_rels/.rels", errors) ?? "";
    if (!rootRels.includes("officeDocument") || !rootRels.includes("word/document.xml")) {
      errors.push({ code: "E_DOCX_RELATIONSHIP_INVALID", message: "Root relationship to word/document.xml is missing.", partPath: "_rels/.rels" });
    }
    checks.push(
      { name: "xml_well_formed", passed: !errors.some((entry) => entry.code === "E_DOCX_XML_INVALID") },
      { name: "content_types", passed: !errors.some((entry) => entry.code === "E_DOCX_CONTENT_TYPE_INVALID") },
      { name: "relationships", passed: !errors.some((entry) => entry.code === "E_DOCX_RELATIONSHIP_INVALID") },
      { name: "main_document_structure", passed: !errors.some((entry) => entry.partPath === "word/document.xml" && entry.code === "E_DOCX_XML_INVALID") }
    );
  } catch (caught) {
    errors.push(typeof caught === "object" && caught && "code" in caught
      ? caught as DocxValidationIssue
      : { code: "E_DOCX_PACKAGE_INVALID", message: String(caught) });
    checks.push({ name: "package_load", passed: false });
  }
  return { valid: errors.length === 0, checks, errors, warnings };
}

function parseXmlStrict(text: string): { document: Document; errors: string[] } {
  const errors: string[] = [];
  const record = (message: string) => errors.push(message);
  const StrictDomParser = DOMParser as unknown as new (options: {
    errorHandler: { warning: (message: string) => void; error: (message: string) => void; fatalError: (message: string) => void };
  }) => { parseFromString: (xml: string, mimeType: string) => Document };
  const document = new StrictDomParser({
    errorHandler: { warning: record, error: record, fatalError: record }
  }).parseFromString(text, "application/xml");
  return { document, errors };
}

function validateRelationships(
  relsPath: string,
  xml: string,
  packagePaths: Set<string>,
  idsBySource: Map<string, Set<string>>,
  errors: DocxValidationIssue[]
): void {
  const ids = new Set<string>();
  for (const match of xml.matchAll(/<Relationship\b([^>]*)>/g)) {
    const attributes = match[1];
    const id = attributes.match(/\bId="([^"]+)"/)?.[1];
    if (id) {
      if (ids.has(id)) errors.push({ code: "E_DOCX_RELATIONSHIP_INVALID", message: `Duplicate relationship id '${id}' in '${relsPath}'.`, partPath: relsPath });
      ids.add(id);
    }
    const target = attributes.match(/\bTarget="([^"]+)"/)?.[1];
    const external = attributes.includes('TargetMode="External"') || Boolean(target && /^(?:https?:|mailto:|#)/i.test(target));
    if (target && !external) {
      const normalized = path.posix.normalize(path.posix.join(relationshipBaseDirectory(relsPath), target)).replace(/^\.\//, "");
      if (!packagePaths.has(normalized)) {
        errors.push({ code: "E_DOCX_RELATIONSHIP_INVALID", message: `Relationship target '${target}' from '${relsPath}' is missing.`, partPath: relsPath });
      }
    }
  }
  idsBySource.set(relationshipSourcePart(relsPath), ids);
}

function relationshipSourcePart(relsPath: string): string {
  if (relsPath === "_rels/.rels") return "";
  const marker = "/_rels/";
  const index = relsPath.lastIndexOf(marker);
  return index < 0
    ? relsPath.replace(/\.rels$/, "")
    : `${relsPath.slice(0, index)}/${relsPath.slice(index + marker.length).replace(/\.rels$/, "")}`;
}

function relationshipBaseDirectory(relsPath: string): string {
  const source = relationshipSourcePart(relsPath);
  return source ? path.posix.dirname(source) : "";
}

function localName(node: { localName?: string | null; nodeName?: string }): string {
  return node.localName || (node.nodeName ?? "").split(":").pop() || "";
}
