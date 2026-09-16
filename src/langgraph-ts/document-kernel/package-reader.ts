import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import JSZip from "jszip";
import type { DocxValidationIssue, PackagePartManifest } from "./types.js";

const REQUIRED_PARTS = ["[Content_Types].xml", "_rels/.rels", "word/document.xml"];

export interface LoadedDocxPackage {
  zip: JSZip;
  manifest: PackagePartManifest[];
}

export function sha256(value: Buffer): string {
  return createHash("sha256").update(value).digest("hex");
}

export async function loadDocxPackage(sourcePath: string): Promise<LoadedDocxPackage> {
  const sourceBytes = await readFile(sourcePath);
  validateRawZipDirectory(sourceBytes);
  let zip: JSZip;
  try {
    zip = await (JSZip.loadAsync as unknown as (data: Buffer, options?: { checkCRC32?: boolean }) => Promise<JSZip>)(
      sourceBytes,
      { checkCRC32: true }
    );
  } catch (cause) {
    throw Object.assign(new Error("DOCX package is not a valid ZIP archive."), {
      code: "E_DOCX_PACKAGE_INVALID",
      cause
    });
  }

  const manifest: PackagePartManifest[] = [];
  const exactPaths = new Set<string>();
  const foldedPaths = new Set<string>();
  for (const [name, entry] of Object.entries(zip.files)) {
    if (!entry || entry.dir) continue;
    const folded = name.toLowerCase();
    if (isUnsafePackagePath(name) || exactPaths.has(name) || foldedPaths.has(folded)) {
      throw kernelError("E_DOCX_PACKAGE_INVALID", `Unsafe or duplicate package path '${name}'.`);
    }
    exactPaths.add(name);
    foldedPaths.add(folded);
    const bytes = await zip.file(name)!.async("nodebuffer");
    manifest.push({
      path: name,
      kind: /\.(xml|rels)$/i.test(name) ? "xml" : "binary",
      size: bytes.length,
      sha256: sha256(bytes)
    });
  }
  if (manifest.some((part) => /^_xmlsignatures\//i.test(part.path))) {
    throw kernelError("E_DOCX_SIGNATURE_UNSUPPORTED", "Digitally signed DOCX packages are not supported for mutation.");
  }
  for (const required of REQUIRED_PARTS) {
    if (!exactPaths.has(required)) {
      throw kernelError("E_DOCX_PACKAGE_INVALID", `Missing required package part '${required}'.`);
    }
  }
  return { zip, manifest };
}

function validateRawZipDirectory(bytes: Buffer): void {
  const signature = Buffer.from([0x50, 0x4b, 0x05, 0x06]);
  const minimumOffset = Math.max(0, bytes.length - 65_557);
  const endOffset = bytes.lastIndexOf(signature);
  if (endOffset < minimumOffset || endOffset + 22 > bytes.length) {
    throw kernelError("E_DOCX_PACKAGE_INVALID", "ZIP end-of-central-directory record is missing.");
  }
  const entryCount = bytes.readUInt16LE(endOffset + 10);
  const directorySize = bytes.readUInt32LE(endOffset + 12);
  const directoryOffset = bytes.readUInt32LE(endOffset + 16);
  if (entryCount === 0xffff || directorySize === 0xffffffff || directoryOffset === 0xffffffff) {
    throw kernelError("E_DOCX_PACKAGE_INVALID", "ZIP64 DOCX packages are not supported.");
  }
  if (directoryOffset + directorySize > endOffset) {
    throw kernelError("E_DOCX_PACKAGE_INVALID", "ZIP central directory is out of bounds.");
  }
  const exactPaths = new Set<string>();
  const foldedPaths = new Set<string>();
  let cursor = directoryOffset;
  for (let index = 0; index < entryCount; index += 1) {
    if (cursor + 46 > endOffset || bytes.readUInt32LE(cursor) !== 0x02014b50) {
      throw kernelError("E_DOCX_PACKAGE_INVALID", "ZIP central directory entry is malformed.");
    }
    const flags = bytes.readUInt16LE(cursor + 8);
    const nameLength = bytes.readUInt16LE(cursor + 28);
    const extraLength = bytes.readUInt16LE(cursor + 30);
    const commentLength = bytes.readUInt16LE(cursor + 32);
    const localOffset = bytes.readUInt32LE(cursor + 42);
    const recordLength = 46 + nameLength + extraLength + commentLength;
    if (cursor + recordLength > endOffset) {
      throw kernelError("E_DOCX_PACKAGE_INVALID", "ZIP central directory entry exceeds package bounds.");
    }
    const name = decodeZipPath(bytes.subarray(cursor + 46, cursor + 46 + nameLength), flags);
    const folded = name.toLowerCase();
    if (isUnsafePackagePath(name) || exactPaths.has(name) || foldedPaths.has(folded)) {
      throw kernelError("E_DOCX_PACKAGE_INVALID", `Unsafe or duplicate package path '${name}'.`);
    }
    exactPaths.add(name);
    foldedPaths.add(folded);
    if (localOffset + 30 > directoryOffset || bytes.readUInt32LE(localOffset) !== 0x04034b50) {
      throw kernelError("E_DOCX_PACKAGE_INVALID", `ZIP local header for '${name}' is invalid.`);
    }
    const localFlags = bytes.readUInt16LE(localOffset + 6);
    const localNameLength = bytes.readUInt16LE(localOffset + 26);
    const localExtraLength = bytes.readUInt16LE(localOffset + 28);
    if (localOffset + 30 + localNameLength + localExtraLength > directoryOffset) {
      throw kernelError("E_DOCX_PACKAGE_INVALID", `ZIP local entry for '${name}' exceeds package bounds.`);
    }
    const localName = decodeZipPath(bytes.subarray(localOffset + 30, localOffset + 30 + localNameLength), localFlags);
    if (localName !== name) {
      throw kernelError("E_DOCX_PACKAGE_INVALID", `ZIP path mismatch for '${name}'.`);
    }
    cursor += recordLength;
  }
  if (cursor !== directoryOffset + directorySize) {
    throw kernelError("E_DOCX_PACKAGE_INVALID", "ZIP central directory size does not match its entries.");
  }
}

function decodeZipPath(bytes: Buffer, _flags: number): string {
  return bytes.toString("utf8");
}

interface XmlEncoding {
  name: "utf-8" | "utf-16le" | "utf-16be";
  bom: boolean;
}

export function decodeXmlBytes(
  bytes: Buffer,
  partPath: string,
  errors: DocxValidationIssue[] = []
): string | undefined {
  const encoding = detectXmlEncoding(bytes, partPath, errors);
  if (!encoding) return undefined;
  const offset = encoding.bom ? (encoding.name === "utf-8" ? 3 : 2) : 0;
  const payload = bytes.subarray(offset);
  return encoding.name === "utf-16be"
    ? swapUtf16Bytes(payload).toString("utf16le")
    : payload.toString(encoding.name);
}

export function decodeXmlBytesForOperation(bytes: Buffer, partPath = "document.xml"): string {
  const errors: DocxValidationIssue[] = [];
  const decoded = decodeXmlBytes(bytes, partPath, errors);
  if (!decoded) {
    throw Object.assign(new Error(errors[0]?.message ?? `Unsupported XML encoding in '${partPath}'.`), {
      code: errors[0]?.code ?? "E_DOCX_XML_INVALID"
    });
  }
  return decoded;
}

export function encodeXmlText(text: string, originalBytes: Buffer, partPath: string): Buffer {
  const encoding = detectXmlEncoding(originalBytes, partPath, []);
  if (!encoding || encoding.name === "utf-8") {
    return Buffer.concat([
      encoding?.bom ? Buffer.from([0xef, 0xbb, 0xbf]) : Buffer.alloc(0),
      Buffer.from(text, "utf8")
    ]);
  }
  const utf16 = Buffer.from(text, "utf16le");
  const bom = encoding.bom
    ? Buffer.from(encoding.name === "utf-16be" ? [0xfe, 0xff] : [0xff, 0xfe])
    : Buffer.alloc(0);
  return Buffer.concat([bom, encoding.name === "utf-16be" ? swapUtf16Bytes(utf16) : utf16]);
}

export function kernelError(code: string, message: string): { code: string; message: string } {
  return { code, message };
}

function isUnsafePackagePath(name: string): boolean {
  return name.startsWith("/") || name.split("/").includes("..") || name.includes("\\") || name !== name.normalize("NFC");
}

function detectXmlEncoding(bytes: Buffer, partPath: string, errors: DocxValidationIssue[]): XmlEncoding | undefined {
  let name: XmlEncoding["name"] = "utf-8";
  let offset = 0;
  let bom = false;
  if (bytes.subarray(0, 3).equals(Buffer.from([0xef, 0xbb, 0xbf]))) {
    offset = 3;
    bom = true;
  } else if (bytes.subarray(0, 2).equals(Buffer.from([0xff, 0xfe]))) {
    name = "utf-16le";
    offset = 2;
    bom = true;
  } else if (bytes.subarray(0, 2).equals(Buffer.from([0xfe, 0xff]))) {
    name = "utf-16be";
    offset = 2;
    bom = true;
  }
  const prefixBytes = bytes.subarray(offset, Math.min(bytes.length, offset + 512));
  const prefix = name === "utf-16be"
    ? swapUtf16Bytes(prefixBytes).toString("utf16le")
    : prefixBytes.toString(name as BufferEncoding);
  const declared = prefix.match(/encoding=["']([^"']+)["']/i)?.[1]?.toLowerCase();
  if (declared && !["utf-8", "utf8", "utf-16", "utf-16le", "utf-16be"].includes(declared)) {
    errors.push({ code: "E_DOCX_XML_INVALID", message: `Unsupported XML encoding '${declared}' in '${partPath}'.`, partPath });
    return undefined;
  }
  if (declared === "utf-16" || declared === "utf-16le") name = "utf-16le";
  if (declared === "utf-16be") name = "utf-16be";
  return { name, bom };
}

function swapUtf16Bytes(bytes: Buffer): Buffer {
  const swapped = Buffer.alloc(bytes.length - (bytes.length % 2));
  for (let index = 0; index + 1 < swapped.length; index += 2) {
    swapped[index] = bytes[index + 1];
    swapped[index + 1] = bytes[index];
  }
  return swapped;
}
