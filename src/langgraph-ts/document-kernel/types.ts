export interface PackagePartManifest { path: string; kind: "xml" | "binary"; size: number; sha256: string; }
export interface DocumentPackageHandle { sourcePath: string; sourceSha256: string; manifest: PackagePartManifest[]; }
export interface DocxTextPatch { type: "set_text"; partPath: string; xmlPath: string; sourcePartSha256: string; nodeFingerprint: string; value: string; }
export interface DocxFormatPatch { type: "set_font" | "set_size" | "set_font_color" | "set_bold" | "set_italic" | "set_underline" | "set_strike" | "set_highlight_color" | "set_all_caps" | "set_line_spacing" | "set_alignment" | "set_paragraph_spacing" | "set_paragraph_indent" | "set_page_layout" | "set_style_definition" | "set_numbering_level" | "set_settings_flag"; partPath: string; xmlPath: string; sourcePartSha256: string; nodeFingerprint: string; value?: unknown; }
export interface DocxPatchSet { id?: string; operations?: Array<DocxTextPatch | DocxFormatPatch | { type: string; [key: string]: unknown }>; }
export interface DocxValidationIssue { code: string; message: string; partPath?: string; }
export interface ValidationCheck { name: string; passed: boolean; details?: string; }
export interface DocxValidationReport { valid: boolean; checks: ValidationCheck[]; errors: DocxValidationIssue[]; warnings: DocxValidationIssue[]; }
export interface DocxTransactionInput { sourcePath: string; sourceSha256?: string; outputPath: string; patchSets: DocxPatchSet[]; }
export type DocxMutationResult = { ok: true; outputPath: string; outputSha256: string; changedPartPaths: string[]; validation: DocxValidationReport } | { ok: false; error: { code: string; message: string }; validation?: DocxValidationReport };
export interface DocxInspection { handle: DocumentPackageHandle; validation: DocxValidationReport; }
