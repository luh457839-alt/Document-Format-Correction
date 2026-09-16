export const DOCX_ERROR_CODES = [
  "E_DOCX_SOURCE_CHANGED", "E_DOCX_PACKAGE_INVALID", "E_DOCX_XML_INVALID", "E_DOCX_RELATIONSHIP_INVALID",
  "E_DOCX_CONTENT_TYPE_INVALID", "E_DOCX_SIGNATURE_UNSUPPORTED", "E_DOCX_UNSAFE_OPERATION",
  "E_DOCX_COMPLEX_TEXT_REWRITE_UNSUPPORTED", "E_DOCX_IN_PLACE_WRITE_FORBIDDEN", "E_DOCX_OUTPUT_EXISTS",
  "E_DOCX_VALIDATION_FAILED", "E_DOCX_ATOMIC_COMMIT_FAILED"
] as const;
export type DocxErrorCode = typeof DOCX_ERROR_CODES[number];
export function docxError(code: DocxErrorCode | string, message: string): { code: string; message: string } { return { code, message }; }
