import { describe, expect, it } from "vitest";
import { mkdtemp, writeFile, readFile, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import JSZip from "jszip";
import { applyDocxTransaction, inspectDocx, validateDocx } from "../document-kernel/index.js";
import { fingerprintXmlNode } from "../document-kernel/patch-engine.js";

async function createFixture(root: string, name = "input.docx") {
  const zip = new JSZip();
  zip.file("[Content_Types].xml", `<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>`);
  zip.file("_rels/.rels", `<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>`);
  zip.file("word/document.xml", `<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>`);
  const file = path.join(root, name);
  await writeFile(file, await zip.generateAsync({ type: "nodebuffer" }));
  return file;
}

describe("document-kernel", () => {
  it("inspects a package without rebuilding its parts", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root);
      const inspection = await inspectDocx({ sourcePath: input });
      expect(inspection.handle.sourcePath).toBe(input);
      expect(inspection.handle.manifest.map((part) => part.path)).toContain("word/document.xml");
      expect(inspection.handle.sourceSha256).toMatch(/^[a-f0-9]{64}$/);
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects unsafe source/output and existing output", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root);
      expect((await applyDocxTransaction({ sourcePath: input, outputPath: input, patchSets: [] })).ok).toBe(false);
      const output = path.join(root, "output.docx");
      await writeFile(output, "occupied");
      const result = await applyDocxTransaction({ sourcePath: input, outputPath: output, patchSets: [] });
      expect(result).toMatchObject({ ok: false, error: { code: "E_DOCX_OUTPUT_EXISTS" } });
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("materializes a validated copy and preserves source bytes", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root);
      const output = path.join(root, "output.docx");
      const before = await readFile(input);
      const result = await applyDocxTransaction({ sourcePath: input, outputPath: output, patchSets: [] });
      expect(result.ok).toBe(true);
      expect(await readFile(input)).toEqual(before);
      expect((await validateDocx({ sourcePath: output })).valid).toBe(true);
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("applies only an exact w:t patch and preserves untouched part hashes", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root);
      const inspection = await inspectDocx({ sourcePath: input });
      const documentPart = inspection.handle.manifest.find((part) => part.path === "word/document.xml")!;
      const result = await applyDocxTransaction({
        sourcePath: input,
        outputPath: path.join(root, "output.docx"),
        patchSets: [{ operations: [{ type: "set_text", partPath: "word/document.xml", xmlPath: "/w:document/w:body/w:p/w:r/w:t", sourcePartSha256: documentPart.sha256, nodeFingerprint: fingerprintXmlNode(`<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>`, "/w:document/w:body/w:p/w:r/w:t"), value: "Updated" }] }]
      });
      expect(result).toMatchObject({ ok: true, changedPartPaths: ["word/document.xml"] });
      const output = await JSZip.loadAsync(await readFile(path.join(root, "output.docx")));
      expect(await output.file("word/document.xml")!.async("string")).toContain("Updated");
      const outputInspection = await inspectDocx({ sourcePath: path.join(root, "output.docx") });
      const outputManifest = new Map(outputInspection.handle.manifest.map((part) => [part.path, part.sha256]));
      expect(outputManifest.get("word/document.xml")).not.toBe(documentPart.sha256);
      expect(outputInspection.handle.manifest.map((part) => part.path)).toEqual(inspection.handle.manifest.map((part) => part.path));
      for (const part of inspection.handle.manifest) {
        if (part.path !== "word/document.xml") {
          expect(outputManifest.get(part.path), part.path).toBe(part.sha256);
        }
      }
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects target drift and non-text operations without an artifact", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root);
      const output = path.join(root, "output.docx");
      const inspection = await inspectDocx({ sourcePath: input });
      const sourcePartSha256 = inspection.handle.manifest.find((part) => part.path === "word/document.xml")!.sha256;
      const drift = await applyDocxTransaction({ sourcePath: input, outputPath: output, patchSets: [{ operations: [{ type: "set_text", partPath: "word/document.xml", xmlPath: "/w:document/w:body/w:p/w:r/w:t", sourcePartSha256, nodeFingerprint: "wrong", value: "Updated" }] }] });
      expect(drift).toMatchObject({ ok: false, error: { code: "E_DOCX_TARGET_DRIFT" } });
      const unsafe = await applyDocxTransaction({ sourcePath: input, outputPath: path.join(root, "unsafe.docx"), patchSets: [{ operations: [{ type: "set_attribute", partPath: "word/document.xml" }] }] });
      expect(unsafe).toMatchObject({ ok: false, error: { code: "E_DOCX_UNSAFE_OPERATION" } });
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects paragraph set_text even when it contains writable text", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root);
      const output = path.join(root, "paragraph-output.docx");
      const inspection = await inspectDocx({ sourcePath: input });
      const part = inspection.handle.manifest.find((entry) => entry.path === "word/document.xml")!;
      const xml = await (await JSZip.loadAsync(await readFile(input))).file("word/document.xml")!.async("string");
      const paragraphPath = "/w:document/w:body/w:p";
      const result = await applyDocxTransaction({
        sourcePath: input,
        outputPath: output,
        patchSets: [{ operations: [{
          type: "set_text",
          partPath: "word/document.xml",
          xmlPath: paragraphPath,
          sourcePartSha256: part.sha256,
          nodeFingerprint: fingerprintXmlNode(xml, paragraphPath),
          value: "Updated"
        }] }]
      });
      expect(result).toMatchObject({
        ok: false,
        error: { code: "E_DOCX_COMPLEX_TEXT_REWRITE_UNSUPPORTED" }
      });
      await expect(readFile(output)).rejects.toThrow();
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("reports invalid packages without producing an artifact", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = path.join(root, "bad.docx");
      await writeFile(input, Buffer.from("not a zip"));
      const report = await validateDocx({ sourcePath: input });
      expect(report.valid).toBe(false);
      expect(report.errors.some((error) => error.code === "E_DOCX_PACKAGE_INVALID")).toBe(true);
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects digitally signed packages", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root, "signed.docx");
      const zip = await JSZip.loadAsync(await readFile(input));
      zip.file("_xmlsignatures/sig1.xml", "<signature/>");
      await writeFile(input, await zip.generateAsync({ type: "nodebuffer" }));
      const result = await applyDocxTransaction({ sourcePath: input, outputPath: path.join(root, "output.docx"), patchSets: [] });
      expect(result).toMatchObject({ ok: false, error: { code: "E_DOCX_SIGNATURE_UNSUPPORTED" } });
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects missing content type overrides and dangling relationship targets", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root, "invalid-links.docx");
      const zip = await JSZip.loadAsync(await readFile(input));
      zip.file("[Content_Types].xml", `<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>`);
      zip.file("_rels/.rels", `<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/missing.xml"/></Relationships>`);
      await writeFile(input, await zip.generateAsync({ type: "nodebuffer" }));

      const report = await validateDocx({ sourcePath: input });
      expect(report.valid).toBe(false);
      expect(report.errors.map((entry) => entry.code)).toEqual(
        expect.arrayContaining(["E_DOCX_CONTENT_TYPE_INVALID", "E_DOCX_RELATIONSHIP_INVALID"])
      );
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects unsupported XML encodings instead of silently decoding them", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root, "unsupported-encoding.docx");
      const zip = await JSZip.loadAsync(await readFile(input));
      zip.file("word/document.xml", Buffer.from(`<?xml version="1.0" encoding="ISO-8859-1"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>`, "latin1"));
      await writeFile(input, await zip.generateAsync({ type: "nodebuffer" }));

      const report = await validateDocx({ sourcePath: input });
      expect(report.valid).toBe(false);
      expect(report.errors).toEqual(expect.arrayContaining([
        expect.objectContaining({ code: "E_DOCX_XML_INVALID", partPath: "word/document.xml" })
      ]));
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects duplicate relationship ids", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root, "duplicate-rels.docx");
      const zip = await JSZip.loadAsync(await readFile(input));
      zip.file("_rels/.rels", `<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="word/document.xml"/></Relationships>`);
      await writeFile(input, await zip.generateAsync({ type: "nodebuffer" }));
      const report = await validateDocx({ sourcePath: input });
      expect(report.valid).toBe(false);
      expect(report.errors).toEqual(expect.arrayContaining([
        expect.objectContaining({ code: "E_DOCX_RELATIONSHIP_INVALID", partPath: "_rels/.rels" })
      ]));
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects duplicate ZIP part names before JSZip can collapse them", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root, "duplicate-part.docx");
      const duplicate = duplicateCentralDirectoryEntry(await readFile(input), "word/document.xml");
      await writeFile(input, duplicate);
      await expect(inspectDocx({ sourcePath: input })).rejects.toMatchObject({ code: "E_DOCX_PACKAGE_INVALID" });
      expect((await validateDocx({ sourcePath: input })).valid).toBe(false);
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("rejects malformed XML that a lenient DOM parser could repair", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root, "malformed-xml.docx");
      const zip = await JSZip.loadAsync(await readFile(input));
      zip.file("word/document.xml", `<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p></w:body></w:document>`);
      await writeFile(input, await zip.generateAsync({ type: "nodebuffer" }));
      const report = await validateDocx({ sourcePath: input });
      expect(report.valid).toBe(false);
      expect(report.errors).toEqual(expect.arrayContaining([
        expect.objectContaining({ code: "E_DOCX_XML_INVALID", partPath: "word/document.xml" })
      ]));
      const output = path.join(root, "malformed-copy.docx");
      expect((await applyDocxTransaction({ sourcePath: input, outputPath: output, patchSets: [] })).ok).toBe(false);
      await expect(readFile(output)).rejects.toThrow();
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("decodes and preserves UTF-16 XML when applying a text patch", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root, "utf16.docx");
      const zip = await JSZip.loadAsync(await readFile(input));
      const xml = `<?xml version="1.0" encoding="UTF-16"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>`;
      zip.file("word/document.xml", Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from(xml, "utf16le")]));
      await writeFile(input, await zip.generateAsync({ type: "nodebuffer" }));
      const inspection = await inspectDocx({ sourcePath: input });
      const part = inspection.handle.manifest.find((entry) => entry.path === "word/document.xml")!;
      const result = await applyDocxTransaction({
        sourcePath: input,
        outputPath: path.join(root, "utf16-output.docx"),
        patchSets: [{ operations: [{
          type: "set_text",
          partPath: "word/document.xml",
          xmlPath: "/w:document/w:body/w:p/w:r/w:t",
          sourcePartSha256: part.sha256,
          nodeFingerprint: fingerprintXmlNode(xml, "/w:document/w:body/w:p/w:r/w:t"),
          value: "Updated"
        }] }]
      });
      expect(result).toMatchObject({ ok: true, changedPartPaths: ["word/document.xml"] });
      const output = await JSZip.loadAsync(await readFile(path.join(root, "utf16-output.docx")));
      const outputBytes = await output.file("word/document.xml")!.async("nodebuffer");
      expect(outputBytes.subarray(0, 2)).toEqual(Buffer.from([0xff, 0xfe]));
      expect(outputBytes.toString("utf16le", 2)).toContain("Updated");
    } finally { await rm(root, { recursive: true, force: true }); }
  });

  it("applies allowlisted run and paragraph format patches without rebuilding the document", async () => {
    const root = await mkdtemp(path.join(os.tmpdir(), "dfc-kernel-"));
    try {
      const input = await createFixture(root, "format.docx");
      const inspection = await inspectDocx({ sourcePath: input });
      const part = inspection.handle.manifest.find((entry) => entry.path === "word/document.xml")!;
      const xml = `<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Hello</w:t></w:r></w:p></w:body></w:document>`;
      const runPath = "/w:document/w:body/w:p/w:r/w:t";
      const paragraphPath = "/w:document/w:body/w:p";
      const result = await applyDocxTransaction({
        sourcePath: input,
        outputPath: path.join(root, "format-output.docx"),
        patchSets: [{ operations: [
          { type: "set_bold", partPath: "word/document.xml", xmlPath: runPath, sourcePartSha256: part.sha256, nodeFingerprint: fingerprintXmlNode(xml, runPath), value: true },
          { type: "set_font", partPath: "word/document.xml", xmlPath: runPath, sourcePartSha256: part.sha256, nodeFingerprint: fingerprintXmlNode(xml, runPath), value: "Arial" },
          { type: "set_size", partPath: "word/document.xml", xmlPath: runPath, sourcePartSha256: part.sha256, nodeFingerprint: fingerprintXmlNode(xml, runPath), value: 16 },
          { type: "set_paragraph_indent", partPath: "word/document.xml", xmlPath: paragraphPath, sourcePartSha256: part.sha256, nodeFingerprint: fingerprintXmlNode(xml, paragraphPath), value: 24 }
        ] }]
      });
      expect(result).toMatchObject({ ok: true, changedPartPaths: ["word/document.xml"] });
      const output = await JSZip.loadAsync(await readFile(path.join(root, "format-output.docx")));
      const outputXml = await output.file("word/document.xml")!.async("string");
      expect(outputXml).toMatch(/w:rFonts[^>]*w:ascii="Arial"/);
      expect(outputXml).toMatch(/<w:sz[^>]*w:val="32"/);
      expect(outputXml).toMatch(/<w:b\b/);
      expect(outputXml).toMatch(/<w:ind[^>]*w:firstLine="480"/);
    } finally { await rm(root, { recursive: true, force: true }); }
  });
});

