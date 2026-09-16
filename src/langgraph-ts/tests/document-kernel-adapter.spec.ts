import { describe, expect, it } from "vitest";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import JSZip from "jszip";
import { compileKernelTextPatchSet } from "../runtime/document-kernel-adapter.js";

async function fixture(root: string, utf16 = false) {
  const zip = new JSZip();
  zip.file("[Content_Types].xml", `<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="main"/></Types>`);
  zip.file("_rels/.rels", `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="officeDocument" Target="word/document.xml"/></Relationships>`);
  const documentXml = `<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>`;
  zip.file("word/document.xml", utf16 ? Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from(documentXml, "utf16le")]) : documentXml);
  const file = path.join(root, "input.docx"); await writeFile(file, await zip.generateAsync({ type: "nodebuffer" })); return file;
}

describe("document-kernel format adapter", () => {
  it("compiles a legacy set_text operation into a typed kernel patch", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-adapter-"));
    try {
      const sourcePath = await fixture(root);
      const result = await compileKernelTextPatchSet({ sourcePath, targets: [{ id: "text", target_kind: "inline", part_path: "word/document.xml", block_id: "p1", locator: { part_path: "word/document.xml", xml_path: "/w:document/w:body/w:p/w:r/w:t" } }], operations: [{ id: "op", type: "set_text", target_id: "text", value: "Updated" }] });
      expect(result.operations).toHaveLength(1);
      expect(result.operations[0]).toMatchObject({ type: "set_text", partPath: "word/document.xml", value: "Updated" });
      expect(result.operations[0].sourcePartSha256).toMatch(/^[a-f0-9]{64}$/);
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("filters set_text when the source node already has the requested value", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-adapter-"));
    try {
      const sourcePath = await fixture(root);
      const result = await compileKernelTextPatchSet({
        sourcePath,
        targets: [{ id: "text", target_kind: "inline", part_path: "word/document.xml", block_id: "p1", locator: { part_path: "word/document.xml", xml_path: "/w:document/w:body/w:p/w:r/w:t" } }],
        operations: [{ id: "op", type: "set_text", target_id: "text", value: "Hello" }]
      });
      expect(result.operations).toEqual([]);
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("filters set_text when an earlier ledger entry already writes the requested value", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-adapter-"));
    try {
      const sourcePath = await fixture(root);
      const first = await compileKernelTextPatchSet({
        sourcePath,
        targets: [{ id: "text", target_kind: "inline", part_path: "word/document.xml", block_id: "p1", locator: { part_path: "word/document.xml", xml_path: "/w:document/w:body/w:p/w:r/w:t" } }],
        operations: [{ id: "first", type: "set_text", target_id: "text", value: "Updated" }]
      });
      const second = await compileKernelTextPatchSet({
        sourcePath,
        priorPatchSets: [first],
        targets: [{ id: "text", target_kind: "inline", part_path: "word/document.xml", block_id: "p1", locator: { part_path: "word/document.xml", xml_path: "/w:document/w:body/w:p/w:r/w:t" } }],
        operations: [{ id: "second", type: "set_text", target_id: "text", value: "Updated" }]
      });
      expect(second.operations).toEqual([]);
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects generic XML operations", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-adapter-"));
    try {
      const sourcePath = await fixture(root);
      await expect(compileKernelTextPatchSet({ sourcePath, targets: [], operations: [{ id: "op", type: "set_attribute", target_id: "missing" }] })).rejects.toMatchObject({ code: "E_DOCX_UNSAFE_OPERATION" });
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("uses kernel encoding detection for UTF-16 XML parts", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-adapter-"));
    try {
      const sourcePath = await fixture(root, true);
      const result = await compileKernelTextPatchSet({ sourcePath, targets: [{ id: "text", target_kind: "inline", part_path: "word/document.xml", block_id: "p1", locator: { part_path: "word/document.xml", xml_path: "/w:document/w:body/w:p/w:r/w:t" } }], operations: [{ id: "op", type: "set_text", target_id: "text", value: "Updated" }] });
      expect(result.operations[0]?.nodeFingerprint).toMatch(/^[a-f0-9]{64}$/);
    } finally { await rm(root, { recursive: true, force: true }); }
  });
});
