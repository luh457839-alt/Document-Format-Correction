import { readFile } from "node:fs/promises";
import JSZip from "jszip";
import { AgentError } from "../core/errors.js";
import type { DocxPatchOperation, DocxPatchTarget } from "../document-core/legacy-observation-schema.js";
import { inspectDocx } from "../document-kernel/index.js";
import { decodeXmlBytesForOperation } from "../document-kernel/package-reader.js";
import { fingerprintXmlNode, readXmlNodeText } from "../document-kernel/patch-engine.js";
import type { DocxFormatPatch, DocxPatchSet as KernelPatchSet } from "../document-kernel/types.js";

export async function compileKernelTextPatchSet(input: {
  sourcePath: string;
  priorPatchSets?: KernelPatchSet[];
  targets: DocxPatchTarget[];
  operations: DocxPatchOperation[];
}): Promise<KernelPatchSet> {
  const inspection = await inspectDocx({ sourcePath: input.sourcePath });
  const zip = await JSZip.loadAsync(await readFile(inspection.handle.sourcePath));
  const targetMap = new Map(input.targets.map((target) => [target.id, target] as const));
  const operations = [];
  for (const operation of input.operations) {
    if (["set_attribute", "remove_attribute", "set_attr", "remove_attr", "ensure_node", "remove_node", "replace_node_xml", "merge_paragraph", "split_paragraph"].includes(operation.type)) {
      throw new AgentError({ code: "E_DOCX_UNSAFE_OPERATION", message: `Format operation '${operation.type}' is not supported by document-kernel.`, retryable: false });
    }
    const target = targetMap.get(operation.target_id);
    const locator = target?.locator;
    if (!target || !locator) {
      throw new AgentError({ code: "E_PATCH_TARGET_NOT_FOUND", message: `Patch target '${operation.target_id}' has no XML locator.`, retryable: false });
    }
    const part = zip.file(locator.part_path);
    if (!part) {
      throw new AgentError({ code: "E_PATCH_TARGET_NOT_FOUND", message: `Package part '${locator.part_path}' was not found.`, retryable: false });
    }
    const xml = decodeXmlBytesForOperation(await part.async("nodebuffer"), locator.part_path);
    const manifestPart = inspection.handle.manifest.find((entry) => entry.path === locator.part_path);
    if (!manifestPart) throw new AgentError({ code: "E_PATCH_TARGET_NOT_FOUND", message: `Package manifest part '${locator.part_path}' was not found.`, retryable: false });
    const xmlPath = operation.path ?? locator.xml_path;
    const value = operation.type === "set_text" ? String(operation.value ?? "") : formatValue(operation.type, operation.value);
    if (operation.type === "set_text" && effectiveTextValue(input.priorPatchSets ?? [], locator.part_path, xmlPath, xml) === value) {
      continue;
    }
    operations.push({
      type: operation.type as DocxFormatPatch["type"] | "set_text",
      partPath: locator.part_path,
      xmlPath,
      sourcePartSha256: manifestPart.sha256,
      nodeFingerprint: fingerprintXmlNode(xml, xmlPath),
      value
    });
  }
  return { operations };
}

function effectiveTextValue(
  priorPatchSets: KernelPatchSet[],
  partPath: string,
  xmlPath: string,
  sourceXml: string
): string | undefined {
  const priorOperation = priorPatchSets
    .flatMap((patchSet) => patchSet.operations ?? [])
    .slice()
    .reverse()
    .find((operation) =>
      operation.type === "set_text" &&
      operation.partPath === partPath &&
      operation.xmlPath === xmlPath
    );
  return priorOperation?.type === "set_text"
    ? String(priorOperation.value)
    : readXmlNodeText(sourceXml, xmlPath);
}

function formatValue(type: string, raw: unknown): unknown {
  const payload = raw && typeof raw === "object" ? raw as Record<string, unknown> : {};
  switch (type) {
    case "set_font": return payload.font_name;
    case "set_size": return payload.font_size_pt;
    case "set_font_color": return payload.font_color;
    case "set_bold": return payload.is_bold;
    case "set_italic": return payload.is_italic;
    case "set_underline": return payload.is_underline;
    case "set_strike": return payload.is_strike;
    case "set_highlight_color": return payload.highlight_color;
    case "set_all_caps": return payload.is_all_caps;
    case "set_line_spacing": return payload.line_spacing;
    case "set_alignment": return payload.paragraph_alignment;
    case "set_paragraph_spacing": return payload;
    case "set_paragraph_indent": return payload.first_line_indent_pt;
    case "set_page_layout": return payload;
    case "set_style_definition": return payload;
    case "set_numbering_level": return payload;
    case "set_settings_flag": return payload;
    default: throw new AgentError({ code: "E_DOCX_UNSAFE_OPERATION", message: `Format operation '${type}' is not supported by document-kernel.`, retryable: false });
  }
}