function duplicateCentralDirectoryEntry(zipBytes: Buffer, targetName: string): Buffer {
  const eocd = zipBytes.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  if (eocd < 0) throw new Error("fixture has no ZIP end record");
  const centralOffset = zipBytes.readUInt32LE(eocd + 16);
  const centralSize = zipBytes.readUInt32LE(eocd + 12);
  let cursor = centralOffset;
  let record: Buffer | undefined;
  while (cursor < centralOffset + centralSize) {
    if (zipBytes.readUInt32LE(cursor) !== 0x02014b50) throw new Error("invalid fixture central directory");
    const nameLength = zipBytes.readUInt16LE(cursor + 28);
    const extraLength = zipBytes.readUInt16LE(cursor + 30);
    const commentLength = zipBytes.readUInt16LE(cursor + 32);
    const recordLength = 46 + nameLength + extraLength + commentLength;
    if (zipBytes.subarray(cursor + 46, cursor + 46 + nameLength).toString("utf8") === targetName) {
      record = Buffer.from(zipBytes.subarray(cursor, cursor + recordLength));
      break;
    }
    cursor += recordLength;
  }
  if (!record) throw new Error(`fixture part not found: ${targetName}`);
  const nextEocd = Buffer.from(zipBytes.subarray(eocd));
  nextEocd.writeUInt16LE(nextEocd.readUInt16LE(8) + 1, 8);
  nextEocd.writeUInt16LE(nextEocd.readUInt16LE(10) + 1, 10);
  nextEocd.writeUInt32LE(centralSize + record.length, 12);
  return Buffer.concat([zipBytes.subarray(0, eocd), record, nextEocd]);
}
